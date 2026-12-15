"""agents.cleaned_at: 删除补偿可追踪

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-15 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    # 删除 Agent 后补齐 cleaned_at(revoke + 知识/向量清理成功);NULL 表示仍待对账清理
    op.add_column(
        "agents",
        sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("agents", "cleaned_at", schema=_S)
