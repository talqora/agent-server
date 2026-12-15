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
    RUN_JOB_KIND_AGENT_EVENT,
    RUN_JOB_KIND_INGESTION,
    RunJob,
)
from agent_core.run_engine import RunRecord
from sqlalchemy import func, select, update

from rag_server.context import CoreContext
from rag_server.db.models import Conversation, InboundEvent, Message
from rag_server.modules.agent.runner import AgentRunnerService
from rag_server.modules.documents.ingestion import IngestionService
from rag_server.modules.group_agent.orchestrator import GroupAgentOrchestrator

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
            chat_index=ctx.chat_index,
            biz_client=ctx.biz_client,
            memory=ctx.memories,
            subject_resolver=ctx.user_store.find_subject_by_id,
        )
        # 群化身编排(需求 2):仅当 biz 通道已装配且开关打开;否则事件只标记不编排
        self._group_agent: GroupAgentOrchestrator | None = None
        if ctx.biz_client is not None and ctx.settings.group_agent_enabled:
            self._group_agent = GroupAgentOrchestrator(
                session_factory=ctx.session_factory,
                llm=ctx.llm,
                biz=ctx.biz_client,
                settings=ctx.settings,
                memory=ctx.memories,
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
        # biz 桥接事件:run_id 只是 inbound_events 行定位,runs 表无对应行,
        # 必须在 run_engine 查表之前短路(S2 再换成真正的编排)
        if job.kind == RUN_JOB_KIND_AGENT_EVENT:
            await self._process_agent_event(job)
            return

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
        content = ""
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

        # S4 记忆提取:仅面板对话(conversation 挂载的 run)触发;群聊默认不写入。
        # best-effort:提取失败不打断 run 收敛(方法内部已兜底)。
        await self._ctx.memories.extract_from_dialogue(
            user_id=run.user_id,
            task=run.task,
            answer=content,
            source_ref={"conversationId": run.conversation_id, "runId": run.run_id},
        )

    async def _run_demo(self, run_id: str) -> None:
        """演示作业的假步骤,仅供 run-engine 链路自检。"""
        total = len(DEMO_STEPS)
        for index, step in enumerate(DEMO_STEPS, start=1):
            await self._ctx.run_engine.emit(
                run_id, "step", {"step": step, "index": index, "total": total}
            )
            await asyncio.sleep(0.2)

    async def _process_agent_event(self, job: RunJob) -> None:
        """biz 事件处理:group_mention → 群化身编排(需求 2);其它类型仅标记。

        run_id 形如 agent-event-<inbound_events.id>。解析失败只记日志不崩溃
        (消息随之 ack,避免毒消息无限重投);事件行 status 是幂等闸:
        received → 处理并标记 processed;已 processed(重投)→ 直接跳过。
        DB/编排异常同样只记日志——本分支没有 run_engine 的失败状态可挂,
        重投只会空转;回复侧还有 clientMsgId 幂等兜底。
        """
        try:
            event_id = int(job.run_id.removeprefix("agent-event-"))
        except ValueError:
            self._logger.warning("agent_event run_id 无法解析,跳过: %s", job.run_id)
            return
        try:
            payload = await self._load_inbound_event(event_id)
            if payload is None:
                return  # 事件不存在或已处理(重投)
            if payload.get("type") == "group_mention" and self._group_agent is not None:
                await self._group_agent.handle_group_mention(payload)
            elif payload.get("type") == "message_created":
                # S3 聊天索引:对开启索引的用户增量 upsert 事件携带的原文
                await self._ctx.chat_index.handle_message_created(payload)
            elif payload.get("type") == "user_mentioned":
                # S6 主动引擎:感知 → 决策 → 提醒/起草/受控代答
                await self._ctx.proactive.handle_user_mentioned(payload)
            await self._mark_event_processed(event_id)
        except Exception:
            self._logger.exception("inbound_event 处理失败 id=%s", event_id)

    async def _load_inbound_event(self, event_id: int) -> dict | None:
        """取事件行 payload;行不存在或已 processed 返回 None(幂等闸)。"""
        async with self._ctx.session_factory() as session:
            event = await session.scalar(select(InboundEvent).where(InboundEvent.id == event_id))
        if event is None:
            self._logger.warning("inbound_event 行不存在 id=%s", event_id)
            return None
        if event.status == "processed":
            self._logger.info("inbound_event 已处理(重投),跳过 id=%s", event_id)
            return None
        return event.payload

    async def _mark_event_processed(self, event_id: int) -> None:
        async with self._ctx.session_factory() as session:
            result = await session.execute(
                update(InboundEvent)
                .where(InboundEvent.id == event_id, InboundEvent.status == "received")
                .values(status="processed", processed_at=func.now())
            )
            await session.commit()
        if result.rowcount == 0:
            self._logger.warning("inbound_event 标记失败(行不存在或已处理) id=%s", event_id)
        else:
            self._logger.info("inbound_event 已处理 id=%s", event_id)
