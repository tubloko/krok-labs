"""Paper execution: signals become simulated orders, fills and positions in the shared tables.

Implements the paper side of docs/execution-contract.md: entries sized against the
strategy's own paper account at the fill (section 4), stops and targets anchored at the
fill and checked from the fill candle on (section 3), the time exit at the open of
fill candle + max_hold_candles (3.4), one fill opportunity per signal (2.3).

Plain functions over a Session; the caller owns the transaction. Every state change adds
its audit event to that same transaction. Money and quantities are Decimal throughout;
spec fractions (research floats) enter through str(), as in the scanner.
"""

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final, Literal, Protocol, get_args

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.models import (
    SIMULATED_MODES,
    AccountSnapshot,
    Fill,
    Order,
    PaperAccount,
    Position,
    Signal,
    Strategy,
)
from engine.marketdata.timeframes import timeframe_milliseconds
from engine.scanner.hotcandles import decimal_from_research_float, hot_candles_after
from engine.strategyspec.spec import StrategySpec
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

logger = structlog.get_logger()

TradingMode = Literal["paper", "live", "shadow"]
ExitReason = Literal["stop", "take_profit", "time", "strategy_rule", "manual"]

PAPER_MODE: Final = "paper"
SHADOW_MODE: Final = "shadow"
# The strategy status a signal's mode requires: shadow signals come only from shadow
# strategies, and shadow strategies never produce a signal a human could act on.
SIGNALING_STRATEGY_STATUS: Final[Mapping[TradingMode, str]] = {
    "paper": "live",
    "live": "live",
    "shadow": "shadow",
}
# The taker fee the backtests model (0.1% per side), charged in the quote asset.
PAPER_TAKER_FEE_RATE: Final = Decimal("0.001")
# The slippage the backtests model (0.05% per fill, always against us): a simulated buy
# fills that much above the market price, a simulated sell that much below it.
PAPER_SLIPPAGE_FRACTION: Final = Decimal("0.0005")
PAPER_FEE_ASSET: Final = "USDT"
QUANTITY_STEP: Final = Decimal("0.00000001")
SKIPPED_INSUFFICIENT_CASH: Final = "skipped_insufficient_cash"
EXCHANGE: Final = "binance"
SIGNAL_UNIQUE_CONSTRAINT: Final = "uq_signals_strategy_id_symbol_signal_candle_open_time"
EXIT_ORDER_PURPOSES: Final[Mapping[ExitReason, str]] = {
    "stop": "stop_loss",
    "take_profit": "take_profit",
    "time": "exit_time",
    "strategy_rule": "exit_rule",
    "manual": "manual_exit",
}


class PaperTradingError(ValueError):
    pass


class SignalNotFoundError(LookupError):
    pass


class PositionNotFoundError(LookupError):
    pass


# symbol -> the price an open position is marked at when the account's equity is measured.
MarkPriceLookup = Callable[[str], Decimal]


@dataclass(frozen=True)
class CandlePrices:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


# (symbol, start, end) -> the 1-minute candles opening in [start, end) aggregated into one
# (first open, highest high, lowest low, last close), or None unless every one of them was
# observed.
MinuteRangeLookup = Callable[[str, datetime, datetime], CandlePrices | None]


@dataclass(frozen=True)
class ExitDecision:
    exit_price: Decimal
    exit_reason: ExitReason


class ExitLevels(Protocol):
    """What exit evaluation reads from a position; a Position row satisfies it."""

    @property
    def stop_price(self) -> Decimal: ...
    @property
    def take_profit_price(self) -> Decimal | None: ...
    @property
    def max_holding_until(self) -> datetime: ...
    @property
    def entry_candle_open_time(self) -> datetime: ...


@dataclass(frozen=True)
class EntrySize:
    """commitment = equity_fraction x account equity, the cash an entry is allowed to spend.

    The quantity is what the commitment buys at the fill including the entry fee, rounded
    down to QUANTITY_STEP, so cost (notional + fee) never exceeds the commitment; the few
    units of rounding stay in cash.
    """

    commitment: Decimal
    quantity: Decimal
    notional: Decimal
    fee: Decimal

    @property
    def cost(self) -> Decimal:
        return self.notional + self.fee


