"""rag-server ORM 模型(PostgreSQL,schema=rag)。

保留:
- users:本地/联合身份映射;
- inbound_events:biz 事件 webhook 幂等接收表。

新增(用户自建 Agent 与群聊 @ 交互):
- agents:Agent 定义权威表;
- agent_knowledge_items:文本知识条目;
- agent_documents:知识文档元数据(异步摄取状态);
- agent_knowledge_chunks:知识分片正文(PG 权威,向量存 Milvus agent_knowledge_chunks)。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_core.db import Base
from sqlalchemy import (
    BigInteger,
    DateTime,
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


# ============ Agent 文本知识条目 ============
class AgentKnowledgeItem(Base):
    __tablename__ = "agent_knowledge_items"
    __table_args__ = (Index("ix_agent_knowledge_items_agent", "agent_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE"))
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


# ============ Agent 知识文档元数据 ============
class AgentDocument(Base):
    __tablename__ = "agent_documents"
    __table_args__ = (Index("ix_agent_documents_agent", "agent_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    storage_path: Mapped[str] = mapped_column(String(512))
    # queued / processing / ready / failed
    status: Mapped[str] = mapped_column(String(32))
    error_msg: Mapped[str | None] = mapped_column(Text)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ============ Agent 知识分片(PG 权威) ============
class AgentKnowledgeChunk(Base):
    __tablename__ = "agent_knowledge_chunks"
    __table_args__ = (
        Index(
            "ix_agent_knowledge_chunks_source",
            "agent_id",
            "source_type",
            "source_id",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.agents.id", ondelete="CASCADE"))
    source_type: Mapped[str] = mapped_column(String(8))  # text / doc
    source_id: Mapped[int] = mapped_column(BigInteger)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    vector_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
