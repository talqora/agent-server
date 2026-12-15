"""worker 任务处理器:消费 Pulsar RunJob,按 kind 分派。

- agent_event:run_id=agent-event-<inbound_events.id> → 加载事件行(processed 幂等闸)
  → 仅处理 group_mention → AgentResponder;
- agent_knowledge_ingest:run_id=agent-doc-<agent_documents.id> → 解析/切分/embedding/
  双写分片与向量(状态直接看 AgentDocument 行,不再使用旧 runs/run_events 表)。

异常只记日志不使 worker 崩溃(消息随之 ack,避免毒消息无限重投;回复侧仍有
clientMsgId 幂等兜底)。
"""

from __future__ import annotations

import logging
from typing import Any, cast

from agent_core.billing import billing_local_user_id
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_EVENT,
    RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST,
    RunJob,
)
from sqlalchemy import func, select, update

from rag_server.context import CoreContext
from rag_server.db.models import InboundEvent
from rag_server.modules.agents.ingestion import AgentKnowledgeIngestion
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.responder import AgentResponder
from rag_server.modules.agents.retriever import AgentKnowledgeRetriever


class RunProcessor:
    def __init__(self, ctx: CoreContext) -> None:
        self._ctx = ctx
        self._logger = logging.getLogger("rag_server.processor")
        self._repo = AgentRepository(ctx.session_factory)
        self._ingestion = AgentKnowledgeIngestion(
            repo=self._repo,
            llm=ctx.llm,
            store=ctx.knowledge_store,
            settings=ctx.settings,
        )
        self._responder: AgentResponder | None = None
        if ctx.biz_client is not None:
            retriever = AgentKnowledgeRetriever(
                repo=self._repo, llm=ctx.llm, store=ctx.knowledge_store
            )
            self._responder = AgentResponder(
                repo=self._repo,
                llm=ctx.llm,
                biz=ctx.biz_client,
                settings=ctx.settings,
                retriever=retriever,
            )

    async def process(self, job: RunJob) -> None:
        if job.kind == RUN_JOB_KIND_AGENT_EVENT:
            await self._process_agent_event(job)
            return
        if job.kind == RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST:
            await self._process_knowledge_ingest(job)
            return
        self._logger.warning("未知 job.kind,忽略: run=%s kind=%s", job.run_id, job.kind)

    async def _process_knowledge_ingest(self, job: RunJob) -> None:
        try:
            document_id = int(job.run_id.removeprefix("agent-doc-"))
        except ValueError:
            self._logger.warning("agent_knowledge_ingest run_id 无法解析,跳过: %s", job.run_id)
            return
        token = billing_local_user_id.set(job.user_id)
        try:
            await self._ingestion.ingest_document(document_id)
        except Exception:
            self._logger.exception("知识文档摄取失败 doc=%s", document_id)
        finally:
            billing_local_user_id.reset(token)

    async def _process_agent_event(self, job: RunJob) -> None:
        try:
            event_id = int(job.run_id.removeprefix("agent-event-"))
        except ValueError:
            self._logger.warning("agent_event run_id 无法解析,跳过: %s", job.run_id)
            return
        try:
            payload = await self._load_inbound_event(event_id)
        except Exception:
            self._logger.exception("inbound_event 加载失败 id=%s", event_id)
            return
        if payload is None:
            return  # 事件不存在或已处理(重投)
        try:
            if payload.get("type") == "group_mention":
                if self._responder is None:
                    self._logger.warning(
                        "biz 通道未装配,跳过 group_mention 应答 event=%s", event_id
                    )
                else:
                    await self._responder.handle_group_mention(payload)
            else:
                self._logger.warning(
                    "未知事件类型,无动作 event=%s type=%s", event_id, payload.get("type")
                )
        except Exception:
            self._logger.exception("inbound_event 处理失败 id=%s", event_id)
        finally:
            # 事件是叫醒信号:无论处理成功或异常,best-effort 标记 processed,
            # 避免毒事件永久卡在 received(回复侧另有 clientMsgId 幂等兜底)。
            try:
                await self._mark_event_processed(event_id)
            except Exception:
                self._logger.exception("inbound_event 标记 processed 失败 id=%s", event_id)

    async def _load_inbound_event(self, event_id: int) -> dict[str, Any] | None:
        async with self._ctx.session_factory() as session:
            event = await session.scalar(select(InboundEvent).where(InboundEvent.id == event_id))
        if event is None:
            self._logger.warning("inbound_event 行不存在 id=%s", event_id)
            return None
        if event.status == "processed":
            self._logger.info("inbound_event 已处理(重投),跳过 id=%s", event_id)
            return None
        return dict(event.payload or {})

    async def _mark_event_processed(self, event_id: int) -> None:
        async with self._ctx.session_factory() as session:
            result = cast(
                Any,
                await session.execute(
                    update(InboundEvent)
                    .where(InboundEvent.id == event_id, InboundEvent.status == "received")
                    .values(status="processed", processed_at=func.now())
                ),
            )
            await session.commit()
        if result.rowcount == 0:
            self._logger.warning("inbound_event 标记失败(行不存在或已处理) id=%s", event_id)
        else:
            self._logger.info("inbound_event 已处理 id=%s", event_id)
