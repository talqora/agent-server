"""eval platform v2: 独立 corpus、per-case 证据/上下文、任务与元数据字段

- agent_eval_datasets: schema_version/status/language/license/task/corpus_hash
- agent_eval_cases: split/accepted_answers/reference_contexts/retrieved_contexts/
  relevant_doc_ids/relevant_doc_scores/meta
- agent_eval_corpus: 评测集 corpus.jsonl 快照(稳定 doc_id)
- agent_eval_results: case_snapshot

Revision ID: a9b8c7d6e5f4
Revises: f1a2b3c4d5e6
Create Date: 2026-12-16 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9b8c7d6e5f4"
down_revision: str | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    op.add_column(
        "agent_eval_datasets",
        sa.Column("schema_version", sa.String(length=16), nullable=False, server_default=sa.text("'1.0'")),
        schema=_S,
    )
    op.add_column(
        "agent_eval_datasets",
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'regression'")),
        schema=_S,
    )
    op.add_column(
        "agent_eval_datasets",
        sa.Column("language", sa.String(length=16), nullable=False, server_default=sa.text("'zh-CN'")),
        schema=_S,
    )
    op.add_column(
        "agent_eval_datasets",
        sa.Column("license", sa.String(length=64), nullable=False, server_default=sa.text("'internal-use'")),
        schema=_S,
    )
    op.add_column(
        "agent_eval_datasets",
        sa.Column("task", sa.String(length=16), nullable=False, server_default=sa.text("'rag'")),
        schema=_S,
    )
    op.add_column(
        "agent_eval_datasets",
        sa.Column("corpus_hash", sa.String(length=64), nullable=True),
        schema=_S,
    )

    op.add_column(
        "agent_eval_cases",
        sa.Column("split", sa.String(length=16), nullable=False, server_default=sa.text("'test'")),
        schema=_S,
    )
    for col, server_default in (
        ("accepted_answers", "'[]'::jsonb"),
        ("reference_contexts", "'[]'::jsonb"),
        ("relevant_doc_ids", "'[]'::jsonb"),
        ("relevant_doc_scores", "'{}'::jsonb"),
        ("meta", "'{}'::jsonb"),
    ):
        op.add_column(
            "agent_eval_cases",
            sa.Column(
                col,
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text(server_default),
            ),
            schema=_S,
        )
    op.add_column(
        "agent_eval_cases",
        sa.Column("retrieved_contexts", postgresql.JSONB(), nullable=True),
        schema=_S,
    )

    op.create_table(
        "agent_eval_corpus",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agent_eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("doc_id", sa.String(length=160), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False, server_default=sa.text("''")),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "meta",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("dataset_id", "doc_id", name="uq_agent_eval_corpus_doc"),
        schema=_S,
    )
    op.create_index(
        "ix_agent_eval_corpus_dataset", "agent_eval_corpus", ["dataset_id"], schema=_S
    )

    op.add_column(
        "agent_eval_results",
        sa.Column("case_snapshot", postgresql.JSONB(), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("agent_eval_results", "case_snapshot", schema=_S)

    op.drop_index("ix_agent_eval_corpus_dataset", table_name="agent_eval_corpus", schema=_S)
    op.drop_table("agent_eval_corpus", schema=_S)

    op.drop_column("agent_eval_cases", "retrieved_contexts", schema=_S)
    for col in ("meta", "relevant_doc_scores", "relevant_doc_ids", "reference_contexts", "accepted_answers"):
        op.drop_column("agent_eval_cases", col, schema=_S)
    op.drop_column("agent_eval_cases", "split", schema=_S)

    for col in ("corpus_hash", "task", "license", "language", "status", "schema_version"):
        op.drop_column("agent_eval_datasets", col, schema=_S)
