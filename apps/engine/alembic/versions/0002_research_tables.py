"""Create hypotheses, strategies, research_runs, reviews and audit_events.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-05
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
HYPOTHESIS_STATUSES = (
    "proposed",
    "specced",
    "testing",
    "validated",
    "reviewed",
    "approved",
    "rejected",
)
STRATEGY_STATUSES = ("candidate", "approved", "live", "paused", "retired")
RESEARCH_RUN_KINDS = ("backtest", "walk_forward", "parameter_sweep", "robustness", "final_test")
DATA_SPLITS = ("train", "validation", "final_test")


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _created_at() -> sa.Column[datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "hypotheses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _created_at(),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("success_criteria", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("ai_model", sa.Text(), nullable=True),
        sa.Column("ai_cost_usd", sa.Numeric(), server_default="0", nullable=False),
        sa.CheckConstraint(
            _text_in("source", ("ai", "human")), name=op.f("ck_hypotheses_source_allowed")
        ),
        sa.CheckConstraint(
            _text_in("status", HYPOTHESIS_STATUSES), name=op.f("ck_hypotheses_status_allowed")
        ),
        sa.CheckConstraint(
            "status <> 'rejected' OR rejection_reason IS NOT NULL",
            name=op.f("ck_hypotheses_rejected_has_reason"),
        ),
    )
    op.create_table(
        "strategies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("hypothesis_id", sa.Uuid(), sa.ForeignKey("hypotheses.id"), nullable=False),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("spec", postgresql.JSONB(), nullable=False),
        sa.Column("spec_schema_version", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        _created_at(),
        sa.CheckConstraint(
            _text_in("status", STRATEGY_STATUSES), name=op.f("ck_strategies_status_allowed")
        ),
    )
    op.create_index("ix_strategies_hypothesis_id", "strategies", ["hypothesis_id"])
    op.create_table(
        "research_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("data_split", sa.Text(), nullable=False),
        sa.Column("data_range", postgresql.JSONB(), nullable=False),
        sa.Column("dataset_fingerprint", sa.Text(), nullable=False),
        sa.Column("random_seed", sa.BigInteger(), nullable=True),
        sa.Column("engine_versions", postgresql.JSONB(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(), nullable=False),
        sa.Column("artifacts_path", sa.Text(), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=False),
        _created_at(),
        sa.CheckConstraint(
            _text_in("kind", RESEARCH_RUN_KINDS), name=op.f("ck_research_runs_kind_allowed")
        ),
        sa.CheckConstraint(
            _text_in("data_split", DATA_SPLITS), name=op.f("ck_research_runs_data_split_allowed")
        ),
    )
    op.create_index("ix_research_runs_strategy_id", "research_runs", ["strategy_id"])
    op.create_table(
        "reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("findings", postgresql.JSONB(), nullable=False),
        sa.Column("ai_model", sa.Text(), nullable=False),
        sa.Column("ai_cost_usd", sa.Numeric(), nullable=False),
        _created_at(),
        sa.CheckConstraint(
            _text_in("verdict", ("pass", "fail")), name=op.f("ck_reviews_verdict_allowed")
        ),
    )
    op.create_index("ix_reviews_strategy_id", "reviews", ["strategy_id"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_audit_events_entity", "audit_events", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("reviews")
    op.drop_table("research_runs")
    op.drop_table("strategies")
    op.drop_table("hypotheses")
