"""unified chat routing: runs.conversation_id + route_decisions

Revision ID: a7d3f2c1e9b4
Revises: 8cd4f1eb3659
Create Date: 2026-11-27 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3f2c1e9b4"
down_revision: str | None = "8cd4f1eb3659"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ① runs.conversation_id:统一入口 agent path 归组(旧 /agent/tasks 走 task_session_id 不受影响)
    op.add_column("runs", sa.Column("conversation_id", sa.Integer(), nullable=True), schema="rag")
    op.create_foreign_key(
        "fk_runs_conversation",
        "runs",
        "conversations",
        ["conversation_id"],
        ["id"],
        source_schema="rag",
        referent_schema="rag",
        ondelete="CASCADE",
    )
    op.create_index("ix_runs_conversation", "runs", ["conversation_id"], unique=False, schema="rag")

    # ② route_decisions:统一入口路由决策(路由准确率评测留痕)
    op.create_table(
        "route_decisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("query", sa.String(length=512), nullable=False),
        sa.Column("intent", sa.String(length=32), nullable=False),
        sa.Column("path", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["session_id"], ["rag.conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["rag.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema="rag",
    )
    op.create_index(
        "ix_route_decisions_user_created",
        "route_decisions",
        ["user_id", "created_at"],
        unique=False,
        schema="rag",
    )


def downgrade() -> None:
    op.drop_index("ix_route_decisions_user_created", table_name="route_decisions", schema="rag")
    op.drop_table("route_decisions", schema="rag")
    op.drop_index("ix_runs_conversation", table_name="runs", schema="rag")
    op.drop_constraint("fk_runs_conversation", "runs", schema="rag", type_="foreignkey")
    op.drop_column("runs", "conversation_id", schema="rag")
