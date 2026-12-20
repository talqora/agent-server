"""rag-server ORM 模型(PostgreSQL,schema=rag)。

保留:
- users:本地/联合身份映射;
- inbound_events:biz 事件 webhook 幂等接收表;
- agents:用户自建 Agent 定义;
- agent_eval_*:Agent 效果评测平台。

知识库域(独立于 Agent,通过 agent_knowledge_grants 显式授权):
- knowledge_bases:知识库定义与所有者;
- knowledge_base_items:文本知识条目;
- knowledge_base_documents:文档元数据与原对象 key;
- knowledge_base_chunks:分片正文(PG 权威,向量存 Milvus knowledge_base_chunks);
- knowledge_base_events:知识库变更历史(append-only);
- agent_knowledge_grants:Agent ↔ 知识库授权关系(permission=query)。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_core.db import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = "rag"


# ============ 用户(保留) ============
class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_users_issuer_subject"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(128))
    role_code: Mapped[str] = mapped_column(String(32))
    # 联合身份(our-chat IdP):按 (issuer, subject) 映射本地自增主键;本地用户两列为 NULL
    issuer: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ biz 事件幂等接收表(保留) ============
class InboundEvent(Base):
    """biz 事件 webhook 的幂等接收表。

    唯一键 (server_msg_id, event_type) 是幂等去重键(biz 至少一次投递);
    status: received(已接收)→ processed(worker 已处理);
    payload 存 biz 原始线格式(camelCase)。本期 event_type 只会有 group_mention。
    """

    __tablename__ = "inbound_events"
    __table_args__ = (
        UniqueConstraint("server_msg_id", "event_type", name="uq_inbound_events_dedup"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_msg_id: Mapped[int] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'received'"))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ Agent 定义 ============
class Agent(Base):
    """用户自建 Agent 的定义(名称/头像/简介/要求/状态)。

    owner_user_id 是本地 rag.users.id(面板鉴权与计费归属);
    biz_bot_user_id 是 biz 侧 bot 用户 id(IM 身份),开通成功后回填;
    status: pending(等待 biz 开通) / active / disabled / deleted。
    生命周期:创建先落 pending → biz 开通成功回填 bot id 并置 active → 删除置 deleted,
    cleaned_at 为 NULL 表示 revoke/知识清理还没做完,留给 worker 后台对账重试。
    """

    __tablename__ = "agents"
    __table_args__ = (
        Index("ix_agents_owner_status", "owner_user_id", "status"),
        UniqueConstraint("biz_bot_user_id", name="uq_agents_biz_bot_user_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    biz_bot_user_id: Mapped[int | None] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(64))
    avatar: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(String(500))
    instructions: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default=text("'active'")
    )
    # 删除后的清理完成时间:NULL 表示 deleted 但仍待 revoke/清理(对账只扫该集合)
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 知识库(用户级资产) ============
class KnowledgeBase(Base):
    """用户知识库定义;owner_user_id 是唯一归属与权限锚点(本期不做用户间共享)."""

    __tablename__ = "knowledge_bases"
    __table_args__ = (Index("ix_knowledge_bases_owner_id", "owner_user_id", "id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(500), default="", server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 知识库文本条目 ============
class KnowledgeBaseItem(Base):
    __tablename__ = "knowledge_base_items"
    __table_args__ = (Index("ix_knowledge_base_items_kb", "kb_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kb_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(120), default="", server_default=text("''"))
    content: Mapped[str] = mapped_column(Text)
    # pending / ready / failed
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'")
    )
    error_msg: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 知识库文档元数据 ============
class KnowledgeBaseDocument(Base):
    __tablename__ = "knowledge_base_documents"
    __table_args__ = (Index("ix_knowledge_base_documents_kb", "kb_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kb_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE")
    )
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    # 原始文档在对象存储(COS/S3)中的完整对象 key(含配置前缀);bucket 由环境配置决定
    object_key: Mapped[str] = mapped_column(String(512))
    # queued / processing / ready / failed
    status: Mapped[str] = mapped_column(String(32))
    error_msg: Mapped[str | None] = mapped_column(Text)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 知识库分片(PG 权威) ============
class KnowledgeBaseChunk(Base):
    __tablename__ = "knowledge_base_chunks"
    __table_args__ = (
        Index(
            "ix_knowledge_base_chunks_source",
            "kb_id",
            "source_type",
            "source_id",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kb_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE")
    )
    source_type: Mapped[str] = mapped_column(String(8))  # text / doc
    source_id: Mapped[int] = mapped_column(BigInteger)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    vector_id: Mapped[str] = mapped_column(String(64))
    # 稳定外部文档标识(评测语料映射/引用); 普通用户知识可留空
    doc_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # 结构/富化元数据(261219 优化方向 04/10;可空,旧数据兼容)
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    section_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    chunk_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    parent_chunk_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parser_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chunker_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ 知识库变更历史(append-only) ============
class KnowledgeBaseEvent(Base):
    """知识库变更历史快照:文本条目/文档的增删改、重试与摄取结果。

    只追加不更新,按 (kb_id, id) 倒序分页查询;条目/文档删除后历史仍保留快照,
    知识库删除时随表清理。
    """

    __tablename__ = "knowledge_base_events"
    __table_args__ = (
        Index("ix_knowledge_base_events_kb_id_id", "kb_id", "id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kb_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE")
    )
    action: Mapped[str] = mapped_column(String(32))
    target_type: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    title: Mapped[str] = mapped_column(String(160), default="", server_default=text("''"))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ Agent 知识库授权 ============
class AgentKnowledgeGrant(Base):
    """Agent 对知识库的显式授权(仅同 owner 的 Agent 与 KnowledgeBase 之间生效).

    permission 当前仅允许 query(可检索用于群 @ 应答/知识库对话);schema 预留后续扩展。
    Agent 删除 cascade 清理授权;知识库删除 cascade 清理授权。
    """

    __tablename__ = "agent_knowledge_grants"
    __table_args__ = (Index("ix_agent_knowledge_grants_kb", "kb_id"), {"schema": SCHEMA})

    agent_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE"), primary_key=True
    )
    kb_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(
        String(16), default="query", server_default=text("'query'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ Agent 效果评测平台 ============
class AgentEvalDataset(Base):
    """评测集定义 + 沙盒 fixture(instructions/knowledge 条目,供内置基准离线可复现)。"""

    __tablename__ = "agent_eval_datasets"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_agent_eval_datasets_slug"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    version: Mapped[str] = mapped_column(String(32), default="1.0", server_default=text("'1.0'"))
    schema_version: Mapped[str] = mapped_column(
        String(16), default="1.0", server_default=text("'1.0'")
    )
    status: Mapped[str] = mapped_column(
        String(16), default="regression", server_default=text("'regression'")
    )
    language: Mapped[str] = mapped_column(
        String(16), default="zh-CN", server_default=text("'zh-CN'")
    )
    license: Mapped[str] = mapped_column(
        String(64), default="internal-use", server_default=text("'internal-use'")
    )
    task: Mapped[str] = mapped_column(String(16), default="rag", server_default=text("'rag'"))
    corpus_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fixture: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AgentEvalCase(Base):
    """评测用例:问题/多轮历史/期望答案/规则 checks/检索关键词,可版本化重建。"""

    __tablename__ = "agent_eval_cases"
    __table_args__ = (
        UniqueConstraint("dataset_id", "case_key", name="uq_agent_eval_cases_key"),
        Index("ix_agent_eval_cases_dataset_order", "dataset_id", "order_index"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_eval_datasets.id", ondelete="CASCADE")
    )
    case_key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(32))
    difficulty: Mapped[str] = mapped_column(String(16), default="medium")
    question: Mapped[str] = mapped_column(Text)
    history: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    expected_answer: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    retrieval_keywords: Mapped[list[list[str]]] = mapped_column(JSONB, default=list)
    judge_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    weight: Mapped[float] = mapped_column(Float, default=1.0, server_default=text("1.0"))
    order_index: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    split: Mapped[str] = mapped_column(String(16), default="test", server_default=text("'test'"))
    accepted_answers: Mapped[list[str]] = mapped_column(JSONB, default=list)
    reference_contexts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    retrieved_contexts: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    relevant_doc_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    relevant_doc_scores: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AgentEvalCorpus(Base):
    """评测集独立语料(corpus.jsonl 快照); 稳定 doc_id 供检索指标/证据映射."""

    __tablename__ = "agent_eval_corpus"
    __table_args__ = (
        UniqueConstraint("dataset_id", "doc_id", name="uq_agent_eval_corpus_doc"),
        Index("ix_agent_eval_corpus_dataset", "dataset_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_eval_datasets.id", ondelete="CASCADE")
    )
    doc_id: Mapped[str] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(300), default="", server_default=text("''"))
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentEvalRun(Base):
    """一次评测实验(状态机 queued→running→completed/failed + 聚合指标)。"""

    __tablename__ = "agent_eval_runs"
    __table_args__ = (
        Index("ix_agent_eval_runs_dataset", "dataset_id"),
        Index("ix_agent_eval_runs_status", "status"),
        Index("ix_agent_eval_runs_created", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_eval_datasets.id", ondelete="SET NULL"), nullable=True
    )
    dataset_name: Mapped[str] = mapped_column(String(120))
    dataset_version: Mapped[str] = mapped_column(String(32), default="1.0")
    target_type: Mapped[str] = mapped_column(String(32), default="sandbox")
    target_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_agent_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default=text("'queued'"))
    trials: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    total_cases: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    completed_cases: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    eval_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error_msg: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AgentEvalResult(Base):
    """单条评测结果(trial):保留问题/回答/检索上下文/规则/裁判理由等完整证据。"""

    __tablename__ = "agent_eval_results"
    __table_args__ = (
        Index("ix_agent_eval_results_run", "run_id", "order_index"),
        Index("ix_agent_eval_results_case", "case_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_eval_runs.id", ondelete="CASCADE")
    )
    case_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_eval_cases.id", ondelete="SET NULL"), nullable=True
    )
    case_key: Mapped[str] = mapped_column(String(64))
    case_name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(32))
    order_index: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    question: Mapped[str] = mapped_column(Text)
    trial_index: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    passed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    score: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"))
    answer: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    retrieved_contexts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    deterministic_checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    judge_scores: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    trace: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    contexts_by_source: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    slices: Mapped[list[str]] = mapped_column(JSONB, default=list)
    case_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_msg: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ 会话滚动摘要 (L2) ============
class AgentConversationSummary(Base):
    """同一 (agent_id, conversation_id) 的滚动摘要与水位; 只覆盖最近原文尾窗之外的历史。"""

    __tablename__ = "agent_conversation_summaries"
    __table_args__ = (
        UniqueConstraint("agent_id", "conversation_id", name="uq_agent_conversation_summary"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE")
    )
    conversation_id: Mapped[str] = mapped_column(String(100))
    summary: Mapped[str] = mapped_column(Text)
    summarized_through_seq: Mapped[int] = mapped_column(BigInteger)
    summarized_from_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    message_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    prompt_version: Mapped[str] = mapped_column(
        String(16), default="v1", server_default=text("'v1'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 群级记忆 (L3) ============
class AgentMemory(Base):
    """按 (agent_id, group_id) 隔离的群级长期记忆; 变更只做软状态并保留历史与来源。"""

    __tablename__ = "agent_memories"
    __table_args__ = (
        Index("ix_agent_memories_scope", "agent_id", "group_id", "status", "updated_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE")
    )
    group_id: Mapped[int] = mapped_column(BigInteger)
    content: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default=text("'active'")
    )
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_kind: Mapped[str] = mapped_column(
        String(16), default="llm", server_default=text("'llm'")
    )
    source_server_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by_biz_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.agent_memories.id"), nullable=True
    )
    deactivated_by_biz_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ LLM 记忆整理水位 ============
class AgentMemoryWatermark(Base):
    """每个 (agent_id, group_id) 已交给 LLM 记忆整理处理的最大消息 seq。"""

    __tablename__ = "agent_memory_watermarks"
    __table_args__ = ({"schema": SCHEMA},)

    agent_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    processed_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 无限群消息全量覆盖流水线(L0事件/L1覆盖账本/L2/L3/L4/线程) ============
class MessageEvent(Base):
    """biz outbox 投递的全量群消息事件(created/updated/deleted),幂等按 event_id。"""

    __tablename__ = "message_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_message_events_event_id"),
        Index("ix_message_events_conversation_seq", "conversation_id", "seq"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(128))
    conversation_id: Mapped[str] = mapped_column(String(100))
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    server_msg_id: Mapped[int] = mapped_column(BigInteger)
    op: Mapped[str] = mapped_column(String(16), default="created")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentGroupScope(Base):
    """已发现的 (agent_id, group_id) 处理范围;供消息事件定位 scope 与对账补扫。"""

    __tablename__ = "agent_group_scopes"
    __table_args__ = (
        Index("ix_agent_group_scopes_conversation", "conversation_id"),
        {"schema": SCHEMA},
    )

    agent_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    bot_user_id: Mapped[int] = mapped_column(BigInteger)
    conversation_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProcessingWatermark(Base):
    """每个派生视图(scope + view)的连续处理水位 contiguous_seq。"""

    __tablename__ = "processing_watermarks"
    __table_args__ = ({"schema": SCHEMA},)

    scope_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    view: Mapped[str] = mapped_column(String(32), primary_key=True)
    contiguous_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), default="idle", server_default=text("'idle'"))
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CoverageInterval(Base):
    """区间任务/覆盖台账(支持并发/重试/审计/回填/重建)。"""

    __tablename__ = "coverage_intervals"
    __table_args__ = (
        UniqueConstraint(
            "scope_type", "scope_id", "view", "job_type", "seq_from", "seq_to", "version",
            name="uq_coverage_intervals_range",
        ),
        Index("ix_coverage_intervals_scope", "scope_type", "scope_id", "view", "state"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope_type: Mapped[str] = mapped_column(String(32))
    scope_id: Mapped[str] = mapped_column(String(160))
    view: Mapped[str] = mapped_column(String(32))
    job_type: Mapped[str] = mapped_column(String(32))
    seq_from: Mapped[int] = mapped_column(BigInteger)
    seq_to: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    state: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IngestDeadLetter(Base):
    """事件/任务失败死信(不丢错误,供对账与人工/自动修复)。"""

    __tablename__ = "ingest_dead_letters"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16))
    scope_type: Mapped[str] = mapped_column(String(32))
    scope_id: Mapped[str] = mapped_column(String(160))
    view: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seq_from: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seq_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MessageChunk(Base):
    """L2 原始消息分块文本+元数据(PG 权威;向量存 Milvus group_message_chunks)。"""

    __tablename__ = "message_chunks"
    __table_args__ = (
        UniqueConstraint("chunk_id", name="uq_message_chunks_chunk_id"),
        Index("ix_message_chunks_conv_seq", "conversation_id", "seq_from", "seq_to"),
        Index("ix_message_chunks_conv_thread", "conversation_id", "thread_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chunk_id: Mapped[str] = mapped_column(String(128))
    conversation_id: Mapped[str] = mapped_column(String(100))
    seq_from: Mapped[int] = mapped_column(BigInteger)
    seq_to: Mapped[int] = mapped_column(BigInteger)
    msg_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    part_index: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    parent_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    token_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    time_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    time_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sender_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    msg_types: Mapped[list[str]] = mapped_column(JSONB, default=list)
    thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    importance: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    chunker_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SummaryNode(Base):
    """L3 按 seq 区间对齐的分层摘要树节点(叶子→父级;版本化/可追溯)。"""

    __tablename__ = "summary_nodes"
    __table_args__ = (
        Index("ix_summary_nodes_scope", "scope_id", "level", "status", "seq_from", "seq_to"),
        Index("ix_summary_nodes_conv", "conversation_id", "status"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope_type: Mapped[str] = mapped_column(String(32), default="agent_group")
    scope_id: Mapped[str] = mapped_column(String(160))
    conversation_id: Mapped[str] = mapped_column(String(100))
    level: Mapped[int] = mapped_column(Integer, default=0)
    seq_from: Mapped[int] = mapped_column(BigInteger)
    seq_to: Mapped[int] = mapped_column(BigInteger)
    time_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    time_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="", server_default=text("''"))
    content: Mapped[str] = mapped_column(Text)
    structured: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    child_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    source_msg_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    prompt_version: Mapped[str] = mapped_column(String(32), default="v1")
    model: Mapped[str] = mapped_column(String(128), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    token_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))
    supersedes_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    embedding_status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ConversationThread(Base):
    """L3 叠加层:线程/话题摘要与未决问题(辅助检索,不参与 seq 覆盖证明)。"""

    __tablename__ = "conversation_threads"
    __table_args__ = (
        Index("ix_conversation_threads_scope", "scope_id", "status", "updated_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(100))
    scope_id: Mapped[str] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(200), default="", server_default=text("''"))
    topic_tags: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    participants: Mapped[list[int]] = mapped_column(JSONB, default=list)
    seq_from: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seq_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    time_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    time_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))
    summary: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    structured: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    embedding_status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ThreadMessage(Base):
    """线程成员归属(唯一约束(conversation_id,msg_id) 允许修正主归属)。"""

    __tablename__ = "thread_messages"
    __table_args__ = (
        UniqueConstraint("thread_id", "msg_id", name="uq_thread_messages_thread_msg"),
        UniqueConstraint("conversation_id", "msg_id", name="uq_thread_messages_conv_msg"),
        Index("ix_thread_messages_conv_seq", "conversation_id", "seq"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(128))
    conversation_id: Mapped[str] = mapped_column(String(100))
    msg_id: Mapped[int] = mapped_column(BigInteger)
    seq: Mapped[int] = mapped_column(BigInteger)
    weight: Mapped[float] = mapped_column(Float, default=1.0, server_default=text("1.0"))
    relation_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationFact(Base):
    """L4 时序结构化事实(valid_from/to、来源 seq、supersede 血缘)。"""

    __tablename__ = "conversation_facts"
    __table_args__ = (
        Index("ix_conversation_facts_scope", "conversation_id", "agent_id", "status"),
        Index("ix_conversation_facts_slot", "conversation_id", "subject", "predicate"),
        Index("ix_conversation_facts_hash", "conversation_id", "normalized_hash"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(100))
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fact_type: Mapped[str] = mapped_column(String(32), default="fact")
    canonical_text: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(String(200), nullable=True)
    predicate: Mapped[str | None] = mapped_column(String(120), nullable=True)
    object: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_hash: Mapped[str] = mapped_column(String(64), default="")
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source_seq_from: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_seq_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_msg_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, server_default=text("1.0"))
    status: Mapped[str] = mapped_column(String(20), default="active", server_default=text("'active'"))
    supersedes_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    owner_protected: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_by_kind: Mapped[str] = mapped_column(String(16), default="llm", server_default=text("'llm'"))
    created_by_biz_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
