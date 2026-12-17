"""agent memory management: summaries, group memories, memory watermarks

Revision ID: b1c2d3e4f5a6
Revises: a9b8c7d6e5f4
Create Date: 2026-12-17 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: str | None = "a9b8c7d6e5f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    op.create_table(
        "agent_conversation_summaries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("conversation_id", sa.String(length=100), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("summarized_through_seq", sa.BigInteger(), nullable=False),
        sa.Column("summarized_from_seq", sa.BigInteger(), nullable=True),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "prompt_version", sa.String(length=16), nullable=False, server_default=sa.text("'v1'")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("agent_id", "conversation_id", name="uq_agent_conversation_summary"),
        schema=_S,
    )

    op.create_table(
        "agent_memories",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("content", sa.String(length=300), nullable=False),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
        ),
        sa.Column("status_reason", sa.String(length=32), nullable=True),
        sa.Column(
            "source_kind", sa.String(length=16), nullable=False, server_default=sa.text("'llm'")
        ),
        sa.Column("source_server_msg_id", sa.BigInteger(), nullable=True),
        sa.Column("source_seq", sa.BigInteger(), nullable=True),
        sa.Column("created_by_biz_user_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "superseded_by_id",
            sa.BigInteger(),
            sa.ForeignKey(f"{_S}.agent_memories.id"),
            nullable=True,
        ),
        sa.Column("deactivated_by_biz_user_id", sa.BigInteger(), nullable=True),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('active','superseded','forgotten')", name="ck_agent_memories_status"),
        sa.CheckConstraint("source_kind IN ('llm','owner')", name="ck_agent_memories_source_kind"),
        schema=_S,
    )
    op.create_index(
        "ix_agent_memories_scope",
        "agent_memories",
        ["agent_id", "group_id", "status", "updated_at"],
        schema=_S,
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_agent_memories_active_content "
        f"ON {_S}.agent_memories (agent_id, group_id, md5(content)) "
        "WHERE status = 'active'"
    )

    op.create_table(
        "agent_memory_watermarks",
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("group_id", sa.BigInteger(), primary_key=True),
        sa.Column("processed_seq", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_table("agent_memory_watermarks", schema=_S)
    op.execute(f"DROP INDEX IF EXISTS {_S}.uq_agent_memories_active_content")
    op.drop_index("ix_agent_memories_scope", table_name="agent_memories", schema=_S)
    op.drop_table("agent_memories", schema=_S)
    op.drop_table("agent_conversation_summaries", schema=_S)
