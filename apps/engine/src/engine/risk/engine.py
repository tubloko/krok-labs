"""The risk engine: a pure deterministic check of one order request (domain rule 7).

evaluate_order(state, request, limits) -> Allowed | Denied(rule, reason). No I/O, no
clock, no AI: everything a rule reads arrives in its arguments, built by the caller from
the database and the exchange. Money and quantities are Decimal throughout (domain rule 1).
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final, Literal

from engine.risk.limits import RiskLimits

Side = Literal["buy", "sell"]
RuleName = Literal[
    "kill_switch",
    "strategy_enabled",
    "symbol_in_spec",
    "long_only",
    "single_position",
    "quantity_valid",
    "order_notional",
    "total_exposure",
    "price_sanity",
    "daily_loss",
    "entries_per_day",
    "signal_fresh",
    "idempotency",
    "sufficient_balance",
    "drawdown_kill",
]


@dataclass(frozen=True)
class OpenPosition:
    strategy_id: uuid.UUID
    symbol: str
    quantity: Decimal
    # quantity x the current mark price, in USDT.
    marked_value: Decimal


@dataclass(frozen=True)
class AccountState:
    """The live account as the caller measured it right before the order.

    equity = free cash + the open positions' marked value; peak_equity is the highest
    equity recorded so far. realized_pnl_today and entries_today count the current UTC day.
    """

    free_cash: Decimal
    equity: Decimal
    peak_equity: Decimal
    realized_pnl_today: Decimal
    entries_today: int
    open_positions: tuple[OpenPosition, ...]
    seen_idempotency_keys: frozenset[str]


@dataclass(frozen=True)
class OrderRequest:
    """One market order a strategy wants to send.

    reference_price is the price the order is valued at (notional = quantity x
    reference_price); equity_fraction is the strategy spec's sizing fraction (execution
    contract 4.1). signal_expires_at is None for an exit, which no signal drives.
    """

    strategy_id: uuid.UUID
    symbol: str
    side: Side
    quantity: Decimal
    reference_price: Decimal
    last_closed_candle_close: Decimal
    signal_expires_at: datetime | None
    now: datetime
    idempotency_key: str
    equity_fraction: Decimal
    strategy_live_enabled: bool
    symbol_in_spec: bool
    exchange_minimum_notional: Decimal
    exchange_quantity_step: Decimal


@dataclass(frozen=True)
class Allowed:
    pass


@dataclass(frozen=True)
class Denied:
    rule: RuleName
    reason: str


RiskVerdict = Allowed | Denied
RiskRule = Callable[[AccountState, OrderRequest, RiskLimits], Denied | None]


def evaluate_order(state: AccountState, request: OrderRequest, limits: RiskLimits) -> RiskVerdict:
    """Runs every rule in RISK_RULES order; the first denial wins, else Allowed.

    Entries and exits are judged differently on purpose. A buy opens risk, so every rule
    applies to it. A sell is only allowed when it closes (all or part of) an open position
    of the same strategy and symbol (long_only), and such an exit only reduces risk, so it
    must stay possible in the middle of an incident. It therefore bypasses the entry-only
    rules: kill_switch (the kill switch blocks NEW entries only; closing stays possible
    when live trading is switched off), strategy_enabled (a strategy switched off must
    still be able to leave its position), single_position, order_notional, total_exposure,
    daily_loss, entries_per_day, signal_fresh and idempotency (an exit is driven by the
    position, not by a signal), sufficient_balance (a sell spends no cash) and
    drawdown_kill. A sell still has to pass symbol_in_spec, long_only, quantity_valid and
    price_sanity.
    """
    for rule in RISK_RULES:
        denial = rule(state, request, limits)
        if denial is not None:
            return denial
    return Allowed()


def order_notional(request: OrderRequest) -> Decimal:
    return request.quantity * request.reference_price


def check_kill_switch(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: live_trading_enabled false denies every buy."""
    if _is_exit(request) or limits.live_trading_enabled:
        return None
    return Denied("kill_switch", "live trading is disabled (risk.toml live_trading_enabled)")


