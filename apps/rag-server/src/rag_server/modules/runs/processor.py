"""runs 队列消费者(仅 worker 进程加载)。

统一包住 start → … → complete/fail 生命周期,按 job.kind 分派(对齐 Node 的 job.name:
ingestion / agent / demo——demo 与真实 agent 任务的 run.kind 都是 agent_task,只能靠入队 kind 区分);
每一步都经 RunEngine.emit 落库 + 广播,持有 SSE 连接的 HTTP 副本据此实时推送。
"""

from __future__ import annotations

import asyncio
import logging

from agent_core.billing import billing_local_user_id
from agent_core.queue import (
    RUN_JOB_KIND_AGENT,
    RUN_JOB_KIND_INGESTION,
    RunJob,
)
from agent_core.run_engine import RunRecord
from sqlalchemy import func, update

from rag_server.context import CoreContext
from rag_server.db.models import Conversation, Message
from rag_server.modules.agent.runner import AgentRunnerService
from rag_server.modules.documents.ingestion import IngestionService

DEMO_STEPS = ("parsing", "chunking", "embedding", "indexing")


class RunProcessor:
    def __init__(self, ctx: CoreContext) -> None:
        self._ctx = ctx
        self._logger = logging.getLogger("rag_server.processor")
        self._ingestion = IngestionService(
            session_factory=ctx.session_factory,
            llm=ctx.llm,
            vector=ctx.vector,
            run_engine=ctx.run_engine,
            settings=ctx.settings,
        )
        self._agent = AgentRunnerService(
            session_factory=ctx.session_factory,
            llm=ctx.llm,
            vector=ctx.vector,
            run_engine=ctx.run_engine,
            settings=ctx.settings,
        )

    # 【RAG-20】按队列 kind 分派一次 run,并统一包住 start → 执行 → complete/fail 生命周期。
    #
    # 【执行流程】先 get_run,查不到直接抛错(队列层会记录/重投);把本地 user id 写进
    # billing_local_user_id 这个 contextvar —— worker 进程没有 JWT,靠它让 UsageReporter
    # 反查出 biz subject 才能查额度、上报用量;然后 start 把 run 置为运行中,按 job.kind
    # 分派:摄取跑 ingest 后 complete("ready"),agent 跑工具编排后 complete("done") 并回写
    # 答案,其余走 demo 假步骤;异常统一 fail(记下原因)再抛出;finally 恢复 contextvar,
    # 不恢复会让同一个消费协程里后续 job 计费记到上一个用户名下。
    async def process(self, job: RunJob) -> None:
        run = await self._ctx.run_engine.get_run(job.run_id)
        if run is None:
            raise RuntimeError(f"run 不存在: {job.run_id}")

        # 计费身份:worker 进程没有 JWT,把本地 user id 放进 contextvar,
        # 本 job 内的 LLM 调用由 UsageReporter 反查成 biz subject 后查额度/上报。
        billing_token = billing_local_user_id.set(job.user_id)
        try:
            await self._ctx.run_engine.start(job.run_id)
            if job.kind == RUN_JOB_KIND_INGESTION:
                await self._ingestion.ingest(run)
                await self._ctx.run_engine.complete(job.run_id, "ready")
            elif job.kind == RUN_JOB_KIND_AGENT:
                await self._agent.run(run)
                await self._ctx.run_engine.complete(job.run_id, "done")
                await self._persist_agent_answer(run)
            else:
                await self._run_demo(job.run_id)
                await self._ctx.run_engine.complete(job.run_id, "done")
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            await self._ctx.run_engine.fail(job.run_id, message)
            raise
        finally:
            billing_local_user_id.reset(billing_token)

    # 【RAG-21】把 agent 的 final_answer 回写成会话里的 assistant 消息,补齐对话历史。
    #
    # 【执行流程】run.conversation_id 为空(旧 /agent/tasks 的 run)直接返回不动;
    # 否则 get_events_since(run_id, 0) 取全量事件,倒序找第一条 final_answer 取 content;
    # 一个事务里插 role=assistant 的 Message 并把 Conversation.updated_at 推到 now 后提交。
    # 整段 try/except:失败只记日志 —— run 事件流才是权威数据,消息只是可重建的视图。
    async def _persist_agent_answer(self, run: RunRecord) -> None:
        """统一入口 agent path:把 final_answer 回写为会话的 assistant 消息。

        仅当 run 挂在 Conversation 下(conversation_id 非空)时回写——旧 /agent/tasks
        的 run 无 conversation_id 不受影响。回写失败只记日志:run 事件流仍是权威,
        消息回写是可重建的视图。
        """
        if run.conversation_id is None:
            return
        try:
            events = await self._ctx.run_engine.get_events_since(run.run_id, 0)
            final = next((e for e in reversed(events) if e.event_type == "final_answer"), None)
            content = str(final.payload.get("content", "")) if final is not None else ""
            async with self._ctx.session_factory() as session:
                session.add(
                    Message(conversation_id=run.conversation_id, role="assistant", content=content)
                )
                await session.execute(
                    update(Conversation)
                    .where(Conversation.id == run.conversation_id)
                    .values(updated_at=func.now())
                )
                await session.commit()
            self._logger.info("agent 答案已回写会话=%s run=%s", run.conversation_id, run.run_id)
        except Exception:
            self._logger.exception("agent 答案回写失败 run=%s", run.run_id)

    async def _run_demo(self, run_id: str) -> None:
        """演示作业的假步骤,仅供 run-engine 链路自检。"""
        total = len(DEMO_STEPS)
        for index, step in enumerate(DEMO_STEPS, start=1):
            await self._ctx.run_engine.emit(
                run_id, "step", {"step": step, "index": index, "total": total}
            )
            await asyncio.sleep(0.2)
