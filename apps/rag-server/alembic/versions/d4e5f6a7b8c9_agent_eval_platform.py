"""agent eval platform:评测集/用例/运行/逐题结果四张表

给管理员页面的 Agent 效果评测平台提供持久化:
- agent_eval_datasets / agent_eval_cases:版本化评测集与内置基准沙盒 fixture;
- agent_eval_runs:一次评测实验(状态、进度、配置、聚合指标);
- agent_eval_results:逐题证据(回答、检索分片、规则检查、裁判四维度与理由)。

Revision ID: d4e5f6a7b8c9
Revises: b2c3d4e5f6a7
Create Date: 2026-12-15 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_S = "rag"


def upgrade() -> None:
    op.create_table(
        "agent_eval_datasets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("version", sa.String(length=32), nullable=False, server_default=sa.text("'1.0'")),
        sa.Column(
            "fixture",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("slug", name="uq_agent_eval_datasets_slug"),
        schema=_S,
    )
    op.create_table(
        "agent_eval_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agent_eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("difficulty", sa.String(length=16), nullable=False, server_default=sa.text("'medium'")),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column(
            "history",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("expected_answer", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "checks",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "retrieval_keywords",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("judge_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("weight", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column("order_index", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("dataset_id", "case_key", name="uq_agent_eval_cases_key"),
        schema=_S,
    )
    op.create_index(
        "ix_agent_eval_cases_dataset_order",
        "agent_eval_cases",
        ["dataset_id", "order_index"],
        schema=_S,
    )
    op.create_table(
        "agent_eval_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agent_eval_datasets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("dataset_name", sa.String(length=120), nullable=False),
        sa.Column("dataset_version", sa.String(length=32), nullable=False, server_default=sa.text("'1.0'")),
        sa.Column("target_type", sa.String(length=16), nullable=False, server_default=sa.text("'sandbox'")),
        sa.Column("target_agent_id", sa.Integer(), nullable=True),
        sa.Column("target_agent_name", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("trials", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("total_cases", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("completed_cases", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "config",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "metrics",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        schema=_S,
    )
    op.create_index("ix_agent_eval_runs_dataset", "agent_eval_runs", ["dataset_id"], schema=_S)
    op.create_index("ix_agent_eval_runs_status", "agent_eval_runs", ["status"], schema=_S)
    op.create_index("ix_agent_eval_runs_created", "agent_eval_runs", ["created_at"], schema=_S)
    op.create_table(
        "agent_eval_results",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "run_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agent_eval_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "case_id",
            sa.Integer(),
            sa.ForeignKey(f"{_S}.agent_eval_cases.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("case_key", sa.String(length=64), nullable=False),
        sa.Column("case_name", sa.String(length=160), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("trial_index", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("passed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("score", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("answer", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "retrieved_contexts",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "deterministic_checks",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "judge_scores",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "metrics",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        schema=_S,
    )
    op.create_index(
        "ix_agent_eval_results_run",
        "agent_eval_results",
        ["run_id", "order_index"],
        schema=_S,
    )
    op.create_index("ix_agent_eval_results_case", "agent_eval_results", ["case_id"], schema=_S)


def downgrade() -> None:
    op.drop_index("ix_agent_eval_results_case", table_name="agent_eval_results", schema=_S)
    op.drop_index("ix_agent_eval_results_run", table_name="agent_eval_results", schema=_S)
    op.drop_table("agent_eval_results", schema=_S)
    op.drop_index("ix_agent_eval_runs_created", table_name="agent_eval_runs", schema=_S)
    op.drop_index("ix_agent_eval_runs_status", table_name="agent_eval_runs", schema=_S)
    op.drop_index("ix_agent_eval_runs_dataset", table_name="agent_eval_runs", schema=_S)
    op.drop_table("agent_eval_runs", schema=_S)
    op.drop_index("ix_agent_eval_cases_dataset_order", table_name="agent_eval_cases", schema=_S)
    op.drop_table("agent_eval_cases", schema=_S)
    op.drop_table("agent_eval_datasets", schema=_S)
