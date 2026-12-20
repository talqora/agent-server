"""知识库分片结构/检索文本元数据列（261219 优化方向 04/10）

Revision ID: j1e4f8a2b3c5
Revises: i9d3e7f1a2c4
Create Date: 2026-12-19 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "j1e4f8a2b3c5"
down_revision: str | None = "i9d3e7f1a2c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"
_COLUMNS: list[tuple[str, sa.types.TypeEngine[object]]] = [
    ("search_text", sa.Text()),
    ("title", sa.String(length=255)),
    ("section_path", sa.String(length=512)),
    ("chunk_type", sa.String(length=32)),
    ("parent_chunk_id", sa.Integer()),
    ("page_start", sa.Integer()),
    ("page_end", sa.Integer()),
    ("content_hash", sa.String(length=64)),
    ("parser_version", sa.String(length=32)),
    ("chunker_version", sa.String(length=32)),
]


def upgrade() -> None:
    for name, column_type in _COLUMNS:
        op.add_column(
            "knowledge_base_chunks",
            sa.Column(name, column_type, nullable=True),
            schema=_S,
        )


def downgrade() -> None:
    for name, _column_type in reversed(_COLUMNS):
        op.drop_column("knowledge_base_chunks", name, schema=_S)
