"""评测 v3 目标架构：eval_spec / trace / contexts_by_source / slices / chunk doc_id

Revision ID: i9d3e7f1a2c4
Revises: h8c2d6f1a0b9
Create Date: 2026-12-19 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "i9d3e7f1a2c4"
down_revision: str | None = "h8c2d6f1a0b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    op.add_column(
        "knowledge_base_chunks",
        sa.Column("doc_id", sa.String(length=160), nullable=True),
        schema=_S,
    )
    op.add_column(
        "agent_eval_runs",
        sa.Column(
            "eval_spec",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        schema=_S,
    )
    op.alter_column(
        "agent_eval_runs",
        "target_type",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        schema=_S,
    )
    for col, default in (
        ("trace", "'{}'::jsonb"),
        ("contexts_by_source", "'{}'::jsonb"),
        ("slices", "'[]'::jsonb"),
    ):
        op.add_column(
            "agent_eval_results",
            sa.Column(col, postgresql.JSONB(), nullable=False, server_default=sa.text(default)),
            schema=_S,
        )


def downgrade() -> None:
    for col in ("slices", "contexts_by_source", "trace"):
        op.drop_column("agent_eval_results", col, schema=_S)
    op.drop_column("agent_eval_runs", "eval_spec", schema=_S)
    op.drop_column("knowledge_base_chunks", "doc_id", schema=_S)
