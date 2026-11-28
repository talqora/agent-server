"""game sessions and messages (multi-turn editing)

Revision ID: a1b2c3d4e002
Revises: c5f1a2b3e001
Create Date: 2026-11-26 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e002"
down_revision: str | None = "c5f1a2b3e001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "game_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("latest_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("current_run_id", sa.String(length=64), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["game.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema="game",
    )
    op.create_index(
        "ix_game_sessions_user_updated",
        "game_sessions",
        ["user_id", "updated_at"],
        unique=False,
        schema="game",
    )
    op.create_table(
        "game_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["session_id"], ["game.game_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema="game",
    )
    op.create_index(
        "ix_game_messages_session", "game_messages", ["session_id"], unique=False, schema="game"
    )
    op.add_column("runs", sa.Column("game_session_id", sa.Integer(), nullable=True), schema="game")
    op.create_foreign_key(
        "fk_runs_game_session",
        "runs",
        "game_sessions",
        ["game_session_id"],
        ["id"],
        source_schema="game",
        referent_schema="game",
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_runs_game_session", "runs", schema="game")
    op.drop_column("runs", "game_session_id", schema="game")
    op.drop_index("ix_game_messages_session", table_name="game_messages", schema="game")
    op.drop_table("game_messages", schema="game")
    op.drop_index("ix_game_sessions_user_updated", table_name="game_sessions", schema="game")
    op.drop_table("game_sessions", schema="game")
