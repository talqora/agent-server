"""document cos object key: 原始文档改存 COS,清空旧文档数据并把 storage_path 改名为 object_key

不兼容旧本地文件:删除文档元数据、文档分片与文档历史快照,之后列重命名为 object_key.
文本知识条目与文本分片保持不变.

Revision ID: c8d4e5f6a7b8
Revises: e6a7c8d9f0b1
Create Date: 2026-12-15 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8d4e5f6a7b8"
down_revision: str | None = "e6a7c8d9f0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    # 旧文档原文在本地卷,不迁移到 COS:直接清空文档相关记录与历史
    op.execute(f"DELETE FROM {_S}.agent_knowledge_chunks WHERE source_type = 'doc'")
    op.execute(f"DELETE FROM {_S}.agent_documents")
    op.execute(f"DELETE FROM {_S}.agent_knowledge_events WHERE target_type = 'document'")
    op.alter_column(
        "agent_documents",
        "storage_path",
        new_column_name="object_key",
        schema=_S,
        existing_type=sa.String(length=512),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "agent_documents",
        "object_key",
        new_column_name="storage_path",
        schema=_S,
        existing_type=sa.String(length=512),
        existing_nullable=False,
    )
