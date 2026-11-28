"""game 队列消费者(仅 worker 进程加载)。

统一包住 start → … → complete/fail 生命周期,按 kind 分派:
- game:      首轮生成(一句话需求 → 可玩产物);
- game_edit: 多轮修改(当前规格 + 指令 → 新规格,自优化闭环);
每一步都经 RunEngine.emit 落库 + 广播,持有 SSE 连接的 HTTP 副本据此实时推送。
"""

from __future__ import annotations

import logging

from agent_core.billing import billing_local_user_id
from agent_core.queue import RunJob

from game_server.context import CoreContext
from game_server.db.session_store import SqlAlchemyGameSessionStore
from game_server.mechanisms.kinds import RUN_JOB_KIND_GAME, RUN_JOB_KIND_GAME_EDIT
from game_server.modules.game.service import GameGenerationService

logger = logging.getLogger("game_server.processor")


class RunProcessor:
    def __init__(self, ctx: CoreContext) -> None:
        self._ctx = ctx
        self._generation = GameGenerationService(
            llm=ctx.llm,
            run_engine=ctx.run_engine,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
        )

    async def process(self, job: RunJob) -> None:
        run = await self._ctx.run_engine.get_run(job.run_id)
        if run is None:
            raise RuntimeError(f"run 不存在: {job.run_id}")

        # 计费身份:worker 进程没有 JWT,把本地 user id 放进 contextvar,
        # 本 job 内的 LLM 调用由 UsageReporter 反查成 biz subject 后查额度/上报。
        billing_token = billing_local_user_id.set(job.user_id)
        try:
            await self._ctx.run_engine.start(job.run_id)
            if job.kind == RUN_JOB_KIND_GAME:
                play_url = await self._generation.generate(run)
            elif job.kind == RUN_JOB_KIND_GAME_EDIT:
                play_url = await self._generation.edit(run)
            else:
                raise RuntimeError(f"game-worker 不支持的 kind: {job.kind!r}")
            await self._ctx.run_engine.complete(job.run_id, play_url)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            await self._ctx.run_engine.fail(job.run_id, message)
            await self._notify_failure(job, message)
            raise
        finally:
            billing_local_user_id.reset(billing_token)

    async def _notify_failure(self, job: RunJob, reason: str) -> None:
        """生成/修改失败时在会话里落一条 assistant 说明:失败原因在对话面板可见,
        而不是只有前端 toast;同时明确「旧作品已保留」(修改轮失败安全)。"""
        try:
            store = SqlAlchemyGameSessionStore(self._ctx.session_factory)
            session_id = await store.get_session_id_of_run(job.run_id)
            if session_id is None:
                return
            await store.append_message(
                session_id,
                role="assistant",
                content=f"这一轮没能通过自测,已保留你当前的作品。原因:{reason[:200]}",
                run_id=job.run_id,
            )
        except Exception:
            logger.warning("失败说明消息落库失败 run=%s", job.run_id, exc_info=True)
