"""knowledge base redesign: 用户级知识库 + Agent 授权模型(无兼容清空旧 Agent 知识表)

- DROP 旧 Agent 私有知识表(不迁移数据);
- CREATE knowledge_bases / knowledge_base_items / knowledge_base_documents /
  knowledge_base_chunks / knowledge_base_events / agent_knowledge_grants;
- agents 表保留(cleaned_at 仅用于 biz revoke 对账).

Revision ID: f1a2b3c4d5e6
Revises: c8d4e5f6a7b8
Create Date: 2026-12-15 22:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f1a2b3c4d5e6"
down_revision: str | None = "c8d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    # 1) 清空旧 Agent 私有知识模型(无兼容迁移)
    for old in (
        "agent_knowledge_events",
        "agent_knowledge_chunks",
        "agent_documents",
        "agent_knowledge_items",
    ):
        op.execute(f"DROP TABLE IF EXISTS {_S}.{old} CASCADE")

    # 2) 用户级知识库
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "owner_user_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column(
            "description",
            sa.String(length=500),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_knowledge_bases_owner_id",
        "knowledge_bases",
        ["owner_user_id", "id"],
        unique=False,
        schema=_S,
    )

    # 3) 文本条目
    op.create_table(
        "knowledge_base_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "kb_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=120), nullable=False, server_default=sa.text("''")),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_knowledge_base_items_kb",
        "knowledge_base_items",
        ["kb_id"],
        unique=False,
        schema=_S,
    )

    # 4) 文档元数据
    op.create_table(
        "knowledge_base_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "kb_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_knowledge_base_documents_kb",
        "knowledge_base_documents",
        ["kb_id"],
        unique=False,
        schema=_S,
    )

    # 5) 分片正文
    op.create_table(
        "knowledge_base_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "kb_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_type", sa.String(length=8), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("vector_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_knowledge_base_chunks_source",
        "knowledge_base_chunks",
        ["kb_id", "source_type", "source_id"],
        unique=False,
        schema=_S,
    )

    # 6) 变更历史(append-only)
    op.create_table(
        "knowledge_base_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "kb_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.knowledge_bases.id", ondelete="CASCADE"),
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
        "ix_knowledge_base_events_kb_id_id",
        "knowledge_base_events",
        ["kb_id", "id"],
        unique=False,
        schema=_S,
    )

    # 7) Agent ↔ 知识库授权
    op.create_table(
        "agent_knowledge_grants",
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "kb_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.knowledge_bases.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "permission",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'query'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_S,
    )
    op.create_index(
        "ix_agent_knowledge_grants_kb",
        "agent_knowledge_grants",
        ["kb_id"],
        unique=False,
        schema=_S,
    )


def downgrade() -> None:
    # 破坏性迁移:仅回退新 schema(旧 Agent 私有知识数据不回填)
    for table in (
        "agent_knowledge_grants",
        "knowledge_base_events",
        "knowledge_base_chunks",
        "knowledge_base_documents",
        "knowledge_base_items",
        "knowledge_bases",
    ):
        op.drop_table(table, schema=_S)
