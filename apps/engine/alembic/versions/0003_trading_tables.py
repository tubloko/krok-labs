"""Create hot_candles, signals, positions, orders, fills, scanner_runs and account_snapshots.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-05
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
TRADING_MODES = ("paper", "live")
SIGNAL_STATUSES = ("pending", "confirmed", "skipped", "expired")
ORDER_PURPOSES = ("entry", "stop_loss", "take_profit", "exit_time", "exit_rule", "manual_exit")
ORDER_TYPES = ("market", "stop_loss_limit", "oco", "limit")
ORDER_SIDES = ("buy", "sell")
ORDER_STATUSES = (
    "pending_risk",
    "rejected_by_risk",
    "submitted",
    "partially_filled",
    "filled",
    "canceled",
    "failed",
)
POSITION_STATUSES = ("opening", "open", "closing", "closed")
EXIT_REASONS = ("stop", "take_profit", "time", "strategy_rule", "manual")
SCANNER_RUN_STATUSES = ("ok", "failed")


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _mode_allowed(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        _text_in("mode", TRADING_MODES), name=op.f(f"ck_{table}_mode_allowed")
    )


def _status_allowed(table: str, allowed: tuple[str, ...]) -> sa.CheckConstraint:
    return sa.CheckConstraint(_text_in("status", allowed), name=op.f(f"ck_{table}_status_allowed"))


def _timestamp(name: str, *, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _now_default(name: str) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "hot_candles",
        sa.Column("symbol", sa.Text(), primary_key=True),
        sa.Column("timeframe", sa.Text(), primary_key=True),
        sa.Column("open_time", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.Numeric(), nullable=False),
    )
    op.create_table(
        "signals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        _timestamp("signal_candle_open_time"),
        sa.Column("reference_price", sa.Numeric(), nullable=False),
        sa.Column("proposed_quantity", sa.Numeric(), nullable=False),
        sa.Column("proposed_notional", sa.Numeric(), nullable=False),
        sa.Column("stop_price", sa.Numeric(), nullable=False),
        sa.Column("take_profit_price", sa.Numeric(), nullable=True),
        _timestamp("expires_at"),
        sa.Column("status", sa.Text(), nullable=False),
        _timestamp("decided_at", nullable=True),
        sa.UniqueConstraint(
            "strategy_id",
            "symbol",
            "signal_candle_open_time",
            name=op.f("uq_signals_strategy_id_symbol_signal_candle_open_time"),
        ),
        _mode_allowed("signals"),
        _status_allowed("signals", SIGNAL_STATUSES),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)",
            name=op.f("ck_signals_decided_unless_pending"),
        ),
    )
    op.create_index("ix_signals_status", "signals", ["status"])
    op.create_index("ix_signals_strategy_id", "signals", ["strategy_id"])
    op.create_table(
        "positions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("signal_id", sa.Uuid(), sa.ForeignKey("signals.id"), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("average_entry_price", sa.Numeric(), nullable=False),
        sa.Column("stop_price", sa.Numeric(), nullable=False),
        sa.Column("take_profit_price", sa.Numeric(), nullable=True),
        _timestamp("max_holding_until"),
        _timestamp("opened_at"),
        _timestamp("closed_at", nullable=True),
        sa.Column("exit_reason", sa.Text(), nullable=True),
        sa.Column("realized_pnl", sa.Numeric(), nullable=True),
        sa.Column("fees_total", sa.Numeric(), nullable=False),
        sa.UniqueConstraint("signal_id", name=op.f("uq_positions_signal_id")),
        _mode_allowed("positions"),
        _status_allowed("positions", POSITION_STATUSES),
        sa.CheckConstraint(
            f"exit_reason IS NULL OR {_text_in('exit_reason', EXIT_REASONS)}",
            name=op.f("ck_positions_exit_reason_allowed"),
        ),
        sa.CheckConstraint(
            "status <> 'closed' OR (closed_at IS NOT NULL AND exit_reason IS NOT NULL"
            " AND realized_pnl IS NOT NULL)",
            name=op.f("ck_positions_closed_is_complete"),
        ),
    )
    op.create_index("ix_positions_status_mode", "positions", ["status", "mode"])
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("signal_id", sa.Uuid(), sa.ForeignKey("signals.id"), nullable=True),
        sa.Column("position_id", sa.Uuid(), sa.ForeignKey("positions.id"), nullable=True),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("exchange", sa.Text(), nullable=False),
        sa.Column("client_order_id", sa.Text(), nullable=False),
        sa.Column("exchange_order_id", sa.Text(), nullable=True),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("requested_quantity", sa.Numeric(), nullable=False),
        sa.Column("requested_price", sa.Numeric(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("risk_check_result", postgresql.JSONB(), nullable=True),
        _now_default("created_at"),
        _now_default("updated_at"),
        sa.UniqueConstraint("client_order_id", name=op.f("uq_orders_client_order_id")),
        _mode_allowed("orders"),
        sa.CheckConstraint(
            _text_in("purpose", ORDER_PURPOSES), name=op.f("ck_orders_purpose_allowed")
        ),
        sa.CheckConstraint(_text_in("type", ORDER_TYPES), name=op.f("ck_orders_type_allowed")),
        sa.CheckConstraint(_text_in("side", ORDER_SIDES), name=op.f("ck_orders_side_allowed")),
        _status_allowed("orders", ORDER_STATUSES),
    )
    op.create_index("ix_orders_position_id", "orders", ["position_id"])
    # The (order_id, exchange_trade_id) unique index also serves lookups by order_id.
    op.create_table(
        "fills",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("exchange_trade_id", sa.Text(), nullable=False),
        sa.Column("price", sa.Numeric(), nullable=False),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("fee", sa.Numeric(), nullable=False),
        sa.Column("fee_asset", sa.Text(), nullable=False),
        _timestamp("executed_at"),
        sa.UniqueConstraint(
            "order_id", "exchange_trade_id", name=op.f("uq_fills_order_id_exchange_trade_id")
        ),
    )
    op.create_table(
        "scanner_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _timestamp("started_at"),
        _timestamp("finished_at"),
        _timestamp("candle_open_time"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("strategies_evaluated", sa.Integer(), nullable=False),
        sa.Column("signals_created", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        _status_allowed("scanner_runs", SCANNER_RUN_STATUSES),
    )
    op.create_table(
        "account_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("mode", sa.Text(), nullable=False),
        _timestamp("taken_at"),
        sa.Column("balances", postgresql.JSONB(), nullable=False),
        sa.Column("total_value_usdt", sa.Numeric(), nullable=False),
        _mode_allowed("account_snapshots"),
    )


def downgrade() -> None:
    op.drop_table("account_snapshots")
    op.drop_table("scanner_runs")
    op.drop_table("fills")
    op.drop_table("orders")
    op.drop_table("positions")
    op.drop_table("signals")
    op.drop_table("hot_candles")
