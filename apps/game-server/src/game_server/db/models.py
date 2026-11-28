"""game-server ORM 模型(PostgreSQL,schema=game)。

只保留服务所需的最小表集:users(联邦身份零接触建号)/ runs / run_events(事件溯源)。
与 rag-server 的表结构同源(agent-core 端口所需),不含文档/会话/向量等无关模型。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_core.db import Base
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = "game"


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


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        Index("ix_runs_user_created", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))  # game(首轮生成)/ game_edit(多轮修改)
    ref_id: Mapped[str | None] = mapped_column(String(64))  # 预留:关联外部资源
    # 多轮交互:每轮修改都是一次 run,归属同一个作品会话
    game_session_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.game_sessions.id", ondelete="SET NULL"), nullable=True
    )
    task: Mapped[str] = mapped_column(String(255))  # 该轮的用户输入(需求/修改指令)
    status: Mapped[str] = mapped_column(String(32))  # queued/running/completed/failed
    progress_msg: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GameSession(Base):
    """作品会话:一个可玩游戏 + 多轮修改的对话历史(规格即状态,latest_spec 是演化锚点)。"""

    __tablename__ = "game_sessions"
    __table_args__ = (
        Index("ix_game_sessions_user_updated", "user_id", "updated_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(255))
    # 当前规格(扁平 JSON:mechanism + 参数)——多轮修改的输入锚点,产物生成后的最终形态
    latest_spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # 最新一轮 run(其产物即当前可玩版本);修改轮失败时不动它 → 旧产物保留
    current_run_id: Mapped[str | None] = mapped_column(String(64))
    # 分享令牌:公开试玩链接的凭据(secrets.token_urlsafe(24),高熵);
    # None = 未开启分享。链接不带 access_token,匿名可玩,服务端按 IP 限流。
    share_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class GameMessage(Base):
    """作品会话的消息(多轮交互对话历史;assistant 消息关联触发它的 run)。"""

    __tablename__ = "game_messages"
    __table_args__ = (
        Index("ix_game_messages_session", "session_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA}.game_sessions.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16))  # user / assistant
    content: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(String(64))  # assistant 消息:该轮 run
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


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