@dataclass(frozen=True)
class EntrySkipped:
    """A fill the account could not fund: the signal is now 'skipped_insufficient_cash'."""

    signal: Signal
    account_equity: Decimal
    commitment: Decimal
    free_cash: Decimal


def strategy_spec(strategy: Strategy) -> StrategySpec:
    return StrategySpec.model_validate_json(json.dumps(strategy.spec))


def timeframe_duration(timeframe: str) -> timedelta:
    return timedelta(milliseconds=timeframe_milliseconds(timeframe))


def containing_candle_open_time(moment: datetime, timeframe: str) -> datetime:
    moment_milliseconds = milliseconds_from_datetime(moment)
    return datetime_from_milliseconds(
        moment_milliseconds - moment_milliseconds % timeframe_milliseconds(timeframe)
    )


def fill_candle_open_time(signal_candle_open_time: datetime, timeframe: str) -> datetime:
    return signal_candle_open_time + timeframe_duration(timeframe)


def signal_expires_at(signal_candle_open_time: datetime, timeframe: str) -> datetime:
    """Close of the fill candle (the candle after the signal candle).

    A signal has exactly one fill opportunity, the fill candle (docs/execution-contract.md,
    2.3): the contract fills at its open, a human confirms while it trades, and once it has
    closed the signal expires and is never filled late. The scanner only creates the signal
    after the signal candle closed, so the window cannot end at the fill candle's open.
    """
    return signal_candle_open_time + 2 * timeframe_duration(timeframe)


def max_holding_deadline(
    signal_candle_open_time: datetime, timeframe: str, max_hold_candles: int
) -> datetime:
    """The open of fill candle + max_hold_candles, where the time exit fills (contract 3.4).

    The fill candle e is the one after the signal candle s, so this is the open of candle
    s + 1 + max_hold_candles = e + max_hold_candles, the bar at whose open the executor
    fills its time exit.
    """
    if max_hold_candles < 1:
        raise PaperTradingError(f"max_hold_candles must be at least 1, got {max_hold_candles}")
    return signal_candle_open_time + (max_hold_candles + 1) * timeframe_duration(timeframe)


def paper_fee(price: Decimal, quantity: Decimal) -> Decimal:
    return price * quantity * PAPER_TAKER_FEE_RATE


def slipped_buy_price(market_price: Decimal) -> Decimal:
    return market_price * (Decimal(1) + PAPER_SLIPPAGE_FRACTION)


def slipped_sell_price(market_price: Decimal) -> Decimal:
    return market_price * (Decimal(1) - PAPER_SLIPPAGE_FRACTION)


def paper_entry_size(
    account_equity: Decimal, equity_fraction: Decimal, fill_price: Decimal
) -> EntrySize:
    commitment = account_equity * equity_fraction
    quantity = (commitment / (Decimal(1) + PAPER_TAKER_FEE_RATE) / fill_price).quantize(
        QUANTITY_STEP, rounding=ROUND_DOWN
    )
    return EntrySize(
        commitment=commitment,
        quantity=quantity,
        notional=fill_price * quantity,
        fee=paper_fee(fill_price, quantity),
    )


def evaluate_exit_at_open(
    position: ExitLevels, candle_open_time: datetime, candle_open: Decimal
) -> ExitDecision | None:
    """The exits a candle's open alone decides, on candles after the fill candle.

    In order, first match wins (docs/execution-contract.md, 3.1-3.4):
    1. Time exit: the candle opened at or after max_holding_until -> exit at the open.
       On the due candle itself the levels are no longer checked, as in the executor;
       a later candle is an overdue exit found on catch-up, filled at that candle's open.
    2. Gap through the stop: open <= stop -> exit at the open (worse than the stop).
    3. Gap through the take profit: open >= take profit -> exit at the open.
    The fill candle is never decided by its open: its open precedes the fill. Under the
    contract's fill (open + slippage) no open can be beyond a level of that fill anyway.
    """
    if candle_open_time <= position.entry_candle_open_time:
        return None
    if candle_open_time >= position.max_holding_until:
        return ExitDecision(candle_open, "time")
    if candle_open <= position.stop_price:
        return ExitDecision(candle_open, "stop")
    take_profit = position.take_profit_price
    if take_profit is not None and candle_open >= take_profit:
        return ExitDecision(candle_open, "take_profit")
    return None


