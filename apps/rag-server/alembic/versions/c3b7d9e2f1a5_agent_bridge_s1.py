"""agent bridge s1: agent_bots(群化身登记)+ inbound_events(事件幂等接收)

Revision ID: c3b7d9e2f1a5
Revises: a7d3f2c1e9b4
Create Date: 2026-12-14 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3b7d9e2f1a5"
down_revision: str | None = "a7d3f2c1e9b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ① agent_bots:群化身授权登记簿(biz 开启「智能助手」时按 bot_user_id upsert)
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
        schema="rag",
    )

    # ② inbound_events:biz 事件 webhook 的幂等接收表(唯一键 server_msg_id + event_type)
    op.create_table(
        "inbound_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("server_msg_id", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'received'"), nullable=False
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("server_msg_id", "event_type", name="uq_inbound_events_dedup"),
        schema="rag",
    )


def downgrade() -> None:
    op.drop_table("inbound_events", schema="rag")
    op.drop_table("agent_bots", schema="rag")
