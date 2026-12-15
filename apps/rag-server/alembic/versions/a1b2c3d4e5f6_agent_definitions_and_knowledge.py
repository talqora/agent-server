"""agent definitions and knowledge: 删除旧单助手/群助手/主动引擎表,新建 Agent 域表

升级内容:先 DROP 旧表(runs/run_events/messages/documents/document_chunks/
task_sessions/conversations/memories/proactive_decisions/drafted_replies/
user_agent_settings/user_profiles/agent_bots,保留 users 与 inbound_events),
再在 rag schema 下新建四张 Agent 域表:
- agents:Agent 定义权威表,biz_bot_user_id 唯一(一个 biz bot 只绑一个 Agent);
- agent_knowledge_items:文本知识条目(pending/ready/failed);
- agent_documents:文档元数据与异步摄取状态(queued/processing/ready/failed/chunk_count);
- agent_knowledge_chunks:分片正文与 vector_id(向量正文存 Milvus agent_knowledge_chunks)。
downgrade 删除新表并简化重建旧表,保持迁移链可逆。

Revision ID: a1b2c3d4e5f6
Revises: g7b1c5e0f9a8
Create Date: 2026-12-15 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "g7b1c5e0f9a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def _drop_legacy_tables() -> None:
    # 旧单助手/群助手/主动引擎表整体删除(inbound_events / users 保留)
    for table in (
        "run_events",
        "runs",
        "messages",
        "document_chunks",
        "documents",
        "route_decisions",
        "task_sessions",
        "conversations",
        "memories",
        "proactive_decisions",
        "drafted_replies",
        "user_agent_settings",
        "user_profiles",
        "agent_bots",
    ):
        op.execute(f'DROP TABLE IF EXISTS "{_S}"."{table}" CASCADE')


def upgrade() -> None:
    _drop_legacy_tables()

    # ① agents:Agent 定义权威表
    op.create_table(
        "agents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), nullable=False),
        sa.Column("biz_bot_user_id", sa.BigInteger(), nullable=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("avatar", sa.String(length=255), nullable=True),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("instructions", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'active'"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("biz_bot_user_id", name="uq_agents_biz_bot_user_id"),
        schema=_S,
    )
    op.create_index("ix_agents_owner_status", "agents", ["owner_user_id", "status"], schema=_S)

    # ② agent_knowledge_items:文本知识条目
    op.create_table(
        "agent_knowledge_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=120), server_default=sa.text("''"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["rag.agents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_agent_knowledge_items_agent",
        "agent_knowledge_items",
        ["agent_id"],
        schema=_S,
    )

    # ③ agent_documents:知识文档元数据
    op.create_table(
        "agent_documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["rag.agents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index("ix_agent_documents_agent", "agent_documents", ["agent_id"], schema=_S)

    # ④ agent_knowledge_chunks:知识分片正文(PG 权威)
    op.create_table(
        "agent_knowledge_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=8), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("vector_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["rag.agents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_agent_knowledge_chunks_source",
        "agent_knowledge_chunks",
        ["agent_id", "source_type", "source_id"],
        schema=_S,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_agent_knowledge_chunks_source", table_name="agent_knowledge_chunks", schema=_S
    )
    op.drop_table("agent_knowledge_chunks", schema=_S)
    op.drop_index("ix_agent_documents_agent", table_name="agent_documents", schema=_S)
    op.drop_table("agent_documents", schema=_S)
    op.drop_index("ix_agent_knowledge_items_agent", table_name="agent_knowledge_items", schema=_S)
    op.drop_table("agent_knowledge_items", schema=_S)
    op.drop_index("ix_agents_owner_status", table_name="agents", schema=_S)
    op.drop_table("agents", schema=_S)

    # ── 重建旧表(简化逆操作,保持迁移链可逆) ──
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_conversations_user_created", "conversations", ["user_id", "created_at"], schema=_S
    )

    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index("ix_documents_user_created", "documents", ["user_id", "created_at"], schema=_S)

    op.create_table(
        "task_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_task_sessions_user_updated", "task_sessions", ["user_id", "updated_at"], schema=_S
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("citations", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["rag.conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_messages_conversation_created", "messages", ["conversation_id", "created_at"], schema=_S
    )

    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("vector_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["document_id"], ["rag.documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_chunk_document_index"),
        schema=_S,
    )
    op.create_index("ix_chunks_user", "document_chunks", ["user_id"], schema=_S)

    op.create_table(
        "runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("ref_id", sa.String(length=64), nullable=True),
        sa.Column("task_session_id", sa.Integer(), nullable=True),
        sa.Column("conversation_id", sa.Integer(), nullable=True),
        sa.Column("task", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("progress_msg", sa.String(length=255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["task_session_id"], ["rag.task_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["rag.conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id"),
        schema=_S,
    )
    op.create_index("ix_runs_user_created", "runs", ["user_id", "created_at"], schema=_S)
    op.create_index("ix_runs_task_session", "runs", ["task_session_id"], schema=_S)
    op.create_index("ix_runs_conversation", "runs", ["conversation_id"], schema=_S)

    op.create_table(
        "run_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["run_id"], ["rag.runs.run_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "sequence_no", name="uq_run_events_sequence"),
        schema=_S,
    )
    op.create_index("ix_run_events_run", "run_events", ["run_id"], schema=_S)

    op.create_table(
        "route_decisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("query", sa.String(length=512), nullable=False),
        sa.Column("intent", sa.String(length=32), nullable=False),
        sa.Column("path", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["session_id"], ["rag.conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_route_decisions_user_created", "route_decisions", ["user_id", "created_at"], schema=_S
    )

    op.create_table(
        "agent_bots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("bot_user_id", sa.BigInteger(), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("owner_user_id", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("bot_user_id", name="uq_agent_bots_bot_user_id"),
        schema=_S,
    )

    op.create_table(
        "user_profiles",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "facts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "preferences",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
        schema=_S,
    )

    op.create_table(
        "memories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("0.5"), nullable=False),
        sa.Column(
            "source_ref",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index("ix_memories_user_kind", "memories", ["user_id", "kind"], schema=_S)

    op.create_table(
        "proactive_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column(
            "action_result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", name="uq_proactive_decisions_event"),
        schema=_S,
    )
    op.create_index(
        "ix_proactive_decisions_user_created",
        "proactive_decisions",
        ["user_id", "created_at"],
        schema=_S,
    )

    op.create_table(
        "drafted_replies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.String(length=100), nullable=False),
        sa.Column("context_msg_id", sa.Integer(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    op.create_index(
        "ix_drafted_replies_user_status", "drafted_replies", ["user_id", "status"], schema=_S
    )

    op.create_table(
        "user_agent_settings",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "chat_index_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "proactive_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "auto_reply_groups",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("daily_remind_limit", sa.Integer(), server_default=sa.text("10"), nullable=False),
        sa.Column(
            "chat_index_cursor",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
        schema=_S,
    )