def evaluate_position_exits(
    position: ExitLevels, candle: CandlePrices, candle_open_time: datetime
) -> ExitDecision | None:
    """Decides whether one closed candle of the position's timeframe exits the position.

    Candles before the fill candle are not evaluated. The fill candle and every later one
    are, with the same rules as the executor (docs/execution-contract.md, 3), first match
    wins: the open (evaluate_exit_at_open), then a low touching the stop -> exit at the stop
    level, then a high touching the take profit -> exit at that level. The stop is checked
    first, so a candle touching both exits at the stop: OHLC cannot order intra-candle
    prices and the stop is the pessimistic reading. For the fill candle the caller passes
    the range from the entry on (fill_candle_prices), so a mid-candle human fill is judged
    on its post-fill minutes only.
    """
    if candle_open_time < position.entry_candle_open_time:
        return None
    at_open = evaluate_exit_at_open(position, candle_open_time, candle.open)
    if at_open is not None:
        return at_open
    if candle.low <= position.stop_price:
        return ExitDecision(position.stop_price, "stop")
    take_profit = position.take_profit_price
    if take_profit is not None and candle.high >= take_profit:
        return ExitDecision(take_profit, "take_profit")
    return None


def first_closed_candle_exit(
    session: Session,
    position: Position,
    timeframe: str,
    now: datetime,
    minute_range: MinuteRangeLookup | None = None,
) -> tuple[ExitDecision, datetime] | None:
    """The first closed candle from the fill candle on that exits the position, in order.

    The fill candle is judged on its post-entry part only (fill_candle_prices); every later
    candle on its whole range.
    """
    duration = timeframe_duration(timeframe)
    for candle in hot_candles_after(
        session,
        position.symbol,
        timeframe,
        after_open_time=position.entry_candle_open_time - duration,
    ):
        if candle.open_time + duration > now:
            break
        prices = CandlePrices(candle.open, candle.high, candle.low, candle.close)
        if candle.open_time == position.entry_candle_open_time:
            prices = fill_candle_prices(position, prices, timeframe, minute_range)
        decision = evaluate_position_exits(position, prices, candle.open_time)
        if decision is not None:
            return decision, candle.open_time
    return None


def fill_candle_prices(
    position: Position,
    whole_candle: CandlePrices,
    timeframe: str,
    minute_range: MinuteRangeLookup | None,
) -> CandlePrices:
    """The fill candle's range from the entry on (docs/execution-contract.md, 3).

    A fill at the candle's open (the contract's own fill, the parity replay, a shadow
    confirmation in the candle's first minute) owns the whole candle. A human fill taken
    later (15:59 inside a 12:00-16:00 candle) owns only the 1-minute candles from its
    minute to the candle's close: their lowest low and highest high replace the candle's,
    so a low printed before the fill cannot stop it. When those minutes cannot be observed
    completely the whole candle is used, the pessimistic reading, and the fallback is
    logged (fill_candle_minutes_unavailable).
    """
    entry_minute = containing_candle_open_time(position.opened_at, "1m")
    candle_close = position.entry_candle_open_time + timeframe_duration(timeframe)
    if entry_minute <= position.entry_candle_open_time or entry_minute >= candle_close:
        return whole_candle
    minutes = (
        None if minute_range is None else minute_range(position.symbol, entry_minute, candle_close)
    )
    if minutes is None:
        logger.warning(
            "fill_candle_minutes_unavailable",
            position_id=str(position.id),
            symbol=position.symbol,
            opened_at=position.opened_at.isoformat(),
            entry_candle_open_time=position.entry_candle_open_time.isoformat(),
            minute_lookup=minute_range is not None,
        )
        return whole_candle
    return CandlePrices(
        open=whole_candle.open, high=minutes.high, low=minutes.low, close=whole_candle.close
    )


