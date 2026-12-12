"""proactive engine(S6 主动引擎):proactive_decisions(决策留痕)+ drafted_replies(草稿)

Revision ID: f6a0b4d9e8f7
Revises: e5f9a3c8d7e6
Create Date: 2026-12-14 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f6a0b4d9e8f7"
down_revision: str | None = "e5f9a3c8d7e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # proactive_decisions:每次感知事件的处理留痕与审计(方案 §5.2/§6 护栏)。
    op.create_table(
        "proactive_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),  # ignore/record/remind/draft/auto_reply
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
        schema="rag",
    )
    op.create_index(
        "ix_proactive_decisions_user_created",
        "proactive_decisions",
        ["user_id", "created_at"],
        schema="rag",
    )

    # drafted_replies:起草回复的草稿(用户点击才发,方案 D4 三级授权)。
    op.create_table(
        "drafted_replies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.String(length=100), nullable=False),
        sa.Column("context_msg_id", sa.Integer(), nullable=True),  # 触发感知的 biz 消息 id
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),  # draft / sent / discarded
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        schema="rag",
    )
    op.create_index(
        "ix_drafted_replies_user_status",
        "drafted_replies",
        ["user_id", "status"],
        schema="rag",
    )


def downgrade() -> None:
    op.drop_index("ix_drafted_replies_user_status", table_name="drafted_replies", schema="rag")
    op.drop_table("drafted_replies", schema="rag")
    op.drop_index(
        "ix_proactive_decisions_user_created", table_name="proactive_decisions", schema="rag"
    )
    op.drop_table("proactive_decisions", schema="rag")
