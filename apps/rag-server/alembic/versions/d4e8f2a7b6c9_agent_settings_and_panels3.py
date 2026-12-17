"""agent settings(S3 面板聊天参考):user_agent_settings 开关中枢

Revision ID: d4e8f2a7b6c9
Revises: c3b7d9e2f1a5
Create Date: 2026-12-14 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4e8f2a7b6c9"
down_revision: str | None = "c3b7d9e2f1a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # user_agent_settings:三个化身的开关中枢(方案 §5.2)。
    # S3 只用 chat_index_enabled;proactive/auto_reply/daily_remind_limit 预留给 S6。
    op.create_table(
        "user_agent_settings",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("chat_index_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("proactive_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "auto_reply_groups",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("daily_remind_limit", sa.Integer(), server_default=sa.text("10"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
        schema="rag",
    )


def downgrade() -> None:
    op.drop_table("user_agent_settings", schema="rag")