def create_signal(
    session: Session,
    *,
    strategy: Strategy,
    mode: TradingMode,
    symbol: str,
    timeframe: str,
    signal_candle_open_time: datetime,
    reference_price: Decimal,
    proposed_quantity: Decimal,
    proposed_notional: Decimal,
    stop_price: Decimal,
    take_profit_price: Decimal | None,
    expires_at: datetime,
    actor: str,
) -> Signal | None:
    """Records a pending signal; None (and no error) when this signal already exists."""
    _require_utc("signal_candle_open_time", signal_candle_open_time)
    _require_utc("expires_at", expires_at)
    required_status = SIGNALING_STRATEGY_STATUS[mode]
    if strategy.status != required_status:
        raise PaperTradingError(
            f"strategy {strategy.id} is {strategy.status!r}; {mode!r} signals come only from"
            f" {required_status!r} strategies"
        )
    if proposed_quantity <= 0 or proposed_notional <= 0 or reference_price <= 0:
        raise PaperTradingError("reference price, quantity and notional must be positive")
    if not Decimal(0) < stop_price < reference_price:
        raise PaperTradingError(
            f"stop {stop_price} must be positive and below the reference price {reference_price}"
        )
    if take_profit_price is not None and take_profit_price <= reference_price:
        raise PaperTradingError(
            f"take profit {take_profit_price} must be above the reference price {reference_price}"
        )
    if expires_at <= signal_candle_open_time:
        raise PaperTradingError("a signal must expire after its signal candle opened")
    inserted_id = session.execute(
        insert(Signal)
        .values(
            id=uuid.uuid4(),
            strategy_id=strategy.id,
            mode=mode,
            symbol=symbol,
            timeframe=timeframe,
            signal_candle_open_time=signal_candle_open_time,
            reference_price=reference_price,
            proposed_quantity=proposed_quantity,
            proposed_notional=proposed_notional,
            stop_price=stop_price,
            take_profit_price=take_profit_price,
            expires_at=expires_at,
            status="pending",
        )
        .on_conflict_do_nothing(constraint=SIGNAL_UNIQUE_CONSTRAINT)
        .returning(Signal.id)
    ).scalar_one_or_none()
    if inserted_id is None:
        return None
    signal = session.get(Signal, inserted_id)
    if signal is None:
        raise RuntimeError(f"signal {inserted_id} vanished right after its insert")
    record_audit_event(
        session,
        actor=actor,
        entity_type="signal",
        entity_id=signal.id,
        event_type="signal_created",
        payload={
            "strategy_id": str(strategy.id),
            "mode": mode,
            "symbol": symbol,
            "timeframe": timeframe,
            "signal_candle_open_time": signal_candle_open_time.isoformat(),
            "reference_price": str(reference_price),
            "proposed_quantity": str(proposed_quantity),
            "proposed_notional": str(proposed_notional),
            "stop_price": str(stop_price),
            "take_profit_price": _optional_text(take_profit_price),
            "expires_at": expires_at.isoformat(),
        },
    )
    return signal


def open_paper_account(
    session: Session,
    strategy: Strategy,
    *,
    starting_cash: Decimal,
    now: datetime,
    actor: str,
) -> PaperAccount:
    """The strategy's paper account, opened at starting_cash the first time; idempotent.

    An account opened for a strategy that already booked simulated positions takes them
    over: cash = starting_cash + realized PnL of the closed ones - cost (entry notional +
    entry fee) of the open ones, so the stored cash always equals that sum.
    """
    _require_utc("now", now)
    existing = paper_account(session, strategy.id)
    if existing is not None:
        return existing
    if starting_cash <= 0:
        raise PaperTradingError(f"paper starting cash must be positive, got {starting_cash}")
    mode = SHADOW_MODE if strategy.status == SHADOW_MODE else PAPER_MODE
    booked = list(
        session.scalars(
            select(Position).where(
                Position.strategy_id == strategy.id, Position.mode.in_(SIMULATED_MODES)
            )
        )
    )
    cash = starting_cash
    for position in booked:
        if position.status == "closed" and position.realized_pnl is not None:
            cash += position.realized_pnl
        elif position.status == "open":
            cash -= position.quantity * position.average_entry_price + position.fees_total
    inserted_id = session.execute(
        insert(PaperAccount)
        .values(
            id=uuid.uuid4(),
            strategy_id=strategy.id,
            mode=mode,
            starting_cash=starting_cash,
            cash=cash,
            opened_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=[PaperAccount.strategy_id])
        .returning(PaperAccount.id)
    ).scalar_one_or_none()
    account = paper_account(session, strategy.id)
    if account is None:
        raise RuntimeError(
            f"paper account of strategy {strategy.id} vanished right after its insert"
        )
    if inserted_id is None:
        return account
    record_audit_event(
        session,
        actor=actor,
        entity_type="paper_account",
        entity_id=account.id,
        event_type="paper_account_opened",
        payload={
            "strategy_id": str(strategy.id),
            "mode": mode,
            "starting_cash": str(starting_cash),
            "cash": str(cash),
            "positions_taken_over": len(booked),
        },
    )
    return account


