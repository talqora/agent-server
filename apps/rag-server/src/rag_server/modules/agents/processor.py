"""worker 任务处理器:消费 Pulsar RunJob,按 kind 分派。

- agent_event:run_id=agent-event-<inbound_events.id> → 加载事件行(processed 幂等闸)
  → 仅处理 group_mention → AgentResponder(按 Agent 授权知识库检索);
- kb_knowledge_ingest:run_id=kb-doc-<knowledge_base_documents.id> → 从 COS 读原文件、
  解析/切分/embedding/双写分片与向量(状态看 KnowledgeBaseDocument 行);
- agent_eval:run_id=agent-eval-<agent_eval_runs.id> → 在后台 asyncio 任务中执行评测
  (不等它跑完就返回,避免长时间评测阻塞群 @ 事件消费)。

异常只记日志不使 worker 崩溃(消息随之 ack,避免毒消息无限重投;回复侧仍有
clientMsgId 幂等兜底)。
"""

# 新增作业类型 agent_summary / agent_memory_manage / agent_message_event 的分派见 RAG-11;
# 对应处理函数注释见 RAG-116、RAG-117 与 RAG-120 起。

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, cast

from agent_core.billing import billing_local_user_id, billing_subject
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_EVAL,
    RUN_JOB_KIND_AGENT_EVENT,
    RUN_JOB_KIND_AGENT_MEMORY_MANAGE,
    RUN_JOB_KIND_AGENT_MESSAGE_EVENT,
    RUN_JOB_KIND_AGENT_SUMMARY,
    RUN_JOB_KIND_KB_KNOWLEDGE_INGEST,
    RunJob,
)
from sqlalchemy import func, select, update

from rag_server.context import CoreContext
from rag_server.db.models import InboundEvent
from rag_server.modules.agents.group_retriever import GroupMemoryRetriever
from rag_server.modules.agents.memory import MemoryStore
from rag_server.modules.agents.memory_manager import MemoryManagerService
from rag_server.modules.agents.pipeline import GroupMemoryPipelineService, GroupMemoryStore
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.responder import AgentResponder
from rag_server.modules.agents.summary import SummaryService, SummaryStore
from rag_server.modules.evals.judge import build_judge_llm
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.runner import AgentEvalRunner
from rag_server.modules.knowledge.ingestion import KnowledgeIngestion
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever

_SUMMARY_RUN_RE = re.compile(r"^agent-summary-(\d+)-(\d+)$")
_MEMORY_MANAGE_RUN_RE = re.compile(r"^agent-memory-manage-(\d+)-(\d+)$")
_MESSAGE_EVENT_RUN_RE = re.compile(r"^message-event-(\d+)$")


