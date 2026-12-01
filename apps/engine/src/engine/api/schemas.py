"""Response and request bodies of the engine API.

Money, prices, quantities and pnl are decimal strings in fixed-point notation (never JSON
numbers, never exponent notation): the web app renders them and does no arithmetic on them.
Timestamps are ISO-8601 in UTC.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict

# Mirrors engine.db.models.SIGNAL_STATUSES / POSITION_STATUSES / TRADING_MODES (kept in
# step by a test).
SignalStatus = Literal[
    "pending", "confirmed", "skipped", "expired", "skipped_insufficient_cash", "rejected_by_risk"
]
PositionStatus = Literal["opening", "open", "closing", "closed"]
TradingMode = Literal["paper", "live", "shadow"]


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("naive datetime reached the API boundary")
    return moment.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def optional_decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else decimal_text(value)


class ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ErrorDetail(ResponseModel):
    type: str
    message: str


class ErrorEnvelope(ResponseModel):
    error: ErrorDetail


class LastScan(ResponseModel):
    started_at: UtcDatetime
    status: str
    signals_created: int


class Release(ResponseModel):
    """What deploy/deploy.sh recorded in the RELEASE file of the deployed tree: the commit,
    whether the working tree had uncommitted changes on top of it, and when it shipped."""

    commit: str
    dirty: bool
    deployed_at: UtcDatetime


class Health(ResponseModel):
    status: Literal["ok"]
    database: Literal["ok", "error"]
    last_scan: LastScan | None
    # None where no RELEASE file exists (development) or it cannot be read.
    release: Release | None


class SignalItem(ResponseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID
    strategy_name: str
    symbol: str
    timeframe: str
    mode: TradingMode
    status: str
    reference_price: str
    proposed_quantity: str
    proposed_notional: str
    stop_price: str
    take_profit_price: str | None
    signal_candle_open_time: UtcDatetime
    created_at: UtcDatetime | None
    expires_at: UtcDatetime
    decided_at: UtcDatetime | None
    actionable: bool


class PositionItem(ResponseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID
    strategy_name: str
    signal_id: uuid.UUID
    symbol: str
    timeframe: str
    mode: TradingMode
    status: str
    quantity: str
    average_entry_price: str
    stop_price: str
    take_profit_price: str | None
    max_holding_until: UtcDatetime
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None
    exit_reason: str | None
    realized_pnl: str | None
    fees_total: str
    last_price: str | None
    unrealized_pnl: str | None


class StrategyItem(ResponseModel):
    id: uuid.UUID
    name: str
    status: str
    timeframe: str | None
    symbols: list[str]
    hypothesis_id: uuid.UUID
    hypothesis_title: str
    hypothesis_status: str
    created_at: UtcDatetime
    open_position_count: int
    closed_position_count: int
    realized_pnl_total: str


class StrategyStatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to: Literal["live", "paused", "retired"]
    paper_test: bool = False


class AiSpend(ResponseModel):
    month_to_date_usd: str
    monthly_cap_usd: str
    remaining_usd: str


class ResearchFunnel(ResponseModel):
    counts: dict[str, int]
    total: int
    ai_spend: AiSpend


# Mirrors engine.db.models.TRADING_MODES (kept in step by a test).
DashboardMode = Literal["paper", "shadow", "live"]


class DashboardModes(ResponseModel):
    """paper and shadow always; live once there is live money to show (a live snapshot,
    position or deposit)."""

    modes: list[DashboardMode]


class DashboardAccount(ResponseModel):
    strategy_id: uuid.UUID
    strategy_name: str
    status: str
    cash: str
    equity: str | None
    realized_pnl: str
    unrealized_pnl: str | None
    closed_trade_count: int


class DashboardSummary(ResponseModel):
    """equity = free_cash + committed; committed marks the open positions at the latest
    closed candle, committed_at_cost is what they took out of cash (entry notional + fee).
    The marked figures are null when an open position has no price to mark at.
    deposits_total sums the accounts' starting cash; trading_pnl = equity - deposits_total.

    Live: equity, free_cash and committed are the newest live account snapshot's (as_of,
    marked at the exchange tickers of that pass; null before the first one), deposits_total
    sums live_deposits (null while none is recorded, and trading_pnl with it), and accounts
    is empty: live has no per-strategy accounts. as_of is null for the simulated modes,
    which are computed at request time."""

    mode: DashboardMode
    as_of: UtcDatetime | None
    equity: str | None
    free_cash: str | None
    committed: str | None
    committed_at_cost: str
    realized_pnl: str
    unrealized_pnl: str | None
    deposits_total: str | None
    trading_pnl: str | None
    accounts: list[DashboardAccount]


class EquityPoint(ResponseModel):
    taken_at: UtcDatetime
    equity: str


class EquityCurve(ResponseModel):
    mode: DashboardMode
    points: list[EquityPoint]


class DashboardStrategy(ResponseModel):
    """win_rate and utilization_fraction are fractions (utilization exceeds 1 when positions
    overlap); actual_return_per_dollar_day is realized PnL per dollar of entry notional per
    day held, also a fraction. Each is null while there is nothing to measure."""

    strategy_id: uuid.UUID
    strategy_name: str
    status: str
    closed_trade_count: int
    win_rate: str | None
    realized_pnl: str
    unrealized_pnl: str | None
    average_hold_hours: str | None
    utilization_fraction: str | None
    actual_return_per_dollar_day: str | None
    train_profit_factor: str | None


class DashboardStrategies(ResponseModel):
    mode: DashboardMode
    strategies: list[DashboardStrategy]