def paper_account(
    session: Session, strategy_id: uuid.UUID, *, for_update: bool = False
) -> PaperAccount | None:
    query = select(PaperAccount).where(PaperAccount.strategy_id == strategy_id)
    if for_update:
        query = query.with_for_update()
    return session.scalars(query).one_or_none()


def account_equity(
    session: Session,
    account: PaperAccount,
    mark_price: MarkPriceLookup,
    *,
    fill_candle_open_time: datetime | None = None,
) -> Decimal:
    """Free cash plus the account's open positions, each marked at mark_price(symbol).

    With fill_candle_open_time this is the equity an entry on that candle is sized against
    (docs/execution-contract.md, 4.1-4.2): positions entered on that same candle count at
    the cost they committed, not at their mark, so every entry of one candle is sized
    against one equity snapshot, the account as it stood at the candle's open.
    """
    equity = account.cash
    for position in _open_account_positions(session, account):
        if position.entry_candle_open_time == fill_candle_open_time:
            equity += position.quantity * position.average_entry_price + position.fees_total
        else:
            equity += position.quantity * mark_price(position.symbol)
    return equity


def confirm_signal(
    session: Session,
    signal_id: uuid.UUID,
    *,
    market_price: Decimal,
    mark_price: MarkPriceLookup,
    now: datetime,
    actor: str,
) -> Position | EntrySkipped:
    """Simulated BUY (paper or shadow): a filled market entry order, its fill, an open position.

    The fill is market_price plus the modeled slippage. Who chooses market_price is the one
    difference between the contours:
    - A human BUY (paper) fills at the live ticker of the click: real-world behaviour, kept
      on purpose, since measuring it is what paper is for. The click is only accepted while
      the signal is pending, i.e. inside the fill candle (signal_expires_at), so a human
      fill drifts from the contract's fill (the fill candle's open) by at most one candle.
    - The research executor and the parity replay (tests/test_execution_parity.py) confirm
      every signal at exactly the fill candle's open ("auto-confirm", contract 2.4), which
      is what makes the two paths comparable. Human latency is a deviation to measure,
      never a parameter of the simulation.
    - Shadow strategies are confirmed by the scanner at the ticker right after the signal.

    Sizing (contract 4.1): commitment = spec equity_fraction x account equity at the fill
    candle (account_equity with mark_price for the other open positions); when the
    account's free cash is less than the commitment, nothing is filled and the signal is
    recorded 'skipped_insufficient_cash' (returned as EntrySkipped; the caller commits it).
    The stop and take profit keep the signal's distances (fractions of its reference price)
    re-anchored at the fill, as the executor anchors them at its entry fill. The position's
    entry candle is the fill candle whatever the moment of the click, so its exits are
    evaluated from that candle on. The rows carry the signal's mode; a live signal is refused.
    """
    _require_utc("now", now)
    if market_price <= 0:
        raise PaperTradingError(f"market price must be positive, got {market_price}")
    signal = _get_pending_simulated_signal(session, signal_id, now, action="confirm")
    entry_candle_open_time = fill_candle_open_time(signal.signal_candle_open_time, signal.timeframe)
    if now < entry_candle_open_time:
        raise PaperTradingError(
            f"cannot confirm signal {signal_id} before its fill candle opens at"
            f" {entry_candle_open_time.isoformat()} (now {now.isoformat()})"
        )
    strategy = session.get(Strategy, signal.strategy_id)
    if strategy is None:
        raise LookupError(f"signal {signal_id} references missing strategy {signal.strategy_id}")
    spec = strategy_spec(strategy)
    account = paper_account(session, strategy.id, for_update=True)
    if account is None:
        raise PaperTradingError(
            f"strategy {strategy.id} has no paper account; the scanner opens it before signalling"
        )
    fill_price = slipped_buy_price(market_price)
    equity = account_equity(
        session, account, mark_price, fill_candle_open_time=entry_candle_open_time
    )
    size = paper_entry_size(equity, decimal_from_research_float(spec.equity_fraction), fill_price)
    if account.cash < size.commitment:
        _decide_signal(
            session,
            signal,
            SKIPPED_INSUFFICIENT_CASH,
            now,
            actor,
            {
                "account_id": str(account.id),
                "account_equity": str(equity),
                "commitment": str(size.commitment),
                "free_cash": str(account.cash),
                "market_price": str(market_price),
            },
        )
        return EntrySkipped(signal, equity, size.commitment, account.cash)
    if size.quantity <= 0:
        raise PaperTradingError(
            f"a commitment of {size.commitment} buys no {QUANTITY_STEP} step at {fill_price}"
        )
    stop_fraction = Decimal(1) - signal.stop_price / signal.reference_price
    take_profit_price = (
        None
        if signal.take_profit_price is None
        else fill_price * (signal.take_profit_price / signal.reference_price)
    )
    position = Position(
        id=uuid.uuid4(),
        strategy_id=signal.strategy_id,
        signal_id=signal.id,
        mode=signal.mode,
        symbol=signal.symbol,
        status="open",
        quantity=size.quantity,
        average_entry_price=fill_price,
        stop_price=fill_price * (Decimal(1) - stop_fraction),
        take_profit_price=take_profit_price,
        max_holding_until=max_holding_deadline(
            signal.signal_candle_open_time, signal.timeframe, spec.max_hold_candles
        ),
        entry_candle_open_time=entry_candle_open_time,
        opened_at=now,
        fees_total=size.fee,
    )
    session.add(position)
    session.flush()
    _record_filled_simulated_order(
        session,
        signal_id=signal.id,
        position=position,
        client_order_id=f"paper-{signal.id}",
        purpose="entry",
        side="buy",
        market_price=market_price,
        price=fill_price,
        fee=size.fee,
        now=now,
        actor=actor,
    )
    _change_account_cash(
        session, account, -size.cost, reason="entry", position=position, now=now, actor=actor
    )
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="position_opened",
        payload={
            "signal_id": str(signal.id),
            "mode": position.mode,
            "symbol": position.symbol,
            "quantity": str(size.quantity),
            "market_price": str(market_price),
            "average_entry_price": str(fill_price),
            "stop_price": str(position.stop_price),
            "take_profit_price": _optional_text(position.take_profit_price),
            "entry_candle_open_time": entry_candle_open_time.isoformat(),
            "max_holding_until": position.max_holding_until.isoformat(),
            "fees_total": str(size.fee),
            "account_equity": str(equity),
            "commitment": str(size.commitment),
        },
    )
    _decide_signal(session, signal, "confirmed", now, actor, {"position_id": str(position.id)})
    return position


