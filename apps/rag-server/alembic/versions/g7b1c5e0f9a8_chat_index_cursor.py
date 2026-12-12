"""批量索引增量游标:user_agent_settings.chat_index_cursor

Revision ID: g7b1c5e0f9a8
Revises: f6a0b4d9e8f7
Create Date: 2026-12-12 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "g7b1c5e0f9a8"
down_revision: str | None = "f6a0b4d9e8f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # {conversation_id: last_seq}:重开开关只索引游标之后的消息(避免全量重拉重复 embed)
    op.add_column(
        "user_agent_settings",
        sa.Column(
            "chat_index_cursor",
            sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), "postgresql"),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        schema="rag",
    )


def downgrade() -> None:
    op.drop_column("user_agent_settings", "chat_index_cursor", schema="rag")