class RunProcessor:
    # 【RAG-114】按 CoreContext 装配知识摄取、摘要、记忆整理、群记忆流水线与应答器。
    #
    # 【执行流程】保存 ctx 与 producer;新建 AgentRepository、KnowledgeBaseRepository、MemoryStore、SummaryStore、
    # GroupMemoryStore,并构造 KnowledgeIngestion、SummaryService、MemoryManagerService、
    # GroupMemoryPipelineService、GroupMemoryRetriever;biz 可用时再装配 AgentResponder(带 L5 检索)与评测仓储。
    def __init__(self, ctx: CoreContext, producer: Any | None = None) -> None:
        self._ctx = ctx
        self._producer = producer
        self._logger = logging.getLogger("rag_server.processor")
        self._repo = AgentRepository(ctx.session_factory)
        self._knowledge_repo = KnowledgeBaseRepository(ctx.session_factory)
        self._ingestion = KnowledgeIngestion(
            repo=self._knowledge_repo,
            llm=ctx.llm,
            store=ctx.knowledge_store,
            settings=ctx.settings,
            storage=ctx.document_storage,
        )
        self._memory_store = MemoryStore(ctx.session_factory)
        self._summary_store = SummaryStore(ctx.session_factory)
        self._summary_service = SummaryService(
            store=self._summary_store,
            repo=self._repo,
            llm=ctx.llm,
            biz=ctx.biz_client,
            settings=ctx.settings,
        )
        self._memory_manager = MemoryManagerService(
            store=self._memory_store,
            repo=self._repo,
            llm=ctx.llm,
            biz=ctx.biz_client,
            settings=ctx.settings,
        )
        self._pipeline_store = GroupMemoryStore(ctx.session_factory)
        self._group_pipeline = GroupMemoryPipelineService(
            store=self._pipeline_store,
            repo=self._repo,
            llm=ctx.llm,
            biz=ctx.biz_client,
            settings=ctx.settings,
            vector_store=getattr(ctx, "group_message_vector_store", None),
        )
        self._group_retriever = GroupMemoryRetriever(
            store=self._pipeline_store,
            settings=ctx.settings,
            llm=ctx.llm,
            vector_store=getattr(ctx, "group_message_vector_store", None),
        )
        self._responder: AgentResponder | None = None
        if ctx.biz_client is not None:
            retriever = KnowledgeRetriever(
                repo=self._knowledge_repo, llm=ctx.llm, store=ctx.knowledge_store
            )
            self._responder = AgentResponder(
                repo=self._repo,
                llm=ctx.llm,
                biz=ctx.biz_client,
                settings=ctx.settings,
                retriever=retriever,
                memory_store=self._memory_store,  # type: ignore[arg-type]
                summary_store=self._summary_store,  # type: ignore[arg-type]
                job_sender=producer,
                memory_retriever=(
                    self._group_retriever
                    if bool(getattr(ctx.settings, "l5_context_v2_enabled", True))
                    else None
                ),
            )
        self._eval_repo = EvalRepository(ctx.session_factory)
        self._eval_tasks: set[asyncio.Task[None]] = set()

    # 【RAG-11】按 job.kind 把 Pulsar 消费到的任务分派给对应处理器。
    #
    # 【执行流程】agent_event 交给 _process_agent_event;kb_knowledge_ingest 交给 _process_knowledge_ingest;
    # agent_eval 丢后台任务立即返回(不阻塞消费);agent_summary 交给 _process_summary_job;
    # agent_memory_manage 交给 _process_memory_manage_job;agent_message_event 交给
    # _process_message_event_job;其它未知 kind 记警告忽略。
    async def process(self, job: RunJob) -> None:
        if job.kind == RUN_JOB_KIND_AGENT_EVENT:
            await self._process_agent_event(job)
            return
        if job.kind == RUN_JOB_KIND_KB_KNOWLEDGE_INGEST:
            await self._process_knowledge_ingest(job)
            return
        if job.kind == RUN_JOB_KIND_AGENT_EVAL:
            self._spawn_eval(job)
            return
        if job.kind == RUN_JOB_KIND_AGENT_SUMMARY:
            await self._process_summary_job(job)
            return
        if job.kind == RUN_JOB_KIND_AGENT_MEMORY_MANAGE:
            await self._process_memory_manage_job(job)
            return
        if job.kind == RUN_JOB_KIND_AGENT_MESSAGE_EVENT:
            await self._process_message_event_job(job)
            return
        self._logger.warning("未知 job.kind,忽略: run=%s kind=%s", job.run_id, job.kind)

    # 【RAG-115】返回本处理器装配好的 GroupMemoryPipelineService 实例。
    #
    # 【执行流程】只用 @property 暴露内部 _group_pipeline 引用,供 worker 的 _pipeline_tick_loop 传入
    # pipeline_tick_once 周期调用;不创建新实例、不做额外初始化。
    @property
    def group_pipeline(self) -> GroupMemoryPipelineService:
        return self._group_pipeline

    # 【RAG-116】解析 message-event-<id> 作业并驱动群记忆流水线处理对应消息事件。
    #
    # 【执行流程】用正则从 job.run_id 解析 event_id(不匹配记 warn 跳过);调 group_pipeline.process_message_event
    # 处理该事件,成功记 info(含 status/op/scopes),异常记 exception(消息已 ack,由 pending 补扫兜底)。
    async def _process_message_event_job(self, job: RunJob) -> None:
        match = _MESSAGE_EVENT_RUN_RE.match(job.run_id)
        if not match:
            self._logger.warning("agent_message_event run_id 无法解析,跳过: %s", job.run_id)
            return
        event_id = int(match.group(1))
        try:
            stats = await self._group_pipeline.process_message_event(event_id)
            self._logger.info(
                "群消息事件处理完成 run=%s status=%s op=%s scopes=%s",
                job.run_id,
                stats.get("status"),
                stats.get("op"),
                stats.get("scopes"),
            )
        except Exception:
            self._logger.exception("群消息事件处理异常 run=%s", job.run_id)

    # 【RAG-117】解析 agent-summary-<agentId>-<groupId> 作业,执行摘要并在仍有积压时续投。
    #
    # 【执行流程】正则解析 agent_id/group_id(失败跳过);调 summary_service.run_job 增量摘要,记完成日志;
    # 若返回 has_more=True 且 producer 存在,再发一条同 run_id 的 agent_summary 作业继续追平,
    # 异常记 exception 不抛出。
    #
    # 【潜在问题/优化方向】续投没有次数上限且没有退避,若某群持续有大量历史会连续占用 worker;可加最大续投次数或延迟投递。
    async def _process_summary_job(self, job: RunJob) -> None:
        match = _SUMMARY_RUN_RE.match(job.run_id)
        if not match:
            self._logger.warning("agent_summary run_id 无法解析,跳过: %s", job.run_id)
            return
        agent_id, group_id = int(match.group(1)), int(match.group(2))
        try:
            stats = await self._summary_service.run_job(agent_id, group_id)
            self._logger.info(
                "agent_summary 作业完成 run=%s status=%s old_watermark=%s new_watermark=%s "
                "batches=%s has_more=%s tail_first_seq=%s",
                job.run_id,
                stats.get("status"),
                stats.get("old_watermark"),
                stats.get("new_watermark"),
                stats.get("batches"),
                stats.get("has_more"),
                stats.get("tail_first_seq"),
            )
            # 自动追平: 单批达到上限/仍有更深积压时续投同一摘要任务,直到水位追到尾窗起点之前
            if stats.get("has_more") and self._producer is not None:
                await self._producer.send(
                    RunJob(
                        run_id=job.run_id,
                        user_id=job.user_id,
                        kind=RUN_JOB_KIND_AGENT_SUMMARY,
                    )
                )
                self._logger.info(
                    "agent_summary 仍有积压,已续投追平 run=%s", job.run_id
                )
        except Exception:
            self._logger.exception("agent_summary 作业异常 run=%s", job.run_id)

    async def _process_memory_manage_job(self, job: RunJob) -> None:
        match = _MEMORY_MANAGE_RUN_RE.match(job.run_id)
        if not match:
            self._logger.warning("agent_memory_manage run_id 无法解析,跳过: %s", job.run_id)
            return
        agent_id, group_id = int(match.group(1)), int(match.group(2))
        try:
            stats = await self._memory_manager.run_job(agent_id, group_id)
            self._logger.info(
                "agent_memory_manage 作业完成 run=%s status=%s", job.run_id, stats.get("status")
            )
        except Exception:
            self._logger.exception("agent_memory_manage 作业异常 run=%s", job.run_id)

    # 【RAG-63】把 agent_eval 作业启动为后台任务(评测可能跑数十秒~数分钟,不阻塞群 @ 消费)。
    #
    # 【执行流程】从 run_id(agent-eval-<agent_eval_runs.id>)解析 run id,解析失败跳过;
    # 用 asyncio.create_task 起后台协程并把 task 放进集合防被 GC,完成回调里移除自己。
    def _spawn_eval(self, job: RunJob) -> None:
        try:
            run_id = int(job.run_id.removeprefix("agent-eval-"))
        except ValueError:
            self._logger.warning("agent_eval run_id 无法解析,跳过: %s", job.run_id)
            return
        task = asyncio.create_task(self._run_eval_job(run_id))
        self._eval_tasks.add(task)
        task.add_done_callback(self._eval_tasks.discard)

    # 【RAG-64】后台执行一次评测:清空计费上下文 → 装配(可选独立)裁判客户端 → 跑 AgentEvalRunner。
    #
    # 【执行流程】先显式把 billing_subject/billing_local_user_id 置空,保证评测调用不占用户额度;
    # 调 build_judge_llm 按配置取裁判客户端(未配独立模型复用主 LLM),构造 Runner 执行 run;
    # 异常兜底把 run 置 failed 并记日志;finally 关闭本任务自建的独立裁判客户端。
    async def _run_eval_job(self, run_id: int) -> None:
        billing_subject.set(None)
        billing_local_user_id.set(None)
        judge_llm, owned = build_judge_llm(self._ctx.llm, self._ctx.settings)
        try:
            runner = AgentEvalRunner(
                repo=self._eval_repo,
                agent_repo=self._repo,
                llm=self._ctx.llm,
                judge_llm=judge_llm,
                settings=self._ctx.settings,
                knowledge_store=self._ctx.knowledge_store,
                knowledge_repo=self._knowledge_repo,
            )
            await runner.run(run_id)
        except Exception:
            self._logger.exception("评测任务异常 run=%s", run_id)
            try:
                await self._eval_repo.mark_run_failed(run_id, "评测任务异常")
            except Exception:
                self._logger.exception("评测任务失败状态回写失败 run=%s", run_id)
        finally:
            if owned:
                await judge_llm.close()

    # 【RAG-13】解析 kb_knowledge_ingest 作业并触发对应知识库文档的异步摄取。
    #
    # 【执行流程】从 run_id(kb-doc-<文档id>)解析文档 id(失败跳过)→把计费本地用户 id 放进 contextvar→
    # 调 KnowledgeIngestion.ingest_document(异常记日志不重抛)→finally 恢复 contextvar。
    async def _process_knowledge_ingest(self, job: RunJob) -> None:
        try:
            document_id = int(job.run_id.removeprefix("kb-doc-"))
        except ValueError:
            self._logger.warning("kb_knowledge_ingest run_id 无法解析,跳过: %s", job.run_id)
            return
        token = billing_local_user_id.set(job.user_id)
        try:
            await self._ingestion.ingest_document(document_id)
        except Exception:
            self._logger.exception("知识库文档摄取失败 doc=%s", document_id)
        finally:
            billing_local_user_id.reset(token)

    # 【RAG-12】处理一条 agent_event 作业:用事件行状态做幂等闸,分发应答,最后标记已处理。
    #
    # 【执行流程】先从 run_id(agent-event-<inbound_events.id>)解析事件 id,解析失败跳过;调 _load_inbound_event
    # 读事件行——行不存在或 status 已是 processed(重复投递)就跳过,保证同一事件最多应答一次;
    # 再按 payload.type 分派,group_mention 交给 responder.handle_group_mention(该部件未装配则记警告跳过);
    # 无论处理成功或异常,finally 里都尽力调 _mark_event_processed 把状态置 processed,避免毒消息卡在 received。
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