def skip_signal(session: Session, signal_id: uuid.UUID, *, now: datetime, actor: str) -> Signal:
    """Paper and shadow signals; a live one is skipped by engine.trading.live.skip_live_signal."""
    _require_utc("now", now)
    signal = _get_pending_simulated_signal(session, signal_id, now, action="skip")
    _decide_signal(session, signal, "skipped", now, actor, {})
    return signal


def expire_stale_signals(session: Session, *, now: datetime, actor: str) -> int:
    """Every pending paper or shadow signal with expires_at <= now becomes 'expired'.

    Returns how many. Live signals are left to engine.trading.live, which asks the exchange
    about their entry order before it expires one.
    """
    _require_utc("now", now)
    stale = list(
        session.scalars(
            select(Signal)
            .where(
                Signal.status == "pending",
                Signal.expires_at <= now,
                Signal.mode.in_(SIMULATED_MODES),
            )
            .order_by(Signal.expires_at, Signal.id)
            .with_for_update()
        )
    )
    for signal in stale:
        _decide_signal(
            session, signal, "expired", now, actor, {"expires_at": signal.expires_at.isoformat()}
        )
    return len(stale)


def expire_missed_signal(
    session: Session, signal_id: uuid.UUID, *, now: datetime, actor: str
) -> Signal:
    """Expires a signal no pass saw while its fill candle traded (scanner down).

    It is recorded, not filled: entries are never back-filled (contract 6).
    """
    _require_utc("now", now)
    signal = session.get(Signal, signal_id, with_for_update=True)
    if signal is None:
        raise SignalNotFoundError(f"no signal with id {signal_id}")
    if signal.status != "pending" or now < signal.expires_at:
        raise PaperTradingError(
            f"signal {signal_id} is {signal.status!r} until {signal.expires_at.isoformat()};"
            " only a pending signal past its fill candle was missed"
        )
    _decide_signal(
        session,
        signal,
        "expired",
        now,
        actor,
        {"expires_at": signal.expires_at.isoformat(), "missed_by_scanner": True},
    )
    return signal


