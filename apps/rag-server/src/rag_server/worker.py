"""worker 进程入口:无 HTTP,只消费 Pulsar 队列(rag-runs)。

与 Node 版对齐(apps/node-server/src/main.worker.ts):
- 与 HTTP 进程共享同一份核心上下文(DB/Redis/Milvus/LLM/RunEngine);
- 优雅退出:收到 SIGTERM/SIGINT → 停止拉新消息 → 处理完手头消息 → 关闭退出。
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress

from agent_core.logging import setup_logging
from agent_core.queue import RunJobConsumer

from rag_server.context import build_core, close_core
from rag_server.modules.runs.processor import RunProcessor
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.worker")


def _log_consume_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("消费循环异常退出", exc_info=exc)


# 【RAG-19】worker 主循环:建上下文 → 起消费者 → 等停止信号 → 优雅收尾退出。
#
# 【执行流程】先 build_core 建与 HTTP 进程同构的依赖,再造 RunProcessor(真正的处理函数)
# 和 RunJobConsumer(把队列消息逐条交给 processor.process);给 SIGTERM/SIGINT 注册回调,
# 回调只 set 一个 asyncio.Event(信号处理函数里不能做耗时操作);接着 create_task 跑
# run_forever 并挂 done 回调 —— 消费循环异常退出必须打日志,否则进程还活着却不消费(踩过);
# stop_event.wait() 阻塞到信号后:stop 停止拉新消息 → await 消费任务把手头消息处理完 →
# close 消费者 → close_core,一条消息不会处理到一半被掐断。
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

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    consume_task = asyncio.create_task(consumer.run_forever())
    # 消费循环异常必须可见:否则任务静默死亡,worker"假活"不再消费(踩过)
    consume_task.add_done_callback(_log_consume_failure)
    await stop_event.wait()
    logger.info("收到停止信号,优雅退出(停止拉新消息,处理完手头消息)…")

    await consumer.stop()
    await consume_task
    await consumer.close()
    await close_core(ctx)
    logger.info("worker 已退出")


def run() -> None:
    """console script 入口:rag-worker。"""
    asyncio.run(_run())
