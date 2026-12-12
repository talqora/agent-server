"""rag-server ORM 模型(PostgreSQL,schema=rag)。

与 Node 版 Prisma 表逐一对齐(apps/node-server/prisma/schema.prisma):
users / documents / document_chunks / conversations / messages / task_sessions / runs / run_events。

差异说明(全新库,不背历史):时间列统一用 timestamptz(Prisma 默认 timestamp(3) 无时区)。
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = "rag"


# ============ 用户 ============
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


# ============ 文档(用户上传的资料)============
class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_user_created", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    storage_path: Mapped[str] = mapped_column(String(512))
    # queued(已上传) → processing(摄取中) → ready | failed
    status: Mapped[str] = mapped_column(String(32))
    error_msg: Mapped[str | None] = mapped_column(Text)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ 文档分片(向量存 Milvus,这里存元数据)============
class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_chunk_document_index"),
        Index("ix_chunks_user", "user_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.documents.id", ondelete="CASCADE")
    )
    user_id: Mapped[int] = mapped_column(Integer)  # 冗余:便于按用户过滤
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    # 向量库主键(摄取生成的 UUID),Milvus 的 VarChar 主键与此一一对应
    vector_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ 会话与消息 ============
class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_user_created", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="Message.created_at",
    )
    # 统一入口 agent path 归组的 run(仅详情接口使用;旧 /agent/tasks 的 run 走 task_session)
    runs: Mapped[list[Run]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="Run.created_at",
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.conversations.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16))  # user / assistant / system
    content: Mapped[str] = mapped_column(Text)
    # [{ chunkId, documentId, score }] — 该回答引用了哪些 chunk
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


# ============ 任务会话(归组多次 agent 任务运行,对齐 Conversation)============
class TaskSession(Base):
    __tablename__ = "task_sessions"
    __table_args__ = (
        Index("ix_task_sessions_user_updated", "user_id", "updated_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    runs: Mapped[list[Run]] = relationship(
        back_populates="task_session",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="Run.created_at",
    )


# ============ 运行(泛化:摄取作业 + agent 任务共用)============
class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        Index("ix_runs_user_created", "user_id", "created_at"),
        Index("ix_runs_task_session", "task_session_id"),
        Index("ix_runs_conversation", "conversation_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))  # ingestion / agent_task
    ref_id: Mapped[str | None] = mapped_column(String(64))  # 关联 documentId 等
    task_session_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.task_sessions.id", ondelete="CASCADE")
    )
    # 统一入口(Phase 1)agent path 归组;旧 /agent/tasks 走 task_session_id 不受影响
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.conversations.id", ondelete="CASCADE")
    )
    task: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32))  # queued/running/completed/failed
    progress_msg: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    task_session: Mapped[TaskSession | None] = relationship(back_populates="runs")
    conversation: Mapped[Conversation | None] = relationship(back_populates="runs")
    events: Mapped[list[RunEvent]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="RunEvent.sequence_no",
    )


# ============ 运行事件(事件溯源)============
class RunEvent(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence_no", name="uq_run_events_sequence"),
        Index("ix_run_events_run", "run_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.runs.run_id", ondelete="CASCADE"))
    sequence_no: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    run: Mapped[Run] = relationship(back_populates="events")


# ============ 统一入口路由决策(路由准确率评测留痕)============
class RouteDecision(Base):
    __tablename__ = "route_decisions"
    __table_args__ = (
        Index("ix_route_decisions_user_created", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    session_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.conversations.id", ondelete="CASCADE")
    )
    query: Mapped[str] = mapped_column(String(512))
    intent: Mapped[str] = mapped_column(String(32))
    path: Mapped[str] = mapped_column(String(16))  # fast | agent
    confidence: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(255))
    layer: Mapped[str] = mapped_column(String(16))  # llm | llm_fallback
    latency_ms: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str | None] = mapped_column(String(64))  # agent path 关联 run
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ============ biz 桥接(S1 底座:群化身登记 + 事件幂等接收)============
class AgentBot(Base):
    """群化身授权登记簿:biz 开启「智能助手」时按 bot_user_id upsert。

    bot_user_id 是 biz 侧 bot 用户 id(每群一个专属化身);owner_user_id 是开启它的
    群主(biz 用户 id);enabled 取 biz 推送的最新值(停用 = enabled=false 的 upsert)。
    """

    __tablename__ = "agent_bots"
    __table_args__ = (
        UniqueConstraint("bot_user_id", name="uq_agent_bots_bot_user_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot_user_id: Mapped[int] = mapped_column(BigInteger)
    group_id: Mapped[int] = mapped_column(BigInteger)
    owner_user_id: Mapped[int] = mapped_column(BigInteger)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class InboundEvent(Base):
    """biz 事件 webhook 的幂等接收表。

    唯一键 (server_msg_id, event_type) 是幂等去重键(biz 至少一次投递);
    status: received(已接收)→ processed(worker 已处理,S2 接入 LLM 编排);
    payload 存 biz 原始线格式(camelCase),S2 消费者直接按 biz 消息形状解析。
    """

    __tablename__ = "inbound_events"
    __table_args__ = (
        UniqueConstraint("server_msg_id", "event_type", name="uq_inbound_events_dedup"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_msg_id: Mapped[int] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(
        String(32)
    )  # group_mention / user_mentioned / message_created
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'received'"))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserProfile(Base):
    """结构化画像(S4 记忆体系,方案 §4.4):稳定事实 + 偏好,JSON 数组便于面板编辑。

    facts/preferences 均为字符串数组(每条一个短句),拼 system prompt 时逐条注入;
    面板可查看/编辑,写入带来源(user 可见、可改)。
    """

    __tablename__ = "user_profiles"
    __table_args__ = ({"schema": SCHEMA},)

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facts: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    preferences: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Memory(Base):
    """长期记忆行(S4 记忆体系,PG 权威;向量存 Milvus agent_memories 集合)。

    kind: facts(事实)/ episodic(情景)/ correction(纠正案例);
    active=False 即软删(检索注入前过滤),向量侧由 clear/delete 同步清理;
    source_ref 记录来源(会话/消息 seq),用户能知道「agent 为什么知道这件事」。
    """

    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_user_kind", "user_id", "kind"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # facts / episodic / correction
    content: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.5, server_default=text("0.5"))
    source_ref: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProactiveDecision(Base):
    """主动感知决策留痕(S6,方案 §5.2):每个事件一次决策,审计与日限额依据。

    event_id 唯一:事件重放(worker 幂等闸之外的双保险)不会重复决策;
    action_result 记录行动细节(如提醒的 clientMsgId、草稿 id)。
    """

    __tablename__ = "proactive_decisions"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_proactive_decisions_event"),
        Index("ix_proactive_decisions_user_created", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer)
    decision: Mapped[str] = mapped_column(String(16))  # ignore/record/remind/draft/auto_reply
    action_result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DraftedReply(Base):
    """起草回复(S6,D4 三级授权):草稿由用户点击才发送,绝不由 agent 直发。"""

    __tablename__ = "drafted_replies"
    __table_args__ = (
        Index("ix_drafted_replies_user_status", "user_id", "status"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer)
    conversation_id: Mapped[str] = mapped_column(String(100))
    context_msg_id: Mapped[int | None] = mapped_column(Integer)  # 触发感知的 biz 消息 id
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default=text("'draft'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserAgentSettings(Base):
    """三个化身的开关中枢(方案 §5.2)。

    S3 只用 chat_index_enabled(面板「参考我的聊天记录」);
    proactive_enabled / auto_reply_groups / daily_remind_limit 预留给 S6 主动引擎。
    与 biz 侧 user_agent_switches 薄表的关系:biz 表是事件派发的过滤条件
    (由本服务经内部端点同步),本表是用户侧设置的权威(面板读写)。
    """

    __tablename__ = "user_agent_settings"
    __table_args__ = ({"schema": SCHEMA},)

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_index_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    proactive_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    auto_reply_groups: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    daily_remind_limit: Mapped[int] = mapped_column(Integer, server_default=text("10"))
    # 批量索引增量游标:{conversation_id: last_seq}。重开开关只索引游标之后的消息,
    # 避免全量重拉重复 embed;关闭开关清空索引时同步清零(否则重开会跳过已清空部分)。
    chat_index_cursor: Mapped[dict[str, int]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