def close_position(
    session: Session,
    position_id: uuid.UUID,
    *,
    market_price: Decimal,
    exit_reason: ExitReason,
    exit_candle_open_time: datetime,
    now: datetime,
    actor: str,
) -> Position:
    """Sells the whole position with a filled paper market order and books the result.

    market_price is what the exit executes against before slippage (the stop or take-profit
    level, a candle's open, or the ticker); the fill is that minus the modeled slippage, as
    the executor slips its stop and target fills too. exit_candle_open_time is the candle
    that triggered the exit (for a manual exit, the candle in which it happened): the symbol
    is flat from that candle's close on (contract 3.5), however late the scanner books it.
    realized_pnl = (exit fill - average_entry_price) * quantity - entry fee - exit fee; the
    proceeds (exit fill * quantity - exit fee) return to the strategy's paper account, when
    it has one (an account opened later takes the closed position over from its PnL).
    """
    _require_utc("now", now)
    _require_utc("exit_candle_open_time", exit_candle_open_time)
    if exit_reason not in get_args(ExitReason):
        raise PaperTradingError(f"unknown exit reason {exit_reason!r}")
    if market_price <= 0:
        raise PaperTradingError(f"exit market price must be positive, got {market_price}")
    position = session.get(Position, position_id, with_for_update=True)
    if position is None:
        raise PositionNotFoundError(f"no position with id {position_id}")
    if position.mode not in SIMULATED_MODES:
        raise PaperTradingError(
            f"position {position_id} is {position.mode!r}; only paper and shadow positions"
            " close here"
        )
    if position.status != "open":
        raise PaperTradingError(
            f"position {position_id} is {position.status!r}; only an open position can close"
        )
    exit_price = slipped_sell_price(market_price)
    exit_fee = paper_fee(exit_price, position.quantity)
    _record_filled_simulated_order(
        session,
        signal_id=None,
        position=position,
        client_order_id=f"paper-exit-{position.id}-{exit_reason}",
        purpose=EXIT_ORDER_PURPOSES[exit_reason],
        side="sell",
        market_price=market_price,
        price=exit_price,
        fee=exit_fee,
        now=now,
        actor=actor,
    )
    fees_total = position.fees_total + exit_fee
    realized_pnl = (exit_price - position.average_entry_price) * position.quantity - fees_total
    position.status = "closed"
    position.closed_at = now
    position.exit_candle_open_time = exit_candle_open_time
    position.exit_reason = exit_reason
    position.fees_total = fees_total
    position.realized_pnl = realized_pnl
    account = paper_account(session, position.strategy_id, for_update=True)
    if account is not None:
        _change_account_cash(
            session,
            account,
            exit_price * position.quantity - exit_fee,
            reason="exit",
            position=position,
            now=now,
            actor=actor,
        )
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="position_closed",
        payload={
            "from": "open",
            "to": "closed",
            "exit_reason": exit_reason,
            "exit_candle_open_time": exit_candle_open_time.isoformat(),
            "market_price": str(market_price),
            "exit_price": str(exit_price),
            "fees_total": str(fees_total),
            "realized_pnl": str(realized_pnl),
        },
    )
    return position