def check_strategy_enabled(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: a buy needs the strategy enabled for live trading."""
    if _is_exit(request) or request.strategy_live_enabled:
        return None
    return Denied("strategy_enabled", f"strategy {request.strategy_id} is not enabled for live")


def check_symbol_in_spec(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Both sides: the symbol must be one of the strategy spec's symbols."""
    if request.symbol_in_spec:
        return None
    return Denied(
        "symbol_in_spec",
        f"{request.symbol} is not a symbol of strategy {request.strategy_id}'s spec",
    )


def check_long_only(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Spot without shorting: a buy always passes; a sell must close an open position.

    The sell's quantity may equal the held quantity (a full close) but not exceed it.
    Any other side is denied.
    """
    if request.side == "buy":
        return None
    if request.side != "sell":
        return Denied("long_only", f"unknown order side {request.side!r}")
    positions = _strategy_symbol_positions(state, request)
    if not positions:
        return Denied(
            "long_only",
            f"sell of {request.symbol} with no open position of strategy {request.strategy_id};"
            " spot is long-only",
        )
    held_quantity = sum(  # pragma: no mutate
        (position.quantity for position in positions),
        Decimal(0),
    )
    if request.quantity > held_quantity:
        return Denied(
            "long_only",
            f"sell quantity {request.quantity} exceeds the held {held_quantity} {request.symbol}",
        )
    return None


def check_single_position(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: one position per symbol per strategy."""
    if _is_exit(request) or not _strategy_symbol_positions(state, request):
        return None
    return Denied(
        "single_position",
        f"strategy {request.strategy_id} already holds an open {request.symbol} position",
    )


def check_quantity_valid(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Both sides: quantity > 0, notional >= the exchange minimum (equal passes), and
    quantity an exact multiple of the exchange's quantity step (which must be > 0)."""
    if request.quantity <= 0:
        return Denied("quantity_valid", f"quantity {request.quantity} is not positive")
    if request.exchange_quantity_step <= 0:
        return Denied(
            "quantity_valid",
            f"exchange quantity step {request.exchange_quantity_step} is not positive",
        )
    notional = order_notional(request)
    if notional < request.exchange_minimum_notional:
        return Denied(
            "quantity_valid",
            f"notional {notional} is below the exchange minimum"
            f" {request.exchange_minimum_notional}",
        )
    if request.quantity % request.exchange_quantity_step != 0:
        return Denied(
            "quantity_valid",
            f"quantity {request.quantity} is not a multiple of the exchange step"
            f" {request.exchange_quantity_step}",
        )
    return None


def check_order_notional(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: notional <= equity_fraction x equity and <= max_order_notional_usdt
    (equal passes both)."""
    if _is_exit(request):
        return None
    notional = order_notional(request)
    commitment = request.equity_fraction * state.equity
    if notional > commitment:
        return Denied(
            "order_notional",
            f"notional {notional} exceeds equity_fraction {request.equity_fraction}"
            f" x equity {state.equity} = {commitment}",
        )
    if notional > limits.max_order_notional_usdt:
        return Denied(
            "order_notional",
            f"notional {notional} exceeds max_order_notional_usdt {limits.max_order_notional_usdt}",
        )
    return None


def check_total_exposure(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: open positions' marked value + this notional <=
    max_total_exposure_fraction x equity (equal passes)."""
    if _is_exit(request):
        return None
    open_exposure = sum(  # pragma: no mutate
        (position.marked_value for position in state.open_positions),
        Decimal(0),
    )
    notional = order_notional(request)
    exposure_after_fill = open_exposure + notional
    exposure_cap = limits.max_total_exposure_fraction * state.equity
    if exposure_after_fill <= exposure_cap:
        return None
    return Denied(
        "total_exposure",
        f"exposure after fill {exposure_after_fill} (open {open_exposure} + order"
        f" {notional}) exceeds max_total_exposure_fraction"
        f" {limits.max_total_exposure_fraction} x equity {state.equity} = {exposure_cap}",
    )


def check_price_sanity(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Both sides: |reference - last close| / last close <= price_sanity_band_fraction
    (equal passes); a last close that is not positive is denied."""
    last_close = request.last_closed_candle_close
    if last_close <= 0:
        return Denied("price_sanity", f"last closed candle close {last_close} is not positive")
    deviation = abs(request.reference_price - last_close) / last_close
    if deviation <= limits.price_sanity_band_fraction:
        return None
    return Denied(
        "price_sanity",
        f"reference price {request.reference_price} deviates {deviation} from the last"
        f" closed candle close {last_close}, beyond the band"
        f" {limits.price_sanity_band_fraction}",
    )


def check_daily_loss(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: realized PnL today <= -daily_loss_limit_usdt denies (equal denies)."""
    if _is_exit(request) or state.realized_pnl_today > -limits.daily_loss_limit_usdt:
        return None
    return Denied(
        "daily_loss",
        f"realized PnL today {state.realized_pnl_today} has reached the daily loss limit"
        f" -{limits.daily_loss_limit_usdt}",
    )


def check_entries_per_day(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: allowed while entries_today < max_entries_per_day (equal denies)."""
    if _is_exit(request) or state.entries_today < limits.max_entries_per_day:
        return None
    return Denied(
        "entries_per_day",
        f"{state.entries_today} entries today reached max_entries_per_day"
        f" {limits.max_entries_per_day}",
    )


def check_signal_fresh(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: now < signal_expires_at (equal denies: the signal expired, as in
    paper trading); both moments must be timezone-aware UTC, and a buy needs an expiry."""
    if _is_exit(request):
        return None
    expires_at = request.signal_expires_at
    if expires_at is None:
        return Denied("signal_fresh", "a buy needs the expiry of the signal it executes")
    if not (_is_utc(request.now) and _is_utc(expires_at)):
        return Denied(
            "signal_fresh",
            f"now {request.now!r} and signal expiry {expires_at!r} must be timezone-aware UTC",
        )
    if request.now < expires_at:
        return None
    return Denied(
        "signal_fresh",
        f"signal expired at {expires_at.isoformat()} (now {request.now.isoformat()})",
    )


def check_idempotency(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: the idempotency key must not have been used before."""
    if _is_exit(request) or request.idempotency_key not in state.seen_idempotency_keys:
        return None
    return Denied("idempotency", f"idempotency key {request.idempotency_key!r} was already used")


def check_sufficient_balance(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only: notional x (1 + fee_buffer_fraction) <= free cash (equal passes)."""
    if _is_exit(request):
        return None
    notional = order_notional(request)
    required_cash = notional * (1 + limits.fee_buffer_fraction)
    if required_cash <= state.free_cash:
        return None
    return Denied(
        "sufficient_balance",
        f"order needs {required_cash} (notional {notional} x (1 +"
        f" {limits.fee_buffer_fraction})) but free cash is {state.free_cash}",
    )


def check_drawdown_kill(
    state: AccountState, request: OrderRequest, limits: RiskLimits
) -> Denied | None:
    """Entries only, and only when account_drawdown_kill_fraction is configured:
    equity < peak_equity x (1 - fraction) denies (equal passes)."""
    kill_fraction = limits.account_drawdown_kill_fraction
    if _is_exit(request) or kill_fraction is None:
        return None
    equity_floor = state.peak_equity * (1 - kill_fraction)
    if state.equity >= equity_floor:
        return None
    return Denied(
        "drawdown_kill",
        f"equity {state.equity} is below peak equity {state.peak_equity} x (1 -"
        f" {kill_fraction}) = {equity_floor}",
    )


RISK_RULES: Final[tuple[RiskRule, ...]] = (
    check_kill_switch,
    check_strategy_enabled,
    check_symbol_in_spec,
    check_long_only,
    check_single_position,
    check_quantity_valid,
    check_order_notional,
    check_total_exposure,
    check_price_sanity,
    check_daily_loss,
    check_entries_per_day,
    check_signal_fresh,
    check_idempotency,
    check_sufficient_balance,
    check_drawdown_kill,
)


def _is_exit(request: OrderRequest) -> bool:
    return request.side == "sell"


def _strategy_symbol_positions(
    state: AccountState, request: OrderRequest
) -> tuple[OpenPosition, ...]:
    return tuple(
        position
        for position in state.open_positions
        if position.strategy_id == request.strategy_id and position.symbol == request.symbol
    )


def _is_utc(moment: datetime) -> bool:
    return moment.utcoffset() == timedelta(0)
