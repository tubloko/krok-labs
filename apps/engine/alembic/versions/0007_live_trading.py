"""Live trading (phase 4b): the live halt, live enablement, risk-rejected signals.

- live_halts: a halt of all live trading is in force while a row has cleared_at null.
- strategies.live_enabled, with a partial unique index so at most one strategy is
  live-enabled at a time (the CLI refuses a second one with a clear error first).
- signal status 'rejected_by_risk'.

Downgrade fails (and changes nothing) while any signal is 'rejected_by_risk', since that
row would violate the restored constraint.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
SIGNAL_STATUSES_BEFORE = (
    "pending",
    "confirmed",
    "skipped",
    "expired",
    "skipped_insufficient_cash",
)
SIGNAL_STATUSES_AFTER = (*SIGNAL_STATUSES_BEFORE, "rejected_by_risk")
SINGLE_LIVE_ENABLED_INDEX = "uq_strategies_single_live_enabled"


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _set_signal_statuses(statuses: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_signals_status_allowed"), "signals", type_="check")
    op.create_check_constraint(
        op.f("ck_signals_status_allowed"), "signals", _text_in("status", statuses)
    )


def upgrade() -> None:
    op.create_table(
        "live_halts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "strategies",
        sa.Column("live_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        SINGLE_LIVE_ENABLED_INDEX,
        "strategies",
        ["live_enabled"],
        unique=True,
        postgresql_where=sa.text("live_enabled"),
    )
    _set_signal_statuses(SIGNAL_STATUSES_AFTER)


def downgrade() -> None:
    _set_signal_statuses(SIGNAL_STATUSES_BEFORE)
    op.drop_index(SINGLE_LIVE_ENABLED_INDEX, table_name="strategies")
    op.drop_column("strategies", "live_enabled")
    op.drop_table("live_halts")