def record_account_snapshot(
    session: Session,
    *,
    mode: TradingMode,
    balances: Mapping[str, Mapping[str, Decimal]],
    total_value_usdt: Decimal,
    now: datetime,
) -> AccountSnapshot:
    """balances: {asset: {"free": Decimal, "locked": Decimal}}, stored as decimal strings."""
    _require_utc("now", now)
    snapshot = AccountSnapshot(
        id=uuid.uuid4(),
        mode=mode,
        taken_at=now,
        balances={
            asset: {kind: str(amount) for kind, amount in amounts.items()}
            for asset, amounts in balances.items()
        },
        total_value_usdt=total_value_usdt,
    )
    session.add(snapshot)
    return snapshot


def _get_pending_simulated_signal(
    session: Session, signal_id: uuid.UUID, now: datetime, *, action: str
) -> Signal:
    signal = session.get(Signal, signal_id, with_for_update=True)
    if signal is None:
        raise SignalNotFoundError(f"no signal with id {signal_id}")
    if signal.mode not in SIMULATED_MODES:
        raise PaperTradingError(
            f"signal {signal_id} is {signal.mode!r}; only paper and shadow signals are decided here"
        )
    if signal.status != "pending":
        raise PaperTradingError(
            f"cannot {action} signal {signal_id}: it is already {signal.status!r}"
        )
    if now >= signal.expires_at:
        raise PaperTradingError(
            f"cannot {action} signal {signal_id}: it expired at {signal.expires_at.isoformat()}"
            f" (now {now.isoformat()})"
        )
    return signal


def _decide_signal(
    session: Session,
    signal: Signal,
    new_status: str,
    now: datetime,
    actor: str,
    extra_payload: dict[str, Any],
) -> None:
    signal.status = new_status
    signal.decided_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="signal",
        entity_id=signal.id,
        event_type=f"signal_{new_status}",
        payload={"from": "pending", "to": new_status, **extra_payload},
    )


def _record_filled_simulated_order(
    session: Session,
    *,
    signal_id: uuid.UUID | None,
    position: Position,
    client_order_id: str,
    purpose: str,
    side: str,
    market_price: Decimal,
    price: Decimal,
    fee: Decimal,
    now: datetime,
    actor: str,
) -> Order:
    order = Order(
        id=uuid.uuid4(),
        signal_id=signal_id,
        position_id=position.id,
        mode=position.mode,
        exchange=EXCHANGE,
        client_order_id=client_order_id,
        purpose=purpose,
        type="market",
        side=side,
        requested_quantity=position.quantity,
        requested_price=None,
        status="filled",
        risk_check_result=None,
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    session.flush()
    session.add(
        Fill(
            id=uuid.uuid4(),
            order_id=order.id,
            exchange_trade_id=f"paper-fill-{order.id}",
            price=price,
            quantity=position.quantity,
            fee=fee,
            fee_asset=PAPER_FEE_ASSET,
            executed_at=now,
        )
    )
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=order.id,
        event_type="order_filled",
        payload={
            "mode": position.mode,
            "client_order_id": client_order_id,
            "purpose": purpose,
            "type": "market",
            "side": side,
            "quantity": str(position.quantity),
            "market_price": str(market_price),
            "fill_price": str(price),
            "fee": str(fee),
            "fee_asset": PAPER_FEE_ASSET,
        },
    )
    return order


def _open_account_positions(session: Session, account: PaperAccount) -> list[Position]:
    return list(
        session.scalars(
            select(Position)
            .where(
                Position.strategy_id == account.strategy_id,
                Position.status == "open",
                Position.mode.in_(SIMULATED_MODES),
            )
            .order_by(Position.entry_candle_open_time, Position.id)
        )
    )


def _change_account_cash(
    session: Session,
    account: PaperAccount,
    amount: Decimal,
    *,
    reason: Literal["entry", "exit"],
    position: Position,
    now: datetime,
    actor: str,
) -> None:
    cash_before = account.cash
    account.cash = cash_before + amount
    account.updated_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="paper_account",
        entity_id=account.id,
        event_type="paper_account_cash_changed",
        payload={
            "reason": reason,
            "position_id": str(position.id),
            "amount": str(amount),
            "cash_before": str(cash_before),
            "cash_after": str(account.cash),
        },
    )


def _require_utc(name: str, moment: datetime) -> None:
    offset = moment.utcoffset()
    if offset is None or offset != timedelta(0):
        raise PaperTradingError(f"{name} must be a timezone-aware UTC datetime, got {moment!r}")


def _optional_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)
