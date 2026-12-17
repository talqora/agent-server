"""agent knowledge history:知识库变更历史表(append-only)

记录文本知识条目/知识文档的创建,更新,重试,删除与文档摄取结果快照,
供 Agent 面板知识管理子页面展示历史数据.

Revision ID: e6a7c8d9f0b1
Revises: d4e5f6a7b8c9
Create Date: 2026-12-15 17:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6a7c8d9f0b1"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    op.create_table(
        "agent_knowledge_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False, server_default=sa.text("''")),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "data",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_agent_knowledge_events_agent_id_id",
        "agent_knowledge_events",
        ["agent_id", "id"],
        unique=False,
        schema=_S,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_agent_knowledge_events_agent_id_id",
        table_name="agent_knowledge_events",
        schema=_S,
    )
    op.drop_table("agent_knowledge_events", schema=_S)
