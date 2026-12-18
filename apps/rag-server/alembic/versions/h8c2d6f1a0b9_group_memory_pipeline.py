"""群聊全量覆盖流水线:L2 chunk / L3 摘要树 / 线程 / L4 事实 / 覆盖账本

Revision ID: h8c2d6f1a0b9
Revises: b1c2d3e4f5a6
Create Date: 2026-12-17 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "h8c2d6f1a0b9"
down_revision: str | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "rag"
JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "message_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=True),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("server_msg_id", sa.BigInteger(), nullable=False),
        sa.Column("op", sa.String(16), nullable=False, server_default="created"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("event_id", name="uq_message_events_event_id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_message_events_conversation_seq", "message_events",
        ["conversation_id", "seq"], schema=SCHEMA,
    )
    op.create_table(
        "agent_group_scopes",
        sa.Column("agent_id", sa.Integer(), primary_key=True),
        sa.Column("group_id", sa.BigInteger(), primary_key=True),
        sa.Column("bot_user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_agent_group_scopes_conversation", "agent_group_scopes", ["conversation_id"], schema=SCHEMA
    )
    op.create_table(
        "processing_watermarks",
        sa.Column("scope_type", sa.String(32), primary_key=True),
        sa.Column("scope_id", sa.String(160), primary_key=True),
        sa.Column("view", sa.String(32), primary_key=True),
        sa.Column("contiguous_seq", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="idle"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        schema=SCHEMA,
    )
    op.create_table(
        "coverage_intervals",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("scope_type", sa.String(32), nullable=False),
        sa.Column("scope_id", sa.String(160), nullable=False),
        sa.Column("view", sa.String(32), nullable=False),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("seq_from", sa.BigInteger(), nullable=False),
        sa.Column("seq_to", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint(
            "scope_type", "scope_id", "view", "job_type", "seq_from", "seq_to", "version",
            name="uq_coverage_intervals_range",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_coverage_intervals_scope", "coverage_intervals",
        ["scope_type", "scope_id", "view", "state"], schema=SCHEMA,
    )
    op.create_table(
        "ingest_dead_letters",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("scope_type", sa.String(32), nullable=False),
        sa.Column("scope_id", sa.String(160), nullable=False),
        sa.Column("view", sa.String(32), nullable=True),
        sa.Column("seq_from", sa.BigInteger(), nullable=True),
        sa.Column("seq_to", sa.BigInteger(), nullable=True),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )
    op.create_table(
        "message_chunks",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("chunk_id", sa.String(128), nullable=False),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("seq_from", sa.BigInteger(), nullable=False),
        sa.Column("seq_to", sa.BigInteger(), nullable=False),
        sa.Column("msg_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("part_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("parent_msg_id", sa.BigInteger(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("time_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sender_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("msg_types", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("thread_id", sa.String(128), nullable=True),
        sa.Column("importance", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunker_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("chunk_id", name="uq_message_chunks_chunk_id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_message_chunks_conv_seq", "message_chunks",
        ["conversation_id", "seq_from", "seq_to"], schema=SCHEMA,
    )
    op.create_index(
        "ix_message_chunks_conv_thread", "message_chunks",
        ["conversation_id", "thread_id"], schema=SCHEMA,
    )
    op.create_table(
        "summary_nodes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("scope_type", sa.String(32), nullable=False, server_default="agent_group"),
        sa.Column("scope_id", sa.String(160), nullable=False),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seq_from", sa.BigInteger(), nullable=False),
        sa.Column("seq_to", sa.BigInteger(), nullable=False),
        sa.Column("time_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("structured", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("child_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("source_msg_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("prompt_version", sa.String(32), nullable=False, server_default="v1"),
        sa.Column("model", sa.String(128), nullable=False, server_default=""),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("supersedes_id", sa.BigInteger(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("embedding_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_summary_nodes_scope", "summary_nodes",
        ["scope_id", "level", "status", "seq_from", "seq_to"], schema=SCHEMA,
    )
    op.create_index(
        "ix_summary_nodes_conv", "summary_nodes", ["conversation_id", "status"], schema=SCHEMA
    )
    op.create_table(
        "conversation_threads",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("scope_id", sa.String(160), nullable=False),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("topic_tags", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("participants", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("seq_from", sa.BigInteger(), nullable=True),
        sa.Column("seq_to", sa.BigInteger(), nullable=True),
        sa.Column("time_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("structured", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("embedding_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_threads_scope", "conversation_threads",
        ["scope_id", "status", "updated_at"], schema=SCHEMA,
    )
    op.create_table(
        "thread_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("thread_id", sa.String(128), nullable=False),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("msg_id", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("relation_reason", sa.String(32), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("thread_id", "msg_id", name="uq_thread_messages_thread_msg"),
        sa.UniqueConstraint("conversation_id", "msg_id", name="uq_thread_messages_conv_msg"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_thread_messages_conv_seq", "thread_messages", ["conversation_id", "seq"], schema=SCHEMA
    )
    op.create_table(
        "conversation_facts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("conversation_id", sa.String(100), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=True),
        sa.Column("fact_type", sa.String(32), nullable=False, server_default="fact"),
        sa.Column("canonical_text", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(200), nullable=True),
        sa.Column("predicate", sa.String(120), nullable=True),
        sa.Column("object", sa.Text(), nullable=True),
        sa.Column("normalized_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("source_seq_from", sa.BigInteger(), nullable=True),
        sa.Column("source_seq_to", sa.BigInteger(), nullable=True),
        sa.Column("source_msg_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("supersedes_id", sa.BigInteger(), nullable=True),
        sa.Column("superseded_by_id", sa.BigInteger(), nullable=True),
        sa.Column("owner_protected", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by_kind", sa.String(16), nullable=False, server_default="llm"),
        sa.Column("created_by_biz_user_id", sa.BigInteger(), nullable=True),
        sa.Column("prompt_version", sa.String(32), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_facts_scope", "conversation_facts",
        ["conversation_id", "agent_id", "status"], schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_facts_slot", "conversation_facts",
        ["conversation_id", "subject", "predicate"], schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_facts_hash", "conversation_facts",
        ["conversation_id", "normalized_hash"], schema=SCHEMA,
    )


def downgrade() -> None:
    for table in (
        "conversation_facts",
        "thread_messages",
        "conversation_threads",
        "summary_nodes",
        "message_chunks",
        "ingest_dead_letters",
        "coverage_intervals",
        "processing_watermarks",
        "agent_group_scopes",
        "message_events",
    ):
        op.drop_table(table, schema=SCHEMA)
