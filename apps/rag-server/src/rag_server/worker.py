"""worker 进程入口:无 HTTP,只消费 Pulsar 队列(rag-runs).

- 与 HTTP 进程共享同一份核心上下文(DB/Milvus/LLM/biz 客户端);
- 消费 job kind:agent_event(群 @ 应答)、kb_knowledge_ingest(知识库文档摄取)与 agent_eval(评测);
- 后台周期对账:补偿 pending 开通与 deleted 清理(启动立即跑一次,之后按间隔);
- 优雅退出:收到 SIGTERM/SIGINT → 停止拉新消息 → 处理完手头消息 → 停止对账 → 关闭退出.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress
from typing import Any

from agent_core.logging import setup_logging
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_SUMMARY,
    RunJob,
    RunJobConsumer,
    RunJobProducer,
)

from rag_server.context import CoreContext, build_core, close_core
from rag_server.modules.agents.processor import RunProcessor
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.service import AgentService
from rag_server.modules.agents.summary import SummaryService, SummaryStore, list_summary_targets
from rag_server.modules.evals.repository import EvalRepository
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.worker")


def _log_consume_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("消费循环异常退出", exc_info=exc)


def _log_reconcile_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("后台对账任务异常退出", exc_info=exc)


# 【RAG-108】把后台摘要补扫或流水线补扫任务异常退出记录成 error 日志。
#
# 【执行流程】任务被取消直接返回;否则取 task.exception(),非 None 时用 logger.error 打印异常堆栈,
# 避免 asyncio 后台任务静默死掉后 worker 看起来还活着。
def _log_summary_rescan_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("摘要定时补扫任务异常退出", exc_info=exc)


# 【RAG-109】按 CoreContext 装配只做检查、不调用 LLM 的 SummaryService。
#
# 【执行流程】从 ctx.session_factory 新建 SummaryStore 与 AgentRepository,连同 ctx.llm、ctx.biz_client、
# ctx.settings 一起构造 SummaryService 返回;它只用来判断是否有待摘要消息并投递任务。
def build_summary_rescan_service(ctx: CoreContext) -> SummaryService:
    """按 CoreContext 装配摘要定时补扫检查用的 SummaryService(不调用 LLM)."""
    return SummaryService(
        store=SummaryStore(ctx.session_factory),
        repo=AgentRepository(ctx.session_factory),
        llm=ctx.llm,
        biz=ctx.biz_client,
        settings=ctx.settings,
    )


# 【RAG-110】扫描全部 active Agent 所在群,对存在摘要缺口(gap)的群投递 agent_summary 任务。
#
# 【执行流程】先调 list_summary_targets 列出 (agent_id, group_id, owner_user_id);逐个调
# summary_service.has_pending_summary 判断水位与尾窗之间是否还有未覆盖消息(失败记 warn 跳过),
# 需要摘要时 producer.send 一条 agent_summary 作业并累加 enqueued,最后返回入队数量。
async def rescan_summaries_once(
    *,
    repo: Any,
    biz: Any,
    producer: Any,
    summary_service: SummaryService,
    settings: Any,
) -> int:
    """扫描所有 active Agent 所在群, 对存在摘要 gap 的群投递 agent_summary 任务."""
    targets = await list_summary_targets(repo, biz, settings)
    enqueued = 0
    for agent_id, group_id, owner_user_id in targets:
        try:
            needs = await summary_service.has_pending_summary(agent_id, group_id)
        except Exception:
            logger.warning(
                "摘要定时补扫检查失败 agent=%s group=%s", agent_id, group_id, exc_info=True
            )
            continue
        if not needs:
            continue
        await producer.send(
            RunJob(
                run_id=f"agent-summary-{agent_id}-{group_id}",
                user_id=owner_user_id,
                kind=RUN_JOB_KIND_AGENT_SUMMARY,
            )
        )
        enqueued += 1
    return enqueued


# 【RAG-111】后台循环每隔 interval 秒执行一次摘要定时补扫,直到任务被取消。
#
# 【执行流程】interval 最小钳到 1 秒;while True 中调 rescan_summaries_once,有入队时记 info 日志,
# 异常只记日志(下轮重试)不退出循环;每轮结束 await asyncio.sleep(interval)。
#
# 【潜在问题/优化方向】首轮没有立即执行而是先 sleep,worker 启动后要等一个 interval 才首次补扫;如需启动即扫描可改为先跑再睡。
async def _summary_rescan_loop(
    *,
    repo: Any,
    biz: Any,
    producer: Any,
    summary_service: SummaryService,
    settings: Any,
    interval_seconds: int,
) -> None:
    interval = max(1, int(interval_seconds))
    while True:
        try:
            enqueued = await rescan_summaries_once(
                repo=repo,
                biz=biz,
                producer=producer,
                summary_service=summary_service,
                settings=settings,
            )
            if enqueued:
                logger.info("摘要定时补扫已入队 targets=%d", enqueued)
        except Exception:
            logger.exception("摘要定时补扫失败(下轮重试)")
        await asyncio.sleep(interval)


# 【RAG-112】发现所有 active Agent 所在群并推进新一轮群记忆流水线。
#
# 【执行流程】先检查 group_pipeline_enabled(关闭时返回 disabled);再调 list_summary_targets 拿群目标,
# 交给 pipeline.reconcile_once 对每个 scope 推进 raw_index/summary_tree/facts/threads 并消费 pending 事件。
async def pipeline_tick_once(
    *,
    repo: Any,
    biz: Any,
    pipeline: Any,
    settings: Any,
) -> dict[str, Any]:
    """一次全量覆盖流水线对账补扫:发现 active Agent 所在群并推进四个派生视图。"""
    if not bool(getattr(settings, "group_pipeline_enabled", True)):
        return {"status": "disabled"}
    targets = await list_summary_targets(repo, biz, settings)
    return await pipeline.reconcile_once(targets)


# 【RAG-113】后台循环每隔 interval 秒执行一次群记忆流水线补扫。
#
# 【执行流程】interval 最小钳到 1 秒;每轮调 pipeline_tick_once,scopes 或 events 非 0 时记 info 日志,
# 异常只记日志(下轮重试);每轮结束 await asyncio.sleep(interval)。
#
# 【潜在问题/优化方向】首轮同样先 sleep 后执行;另外循环与 Pulsar 消息事件消费并行触发同一批 scope 时,
# 水位更新用 GREATEST 防回退,但重复计算会浪费 LLM 调用,可考虑加 scope 级锁。
async def _pipeline_tick_loop(
    *,
    repo: Any,
    biz: Any,
    pipeline: Any,
    settings: Any,
    interval_seconds: int,
) -> None:
    interval = max(1, int(interval_seconds))
    while True:
        try:
            stats = await pipeline_tick_once(
                repo=repo, biz=biz, pipeline=pipeline, settings=settings
            )
            if stats.get("scopes") or stats.get("events"):
                logger.info(
                    "群记忆流水线补扫完成 scopes=%s events=%s",
                    stats.get("scopes"),
                    stats.get("events"),
                )
        except Exception:
            logger.exception("群记忆流水线补扫失败(下轮重试)")
        await asyncio.sleep(interval)


def build_reconcile_service(ctx: CoreContext) -> AgentService:
    """按 CoreContext 装配用于周期对账的 AgentService(只对账 biz 身份)."""
    return AgentService(
        repo=AgentRepository(ctx.session_factory),
        settings=ctx.settings,
        biz=ctx.biz_client,
        user_store=ctx.user_store,
    )


async def reconcile_agents_once(service: AgentService) -> tuple[int, int]:
    """执行一轮对账,返回 (pending 补齐数, deleted 清理数)."""
    pending = await service.reconcile_pending_agents()
    deleted = await service.reconcile_deleted_agents()
    return pending, deleted


# 【RAG-26】后台循环执行 Agent 对账,启动立即跑一次,之后每隔 interval 秒跑一次.
#
# 【执行流程】每轮调 reconcile_agents_once 依次补 pending 开通与 deleted 清理,pending 或 deleted 非 0 时记一条
# info 日志;异常只记日志(下轮重试)不让循环退出;最后 asyncio.sleep 间隔秒数.
async def _reconcile_loop(service: AgentService, interval_seconds: int) -> None:
    """后台周期对账:启动立即执行一次,之后每 interval 秒一次;异常记日志不退出."""
    interval = max(1, int(interval_seconds))
    while True:
        try:
            pending, deleted = await reconcile_agents_once(service)
            if pending or deleted:
                logger.info("Agent 对账完成 pending=%d deleted=%d", pending, deleted)
        except Exception:
            logger.exception("Agent 后台对账失败(下轮重试)")
        await asyncio.sleep(interval)


# 【RAG-10】启动 worker 进程:建立核心上下文、消费 Pulsar 队列、周期对账,收到停止信号后优雅退出.
#
# 【执行流程】先 build_core 建共享依赖,造 RunProcessor 和 RunJobConsumer(订阅 rag-worker 消费 rag-runs);
# 启动消费者后另起 asyncio 任务跑后台对账(_reconcile_loop),按开关再启动摘要定时补扫(_summary_rescan_loop)
# 与群记忆流水线补扫(_pipeline_tick_loop),并给消费任务加 done 回调把异常打出来(否则任务静默死掉会变成"假活");
# 注册 SIGTERM/SIGINT 信号处理器置 stop_event;收到信号后先 consumer.stop() 停止拉新消息、等手头消息处理完,
# 再 close 消费者、取消对账/补扫任务、close_core.
async def _run() -> None:
    settings = get_settings()
    setup_logging("rag-worker", settings.log_level)

    ctx = await build_core(settings)
    # 评测在后台任务执行,worker 重启会丢任务:启动时把遗留 queued/running 的 run 标 failed,
    # 避免管理页永久显示「进行中」.
    try:
        stale = await EvalRepository(ctx.session_factory).fail_interrupted_runs(
            "worker 重启导致评测中断,请重新发起"
        )
        if stale:
            logger.warning("已将 %d 个中断的评测运行标记为 failed", stale)
    except Exception:
        logger.exception("清理中断评测运行失败(忽略,继续启动)")
    job_producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic)
    await job_producer.start()
    processor = RunProcessor(ctx, producer=job_producer)
    consumer = RunJobConsumer(
        settings.pulsar_url,
        settings.pulsar_topic,
        settings.pulsar_subscription,
        processor.process,
    )
    await consumer.start()

    reconcile_service = build_reconcile_service(ctx)
    reconcile_task = asyncio.create_task(
        _reconcile_loop(reconcile_service, settings.agent_reconcile_interval_seconds)
    )
    reconcile_task.add_done_callback(_log_reconcile_failure)

    summary_rescan_task: asyncio.Task[None] | None = None
    if bool(getattr(settings, "group_agent_summary_rescan_enabled", True)) and ctx.biz_client is not None:
        summary_rescan_task = asyncio.create_task(
            _summary_rescan_loop(
                repo=AgentRepository(ctx.session_factory),
                biz=ctx.biz_client,
                producer=job_producer,
                summary_service=build_summary_rescan_service(ctx),
                settings=settings,
                interval_seconds=int(
                    getattr(settings, "group_agent_summary_rescan_interval_seconds", 60)
                ),
            )
        )
        summary_rescan_task.add_done_callback(_log_summary_rescan_failure)

    pipeline_task: asyncio.Task[None] | None = None
    if bool(getattr(settings, "group_pipeline_enabled", True)) and ctx.biz_client is not None:
        pipeline_task = asyncio.create_task(
            _pipeline_tick_loop(
                repo=AgentRepository(ctx.session_factory),
                biz=ctx.biz_client,
                pipeline=processor.group_pipeline,
                settings=settings,
                interval_seconds=int(
                    getattr(settings, "group_pipeline_tick_interval_seconds", 30)
                ),
            )
        )
        pipeline_task.add_done_callback(_log_summary_rescan_failure)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    consume_task = asyncio.create_task(consumer.run_forever())
    # 消费循环异常必须可见:否则任务静默死亡,worker"假活"不再消费
    consume_task.add_done_callback(_log_consume_failure)
    await stop_event.wait()
    logger.info("收到停止信号,优雅退出(停止拉新消息,处理完手头消息)…")

    await consumer.stop()
    await consume_task
    await consumer.close()
    await job_producer.close()
    reconcile_task.cancel()
    with suppress(asyncio.CancelledError):
        await reconcile_task
    if summary_rescan_task is not None:
        summary_rescan_task.cancel()
        with suppress(asyncio.CancelledError):
            await summary_rescan_task
    if pipeline_task is not None:
        pipeline_task.cancel()
        with suppress(asyncio.CancelledError):
            await pipeline_task
    await close_core(ctx)
    logger.info("worker 已退出")


def run() -> None:
    """console script 入口:rag-worker."""
    asyncio.run(_run())
