"""game 队列消费者(仅 worker 进程加载)。

统一包住 start → … → complete/fail 生命周期,只处理 kind=game 的作业;
每一步都经 RunEngine.emit 落库 + 广播,持有 SSE 连接的 HTTP 副本据此实时推送。
"""

from __future__ import annotations

import logging

from agent_core.queue import RunJob

from game_server.context import CoreContext
from game_server.mechanisms.kinds import RUN_JOB_KIND_GAME
from game_server.modules.game.service import GameGenerationService

logger = logging.getLogger("game_server.processor")


class RunProcessor:
    def __init__(self, ctx: CoreContext) -> None:
        self._ctx = ctx
        self._generation = GameGenerationService(
            llm=ctx.llm,
            run_engine=ctx.run_engine,
            settings=ctx.settings,
        )

    async def process(self, job: RunJob) -> None:
        if job.kind != RUN_JOB_KIND_GAME:
            raise RuntimeError(f"game-worker 不支持的 kind: {job.kind!r}")
        run = await self._ctx.run_engine.get_run(job.run_id)
        if run is None:
            raise RuntimeError(f"run 不存在: {job.run_id}")

        try:
            await self._ctx.run_engine.start(job.run_id)
            play_url = await self._generation.generate(run)
            await self._ctx.run_engine.complete(job.run_id, play_url)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            await self._ctx.run_engine.fail(job.run_id, message)
            raise
