"""game share token: game_sessions.share_token

Revision ID: e3d4f5a6b003
Revises: a1b2c3d4e002
Create Date: 2026-11-28 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e3d4f5a6b003"
down_revision: str | None = "a1b2c3d4e002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 公开试玩分享链接的凭据(高熵随机令牌;None = 未开启分享)
    op.add_column(
        "game_sessions",
        sa.Column("share_token", sa.String(length=64), nullable=True),
        schema="game",
    )
    op.create_unique_constraint(
        "uq_game_sessions_share_token", "game_sessions", ["share_token"], schema="game"
    )


def downgrade() -> None:
    op.drop_constraint("uq_game_sessions_share_token", "game_sessions", schema="game")
    op.drop_column("game_sessions", "share_token", schema="game")
