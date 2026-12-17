"""agent memory(S4 记忆体系):user_profiles(画像)+ memories(长期记忆)

Revision ID: e5f9a3c8d7e6
Revises: d4e8f2a7b6c9
Create Date: 2026-12-14 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5f9a3c8d7e6"
down_revision: str | None = "d4e8f2a7b6c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # user_profiles:结构化画像(稳定事实 + 偏好),面板可编辑;拼 system prompt 用。
    op.create_table(
        "user_profiles",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "facts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "preferences",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
        schema="rag",
    )

    # memories:长期记忆行(PG 权威);向量存 Milvus agent_memories 集合,行删除时软删向量。
    op.create_table(
        "memories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),  # facts / episodic / correction
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("0.5"), nullable=False),
        sa.Column(
            "source_ref",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
        "ix_memories_user_kind", "memories", ["user_id", "kind"], schema="rag"
    )


def downgrade() -> None:
    op.drop_index("ix_memories_user_kind", table_name="memories", schema="rag")
    op.drop_table("memories", schema="rag")
    op.drop_table("user_profiles", schema="rag")
