"""Execution contract on the paper side: per-strategy paper accounts, fill and exit candles.

- paper_accounts: one virtual cash account per paper or shadow strategy, with the newest
  candle the scanner evaluated for it.
- positions.entry_candle_open_time (backfilled from the signal: the candle after the
  signal candle) and positions.exit_candle_open_time (null on rows closed before this).
- signal status 'skipped_insufficient_cash'.

Downgrade fails (and changes nothing) while any signal is 'skipped_insufficient_cash',
since that row would violate the restored constraint.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
SIMULATED_MODES = ("paper", "shadow")
SIGNAL_STATUSES_BEFORE = ("pending", "confirmed", "skipped", "expired")
SIGNAL_STATUSES_AFTER = (
    "pending",
    "confirmed",
    "skipped",
    "expired",
    "skipped_insufficient_cash",
)
# Every timeframe a strategy spec allows, as a Postgres interval.
TIMEFRAME_INTERVALS = {"1h": "1 hour", "4h": "4 hours"}


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _set_signal_statuses(statuses: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_signals_status_allowed"), "signals", type_="check")
    op.create_check_constraint(
        op.f("ck_signals_status_allowed"), "signals", _text_in("status", statuses)
    )


def upgrade() -> None:
    op.create_table(
        "paper_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("starting_cash", sa.Numeric(), nullable=False),
        sa.Column("cash", sa.Numeric(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_scanned_candle_open_time", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("strategy_id", name=op.f("uq_paper_accounts_strategy_id")),
        sa.CheckConstraint(
            _text_in("mode", SIMULATED_MODES), name=op.f("ck_paper_accounts_mode_allowed")
        ),
        sa.CheckConstraint(
            "starting_cash > 0", name=op.f("ck_paper_accounts_starting_cash_positive")
        ),
    )
    op.add_column(
        "positions", sa.Column("entry_candle_open_time", sa.DateTime(timezone=True), nullable=True)
    )
    interval_by_timeframe = " ".join(
        f"WHEN '{timeframe}' THEN interval '{interval}'"
        for timeframe, interval in TIMEFRAME_INTERVALS.items()
    )
    op.execute(
        "UPDATE positions SET entry_candle_open_time = signals.signal_candle_open_time"
        f" + CASE signals.timeframe {interval_by_timeframe} END"
        " FROM signals WHERE signals.id = positions.signal_id"
    )
    op.alter_column("positions", "entry_candle_open_time", nullable=False)
    op.add_column(
        "positions", sa.Column("exit_candle_open_time", sa.DateTime(timezone=True), nullable=True)
    )
    _set_signal_statuses(SIGNAL_STATUSES_AFTER)


def downgrade() -> None:
    _set_signal_statuses(SIGNAL_STATUSES_BEFORE)
    op.drop_column("positions", "exit_candle_open_time")
    op.drop_column("positions", "entry_candle_open_time")
    op.drop_table("paper_accounts")
