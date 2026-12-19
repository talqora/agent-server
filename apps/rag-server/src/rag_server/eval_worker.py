# ruff: noqa: RUF001, RUF002, RUF003
"""独立评测 worker 进程：消费 eval_pulsar_topic，与生产群 @ 队列隔离。"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress
from typing import Any

from agent_core.logging import setup_logging
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_EVAL,
    RunJob,
    RunJobConsumer,
)

from rag_server.context import build_core, close_core
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.judge import build_judge_llm
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.runner import AgentEvalRunner
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.eval_worker")


class EvalJobProcessor:
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._repo = EvalRepository(ctx.session_factory)
        self._agent_repo = AgentRepository(ctx.session_factory)
        self._knowledge_repo = KnowledgeBaseRepository(ctx.session_factory)

    async def process(self, job: RunJob) -> None:
        if job.kind != RUN_JOB_KIND_AGENT_EVAL:
            logger.warning("eval worker 收到未知任务 kind=%s run=%s，忽略", job.kind, job.run_id)
            return
        try:
            run_id = int(str(job.run_id).removeprefix("agent-eval-"))
        except ValueError:
            logger.warning("评测任务 run_id 无法解析: %s", job.run_id)
            return
        # 评测不占用户计费额度（显式清空计费 contextvar；真实成本由评测指标单独记账）
        from agent_core.billing import billing_local_user_id, billing_subject

        billing_subject.set(None)
        billing_local_user_id.set(None)
        judge_llm, owned = build_judge_llm(self._ctx.llm, self._ctx.settings)
        runner = AgentEvalRunner(
            repo=self._repo,
            agent_repo=self._agent_repo,
            llm=self._ctx.llm,
            settings=self._ctx.settings,
            session_factory=self._ctx.session_factory,
            knowledge_repo=self._knowledge_repo,
            knowledge_store=self._ctx.knowledge_store,
            judge_llm=judge_llm,
            group_vector_store=getattr(self._ctx, "group_message_vector_store", None),
        )
        try:
            await runner.run(run_id)
        except Exception:
            logger.exception("评测任务异常 run=%s", run_id)
            try:
                await self._repo.mark_run_failed(run_id, "评测任务异常")
            except Exception:
                logger.exception("评测任务失败状态回写失败 run=%s", run_id)
        finally:
            if owned:
                await judge_llm.close()


async def _run() -> None:
    settings = get_settings()
    setup_logging("rag-eval-worker", settings.log_level)
    ctx = await build_core(settings)
    try:
        stale = await EvalRepository(ctx.session_factory).fail_interrupted_runs(
            "eval worker 重启导致评测中断,请重新发起"
        )
        if stale:
            logger.warning("已将 %d 个中断的评测运行标记为 failed", stale)
    except Exception:
        logger.exception("清理中断评测运行失败(忽略,继续启动)")
    processor = EvalJobProcessor(ctx)
    consumer = RunJobConsumer(
        settings.pulsar_url,
        settings.eval_pulsar_topic,
        settings.eval_pulsar_subscription,
        processor.process,
    )
    await consumer.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)
    consume_task = asyncio.create_task(consumer.run_forever())

    def _consume_failure(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("评测消费循环异常退出", exc_info=exc)

    consume_task.add_done_callback(_consume_failure)
    await stop_event.wait()
    logger.info("eval worker 收到停止信号，优雅退出…")
    await consumer.stop()
    await consume_task
    await consumer.close()
    await close_core(ctx)
    logger.info("eval worker 已退出")


def run() -> None:
    asyncio.run(_run())
