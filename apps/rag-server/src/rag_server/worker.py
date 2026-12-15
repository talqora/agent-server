"""worker 进程入口:无 HTTP,只消费 Pulsar 队列(rag-runs)。

- 与 HTTP 进程共享同一份核心上下文(DB/Milvus/LLM/biz 客户端);
- 消费 job kind:agent_event(群 @ 应答)与 agent_knowledge_ingest(知识文档摄取);
- 后台周期对账:补偿 pending 开通与 deleted 清理(启动立即跑一次,之后按间隔);
- 优雅退出:收到 SIGTERM/SIGINT → 停止拉新消息 → 处理完手头消息 → 停止对账 → 关闭退出。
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
    """按 CoreContext 装配用于周期对账的 AgentService(无需 HTTP producer)。"""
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
    """执行一轮对账,返回 (pending 补齐数, deleted 清理数)。"""
    pending = await service.reconcile_pending_agents()
    deleted = await service.reconcile_deleted_agents()
    return pending, deleted


async def _reconcile_loop(service: AgentService, interval_seconds: int) -> None:
    """后台周期对账:启动立即执行一次,之后每 interval 秒一次;异常记日志不退出。"""
    interval = max(1, int(interval_seconds))
    while True:
        try:
            pending, deleted = await reconcile_agents_once(service)
            if pending or deleted:
                logger.info("Agent 对账完成 pending=%d deleted=%d", pending, deleted)
        except Exception:
            logger.exception("Agent 后台对账失败(下轮重试)")
        await asyncio.sleep(interval)


async def _run() -> None:
    settings = get_settings()
    setup_logging("rag-worker", settings.log_level)

    ctx = await build_core(settings)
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
    """console script 入口:rag-worker。"""
    asyncio.run(_run())
