"""worker 进程入口:无 HTTP,只消费 Pulsar 队列(rag-runs).

- 与 HTTP 进程共享同一份核心上下文(DB/Milvus/LLM/biz 客户端);
- 消费 job kind:agent_event(群 @ 应答)与 agent_knowledge_ingest(知识文档摄取);
- 后台周期对账:补偿 pending 开通与 deleted 清理(启动立即跑一次,之后按间隔);
- 优雅退出:收到 SIGTERM/SIGINT → 停止拉新消息 → 处理完手头消息 → 停止对账 → 关闭退出.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress

from agent_core.logging import setup_logging
from agent_core.queue import RunJobConsumer

from rag_server.context import CoreContext, build_core, close_core
from rag_server.modules.agents.ingestion import AgentKnowledgeIngestion
from rag_server.modules.agents.processor import RunProcessor
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.service import AgentService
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


def build_reconcile_service(ctx: CoreContext) -> AgentService:
    """按 CoreContext 装配用于周期对账的 AgentService(无需 HTTP producer)."""
    repo = AgentRepository(ctx.session_factory)
    ingestion = AgentKnowledgeIngestion(
        repo=repo,
        llm=ctx.llm,
        store=ctx.knowledge_store,
        settings=ctx.settings,
    )
    return AgentService(
        repo=repo,
        settings=ctx.settings,
        llm=ctx.llm,
        store=ctx.knowledge_store,
        ingestion=ingestion,
        biz=ctx.biz_client,
        producer=None,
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
# 启动消费者后另起 asyncio 任务跑后台对账(_reconcile_loop),并给消费任务加 done 回调把异常打出来
# (否则任务静默死掉会变成"假活");注册 SIGTERM/SIGINT 信号处理器置 stop_event;收到信号后先 consumer.stop()
# 停止拉新消息、等手头消息处理完,再 close 消费者、取消对账任务、close_core.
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
    processor = RunProcessor(ctx)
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
    reconcile_task.cancel()
    with suppress(asyncio.CancelledError):
        await reconcile_task
    await close_core(ctx)
    logger.info("worker 已退出")


def run() -> None:
    """console script 入口:rag-worker."""
    asyncio.run(_run())
