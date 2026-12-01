"""Live execution: live signals traded on the one real Binance account via ExchangeAdapter.

Implements the phase 4b design (docs/decisions.md, 2026-11-08) on the contract of
docs/execution-contract.md, with real fills in place of the modeled ones, hardened by fix
waves 1a and 1b of the third independent audit (docs/decisions.md, 2026-11-10).

Entry (confirm_live_signal, the human BUY of a pending live signal): the risk engine
(engine.risk.evaluate_order) judges the order against the live account as measured right
then: free cash from the exchange, open live positions marked at the exchange tickers,
today's live entries and realized PnL from the database. The quantity it judges is
equity_fraction x equity capped at the limits' max_order_notional_usdt (live_entry_quantity),
so a small account trades at the cap instead of being denied. A denial is recorded (signal
'rejected_by_risk', entry order 'rejected_by_risk' carrying the verdict) and nothing is
sent. An allowed order is a market buy; the order, its fills and the position are
recorded from the exchange's answer (real fill price, real fee). A buy that filled only in
part has its remainder canceled and the filled part becomes the position. The exchange-side
stop follows from the ACTUAL fill: a stop-market sell (Binance STOP_LOSS) triggered at fill
x (1 - stop_loss_fraction), rounded down to the symbol's price step, for the position's
quantity, so a gap through the stop sells at the market instead of leaving a limit resting
unfilled. A symbol that refuses the stop-market gets a stop-limit with its limit
FALLBACK_STOP_LIMIT_OFFSET_FRACTION below the stop (stop_market_unsupported is logged); a
market already through the stop price, where no stop can be placed, is sold at once.

The live pass (manage_live_positions, a scanner stage), in this order:
  1. every unresolved order intent is fetched by client order id and recorded from the
     exchange's answer (or resolved 'failed' when the exchange does not know it);
  2. pending live signals past expiry are expired once the exchange confirms no entry
     order of them exists;
  3. account reconciliation per symbol with live positions or intents: any open order
     whose client id is not ours is flagged (live_unknown_order, data only, never
     canceled), and when the account holds less of the base asset than our open positions
     (after our own not-yet-recorded fills), the shortfall was sold outside the engine and
     shrinks or closes the positions (live_externally_reduced);
  4. each open position: its exchange stop filled -> the exit is recorded from that fill;
     else an exit due by the bar rules (contract 3; a mid-candle fill's fill candle judged
     on its post-entry minutes) -> cancel the stop, verify, market sell; else the stop is
     made sure to rest on the exchange for the position's quantity (placed when missing or
     canceled, replaced when its size is wrong). A stop that filled only in part is a
     partial exit, not a halt: the remainder is canceled, the position shrinks by the sold
     part (realized_pnl accrues it) and a stop of the next generation protects the rest.

Order intents (live_order_intents): every order is announced by an intent that COMMITS
before the exchange call and is resolved when its outcome is recorded, so a crash between
a send and its recording is found by the next pass, not at the signal's expiry.

Client order ids (domain rule 8): deterministic, derived from our ids, and within
Binance's limit of 36 characters of [A-Za-z0-9._:/-], so each uuid enters as its 22
character base64url form (compact_id):
  entry  le-{signal id}                 the market buy of a signal
  stop   ls-{position id}               the position's first protective stop;
         ls{n}-{position id}            its n-th replacement (a canceled stop's id is never
                                        reused, so a fetch by id always names one order)
  exit   lx{reason code}-{position id}  the market sell, reason codes EXIT_REASON_CODES
Before ANY order is sent its id is fetched from the exchange; when the exchange already
knows it, the order is reconciled from the exchange's answer instead of being sent again.

Serialization: every public flow here holds the live account lock (a Postgres advisory
lock, engine.db.live.live_account_lock) from before its first row lock to its end, across
its commits. Two confirmations therefore run their risk checks one after the other, and a
pass never reconciles an intent whose send is still in flight.

Safe-fail (domain rule 11): an ExchangeError, or an exchange state this module does not
expect, rolls the step back, sets the live halt with the full context in its audit event,
commits that, and raises LiveHaltSetError. Nothing retries blindly. A halt stops NEW
ENTRIES only: confirm_live_signal, skip_live_signal and estimate_live_equity refuse while
one is in force, but the live pass keeps reconciling, protecting and exiting, and collects
the halts its steps set instead of stopping at the first one.

Transactions: the functions take a plain Session (NOT inside session.begin()) and commit
each step themselves, because exchange calls sit between the steps: what the exchange
confirmed is committed before the next call, and a halt must outlive the rollback of the
step that caused it.

Money and quantities are Decimal throughout; spec fractions (research floats) enter
through str(), as in the scanner.
"""

import base64
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from functools import partial
from typing import Any, Final, Literal

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.live import (
    LIVE_MODE,
    SCANNING_STATUS,
    LiveOrderIntentError,
    active_live_halts,
    live_account_lock,
    live_client_order_ids,
    live_exchange_order_ids,
    live_recorded_trade_ids,
    live_stop_intent_client_order_ids,
    live_stop_orders,
    open_live_position_ids,
    order_by_client_order_id,
    position_for_signal,
    position_has_unresolved_intent,
    record_live_order_intent,
    resolve_live_order_intent,
    set_live_halt,
    stale_pending_live_signal_ids,
    unresolved_live_order_intent_ids,
)
from engine.db.models import (
    AccountSnapshot,
    AuditEvent,
    Fill,
    LiveDeposit,
    LiveOrderIntent,
    Order,
    Position,
    Signal,
    Strategy,
)
from engine.db.trading import latest_hot_candle_close
from engine.exchange.adapter import (
    TERMINAL_ORDER_STATUSES,
    AccountTrade,
    ExchangeAdapter,
    ExchangeError,
    OrderNotOpenError,
    OrderResult,
    OrderStatus,
    OrderTypeUnsupportedError,
    StopWouldTriggerError,
    SymbolFilters,
)
from engine.risk.engine import (
    AccountState,
    Allowed,
    Denied,
    OpenPosition,
    OrderRequest,
    RiskVerdict,
    evaluate_order,
    order_notional,
)
from engine.risk.limits import RiskLimits
from engine.scanner.hotcandles import decimal_from_research_float
from engine.trading.paper import (
    EXIT_ORDER_PURPOSES,
    ExitReason,
    MinuteRangeLookup,
    SignalNotFoundError,
    containing_candle_open_time,
    fill_candle_open_time,
    first_closed_candle_exit,
    max_holding_deadline,
    paper_entry_size,
    slipped_buy_price,
    strategy_spec,
)

logger = structlog.get_logger()

LIVE_EXCHANGE: Final = "binance"
LIVE_QUOTE_ASSET: Final = "USDT"
# Only for a symbol that refuses the stop-market: the fallback stop-limit's limit price
# sits this far below its stop price, room for the sell to fill in a fast fall. A gap
# below the limit can still leave it resting unfilled; the bar rules then market-sell.
FALLBACK_STOP_LIMIT_OFFSET_FRACTION: Final = Decimal("0.02")
EXIT_REASON_CODES: Final[Mapping[ExitReason, str]] = {
    "stop": "s",
    "take_profit": "p",
    "time": "t",
    "strategy_rule": "r",
    "manual": "m",
}
EXIT_REASONS_BY_CODE: Final[Mapping[str, ExitReason]] = {
    code: reason for reason, code in EXIT_REASON_CODES.items()
}
DATABASE_ORDER_STATUSES: Final[Mapping[OrderStatus, str]] = {
    "new": "submitted",
    "partially_filled": "partially_filled",
    "filled": "filled",
    "canceled": "canceled",
    "expired": "canceled",
    "rejected": "failed",
}
STOP_CLIENT_ORDER_ID_PREFIX: Final = "ls"
# orders.type of the protective stop-market (Binance STOP_LOSS); "stop_loss_limit" is the
# fallback where a symbol refuses it.
PRIMARY_STOP_ORDER_TYPE: Final = "stop_loss"
# Stop rows whose order may rest on the exchange, so the exchange is asked about them.
# 'failed' is included: a stop recorded failed after an ambiguous send may still rest.
STOP_STATUSES_TO_FETCH: Final = frozenset({"submitted", "partially_filled", "failed"})
# Deterministic entity ids for open orders on the account that the engine did not place,
# so each one is flagged (and alerted) once.
UNKNOWN_ORDER_NAMESPACE: Final = uuid.UUID("6f1c2b8e-3d4a-4b6f-9e2a-51c0d7a8b4e3")


class LiveTradingError(ValueError):
    """A live action refused for a reason a human can see and fix; no halt is set."""


class LiveHaltedError(LiveTradingError):
    """Refused because a live halt is in force."""


class LiveEntryDeniedError(LiveTradingError):
    """The risk engine denied a live BUY (already recorded); raised by the API layer."""


class LiveHaltSetError(RuntimeError):
    """The action failed at the exchange (or met an unexpected state) and set the halt."""

    def __init__(self, halt_id: uuid.UUID, reason: str) -> None:
        self.halt_id = halt_id
        self.reason = reason
        super().__init__(f"live trading halted ({halt_id}): {reason}")


class UnexpectedExchangeStateError(Exception):
    """The exchange reports a state this module has no safe automatic answer to."""


@dataclass(frozen=True)
class LiveEntryDenied:
    signal_id: uuid.UUID
    rule: str
    reason: str


@dataclass(frozen=True)
class LiveExit:
    reason: ExitReason
    candle_open_time: datetime


@dataclass(frozen=True)
class UnknownLiveOrder:
    """An order resting on the live account that the engine never placed."""

    symbol: str
    exchange_order_id: str
    client_order_id: str
    side: str
    order_type: str
    requested_quantity: Decimal


@dataclass(frozen=True)
class ExternalReduction:
    """Part (or all) of a live position sold outside the engine."""

    position_id: uuid.UUID
    symbol: str
    reduced_quantity: Decimal
    remaining_quantity: Decimal
    average_price: Decimal
    closed: bool


@dataclass(frozen=True)
class IntentReconciliation:
    intents_resolved: int
    entries_reconciled: int
    halts: tuple[LiveHaltSetError, ...]


SettleOutcome = Literal["unchanged", "expired", "reconciled"]
StopProtection = Literal["resting", "closed", "breached"]
StopCancelReason = Literal["engine", "canceled_outside", "reconciled"]


@dataclass(frozen=True)
class LivePassOutcome:
    signals_expired: int
    # Entries recorded from the exchange: by an unresolved intent or by an expired signal.
    entries_reconciled: int
    positions_closed: int
    intents_resolved: int = 0
    unknown_orders: tuple[UnknownLiveOrder, ...] = ()
    external_reductions: tuple[ExternalReduction, ...] = ()
    # Halts the pass's steps set; each step that failed was skipped, the others ran.
    halts: tuple[LiveHaltSetError, ...] = ()


@dataclass(frozen=True)
class _OutsideSalePrice:
    average_price: Decimal
    fee_in_quote: Decimal
    trade_ids: tuple[str, ...]
    ticker_priced_quantity: Decimal
    last_executed_at: datetime | None


def compact_id(identifier: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(identifier.bytes).rstrip(b"=").decode("ascii")


def entry_client_order_id(signal_id: uuid.UUID) -> str:
    return f"le-{compact_id(signal_id)}"


def stop_client_order_id(position_id: uuid.UUID, generation: int = 0) -> str:
    suffix = "" if generation == 0 else str(generation)
    return f"{STOP_CLIENT_ORDER_ID_PREFIX}{suffix}-{compact_id(position_id)}"


def stop_generation(client_order_id: str) -> int:
    prefix = client_order_id.split("-", 1)[0]
    digits = prefix.removeprefix(STOP_CLIENT_ORDER_ID_PREFIX)
    if not prefix.startswith(STOP_CLIENT_ORDER_ID_PREFIX) or not (digits == "" or digits.isdigit()):
        raise UnexpectedExchangeStateError(f"{client_order_id!r} is not a stop client order id")
    return 0 if digits == "" else int(digits)


def exit_client_order_id(position_id: uuid.UUID, reason: ExitReason) -> str:
    return f"lx{EXIT_REASON_CODES[reason]}-{compact_id(position_id)}"


def exit_reason_of(client_order_id: str) -> ExitReason:
    code = client_order_id.split("-", 1)[0].removeprefix("lx")
    reason = EXIT_REASONS_BY_CODE.get(code)
    if reason is None:
        raise UnexpectedExchangeStateError(f"{client_order_id!r} is not an exit client order id")
    return reason


def align_down(amount: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise UnexpectedExchangeStateError(f"exchange step {step} is not positive")
    return (amount / step).to_integral_value(rounding=ROUND_DOWN) * step


def protective_stop_price(
    fill_price: Decimal, stop_loss_fraction: Decimal, price_step: Decimal
) -> Decimal:
    """The exchange stop's trigger for an entry fill, on the price step."""
    return align_down(fill_price * (Decimal(1) - stop_loss_fraction), price_step)


def fallback_stop_limit_price(stop_price: Decimal, price_step: Decimal) -> Decimal:
    """The limit of the stop-limit used where the stop-market is refused: 2% below the
    trigger, rounded down to the price step."""
    return align_down(stop_price * (Decimal(1) - FALLBACK_STOP_LIMIT_OFFSET_FRACTION), price_step)


def live_entry_quantity(
    account_equity: Decimal,
    equity_fraction: Decimal,
    reference_price: Decimal,
    quantity_step: Decimal,
    max_order_notional: Decimal,
) -> Decimal:
    """Paper's EntrySize (fill = reference + modeled slippage, entry fee included) on the
    real account equity, capped so quantity x reference_price stays within the risk
    limits' max_order_notional_usdt, rounded down to the exchange's quantity step.

    The cap only ever lowers the fraction size (fix wave 1b): a $300 account at 0.2 buys
    $50 under a $50 cap instead of proposing $60 for the risk engine to deny. The risk
    engine's own notional rule stays the backstop.
    """
    proposal = paper_entry_size(account_equity, equity_fraction, slipped_buy_price(reference_price))
    capped = min(proposal.quantity, max_order_notional / reference_price)
    return align_down(capped, quantity_step)


def live_account_state(
    session: Session, adapter: ExchangeAdapter, *, quote_asset: str, now: datetime
) -> AccountState:
    """The real account right now, for the risk engine.

    equity = free quote cash + the open live positions marked at the exchange tickers;
    other assets on the account are not counted. peak_equity is the highest of that and
    the deposit-adjusted live account snapshots (deposit_adjusted_peak_equity). Today is the
    current UTC day.
    """
    free_cash = adapter.free_balance(quote_asset)
    tickers: dict[str, Decimal] = {}
    open_positions: list[OpenPosition] = []
    for position_id in open_live_position_ids(session):
        position = session.get_one(Position, position_id)
        if position.symbol not in tickers:
            tickers[position.symbol] = adapter.ticker_price(position.symbol)
        open_positions.append(
            OpenPosition(
                strategy_id=position.strategy_id,
                symbol=position.symbol,
                quantity=position.quantity,
                marked_value=position.quantity * tickers[position.symbol],
            )
        )
    equity = free_cash + sum((position.marked_value for position in open_positions), Decimal(0))
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    realized_pnl_today = Decimal(
        session.scalar(
            select(func.coalesce(func.sum(Position.realized_pnl), 0)).where(
                Position.mode == LIVE_MODE,
                Position.status == "closed",
                Position.closed_at >= day_start,
            )
        )
        or 0
    )
    entries_today = (
        session.scalar(
            select(func.count()).where(Position.mode == LIVE_MODE, Position.opened_at >= day_start)
        )
        or 0
    )
    peak_snapshot = deposit_adjusted_peak_equity(session)
    return AccountState(
        free_cash=free_cash,
        equity=equity,
        peak_equity=equity if peak_snapshot is None else max(equity, peak_snapshot),
        realized_pnl_today=realized_pnl_today,
        entries_today=entries_today,
        open_positions=tuple(open_positions),
        seen_idempotency_keys=frozenset(
            session.scalars(select(Order.client_order_id).where(Order.mode == LIVE_MODE))
        ),
    )


def deposit_adjusted_peak_equity(session: Session) -> Decimal | None:
    """The highest recorded live equity, each snapshot restated as if every deposit (or
    withdrawal) recorded after it had already been made (fix wave 2): a deposit after a
    loss cannot hide the drawdown, and a withdrawal never reads as one. None without any
    live snapshot."""
    deposits_after_snapshot = (
        select(func.coalesce(func.sum(LiveDeposit.amount), 0))
        .where(LiveDeposit.recorded_at > AccountSnapshot.taken_at)
        .scalar_subquery()
    )
    restated = (
        select((AccountSnapshot.total_value_usdt + deposits_after_snapshot).label("equity"))
        .where(AccountSnapshot.mode == LIVE_MODE)
        .subquery()
    )
    peak: Decimal | None = session.scalar(select(func.max(restated.c.equity)))
    return peak


def record_live_equity_snapshot(
    session: Session, adapter: ExchangeAdapter, *, now: datetime
) -> AccountSnapshot:
    """The live account's equity as live_account_state measures it, appended to
    account_snapshots (mode live): the dashboard's live curve and the peak the drawdown rule
    reads. Monitoring only, so the caller decides what an exchange failure means; nothing
    here sets a halt. Runs under the live account lock, so a BUY in flight cannot be
    counted half (cash spent, position not yet recorded)."""
    _require_utc("now", now)
    with live_account_lock(session):
        state = live_account_state(session, adapter, quote_asset=LIVE_QUOTE_ASSET, now=now)
        snapshot = AccountSnapshot(
            id=uuid.uuid4(),
            mode=LIVE_MODE,
            taken_at=now,
            balances={LIVE_QUOTE_ASSET: {"free": str(state.free_cash), "locked": "0"}},
            total_value_usdt=state.equity,
        )
        session.add(snapshot)
        session.commit()
    return snapshot


def estimate_live_equity(
    session: Session, adapter: ExchangeAdapter, *, now: datetime, actor: str
) -> Decimal:
    """The live account equity a live signal's proposed quantity is drafted against."""
    _require_utc("now", now)
    _refuse_while_halted(session)
    with _halting_on_failure(session, now=now, actor=actor, context={"stage": "equity_estimate"}):
        state = live_account_state(session, adapter, quote_asset=LIVE_QUOTE_ASSET, now=now)
    session.rollback()
    return state.equity


def confirm_live_signal(
    session: Session,
    adapter: ExchangeAdapter,
    signal_id: uuid.UUID,
    *,
    now: datetime,
    actor: str,
    limits: RiskLimits,
) -> Position | LiveEntryDenied:
    """The human BUY of a live signal: risk check, market buy, record, exchange stop.

    Idempotent: a signal that already has its position returns it untouched, and a
    pending signal whose entry order the exchange already knows (a crash after the send)
    is reconciled from the exchange, never bought again. Unresolved intents are reconciled
    first, so a crashed earlier entry counts in this one's risk check. A failure after the
    buy leaves the position recorded and the halt set (LiveHaltSetError); an entry without
    a resting stop is recorded as unprotected (failed stop order + audit event) and the
    next live pass places its stop.
    """
    _require_utc("now", now)
    with live_account_lock(session):
        _raise_first(_reconcile_unresolved_intents(session, adapter, now=now, actor=actor).halts)
        signal = _locked_live_signal(session, signal_id)
        existing = position_for_signal(session, signal.id)
        if existing is not None:
            session.commit()
            return existing
        _refuse_while_halted(session)
        outcome = _enter_live_signal(session, adapter, signal, now=now, actor=actor, limits=limits)
        if isinstance(outcome, LiveEntryDenied):
            return outcome
        _protect_position(session, adapter, outcome.id, now=now, actor=actor)
        return outcome


def skip_live_signal(
    session: Session, adapter: ExchangeAdapter, signal_id: uuid.UUID, *, now: datetime, actor: str
) -> Signal | Position:
    """The human SKIP of a live signal, after making sure no entry order of it exists.

    If one does (a confirm crashed after its send), the signal is reconciled as
    confirmed instead and its position returned: a skip must not hide a real position.
    """
    _require_utc("now", now)
    with live_account_lock(session):
        _raise_first(_reconcile_unresolved_intents(session, adapter, now=now, actor=actor).halts)
        signal = _locked_live_signal(session, signal_id)
        existing = position_for_signal(session, signal.id)
        if existing is not None:
            session.commit()
            return existing
        _refuse_while_halted(session)
        client_order_id = entry_client_order_id(signal.id)
        context = {"stage": "skip", "signal_id": str(signal.id), "client_order_id": client_order_id}
        with _halting_on_failure(session, now=now, actor=actor, context=context):
            _require_actionable(signal, now, action="skip", require_fill_candle=False)
            known = adapter.fetch_order(signal.symbol, client_order_id)
            if known is None:
                _set_signal_status(session, signal, "skipped", now, actor, {})
                session.commit()
                return signal
            position = _record_known_entry(session, adapter, signal, known, now=now, actor=actor)
            session.commit()
        _protect_position(session, adapter, position.id, now=now, actor=actor)
        return position


def reconcile_live_order_intents(
    session: Session, adapter: ExchangeAdapter, *, now: datetime, actor: str
) -> IntentReconciliation:
    """Every unresolved order intent, fetched by client order id and recorded (`engine
    live status` runs this); halts it sets are returned, not raised."""
    _require_utc("now", now)
    with live_account_lock(session):
        return _reconcile_unresolved_intents(session, adapter, now=now, actor=actor)


def manage_live_positions(
    session: Session,
    adapter: ExchangeAdapter,
    *,
    now: datetime,
    actor: str,
    minute_range: MinuteRangeLookup | None = None,
) -> LivePassOutcome:
    """The scanner's live stage (module docstring, steps 1-4); runs while halted too.

    A step that fails sets its halt and is skipped; the remaining steps still run, so one
    position's failure never leaves another one unprotected. The halts are returned.
    minute_range supplies the post-entry minutes a mid-candle fill's fill candle is judged
    on (engine.trading.paper.fill_candle_prices); without it that candle is judged whole.
    """
    _require_utc("now", now)
    halts: list[LiveHaltSetError] = []
    with live_account_lock(session):
        reconciliation = _reconcile_unresolved_intents(session, adapter, now=now, actor=actor)
        halts.extend(reconciliation.halts)
        expired = reconciled = 0
        for signal_id in stale_pending_live_signal_ids(session, now):
            settled = _collecting(
                halts,
                partial(
                    _settle_stale_live_signal, session, adapter, signal_id, now=now, actor=actor
                ),
            )
            if settled == "expired":
                expired += 1
            elif settled == "reconciled":
                reconciled += 1
        unknown_orders: list[UnknownLiveOrder] = []
        reductions: list[ExternalReduction] = []
        for symbol in _symbols_in_play(session):
            found = _collecting(
                halts,
                partial(_reconcile_account_symbol, session, adapter, symbol, now=now, actor=actor),
            )
            if found is not None:
                unknown_orders.extend(found[0])
                reductions.extend(found[1])
        closed = 0
        for position_id in open_live_position_ids(session):
            if _collecting(
                halts,
                partial(
                    _manage_live_position,
                    session,
                    adapter,
                    position_id,
                    now=now,
                    actor=actor,
                    minute_range=minute_range,
                ),
            ):
                closed += 1
        session.commit()
    return LivePassOutcome(
        signals_expired=expired,
        entries_reconciled=reconciliation.entries_reconciled + reconciled,
        positions_closed=closed,
        intents_resolved=reconciliation.intents_resolved,
        unknown_orders=tuple(unknown_orders),
        external_reductions=tuple(reductions),
        halts=tuple(halts),
    )


def _collecting[Result](halts: list[LiveHaltSetError], step: Callable[[], Result]) -> Result | None:
    try:
        return step()
    except LiveHaltSetError as error:
        halts.append(error)
        return None


def _raise_first(halts: tuple[LiveHaltSetError, ...]) -> None:
    if halts:
        raise halts[0]


def _enter_live_signal(
    session: Session,
    adapter: ExchangeAdapter,
    signal: Signal,
    *,
    now: datetime,
    actor: str,
    limits: RiskLimits,
) -> Position | LiveEntryDenied:
    client_order_id = entry_client_order_id(signal.id)
    signal_id = signal.id
    context = {
        "stage": "entry",
        "signal_id": str(signal_id),
        "symbol": signal.symbol,
        "client_order_id": client_order_id,
    }
    with _halting_on_failure(session, now=now, actor=actor, context=context):
        known = adapter.fetch_order(signal.symbol, client_order_id)
        if known is not None:
            position = _record_known_entry(session, adapter, signal, known, now=now, actor=actor)
            session.commit()
        else:
            _require_actionable(signal, now, action="confirm")
            strategy = session.get_one(Strategy, signal.strategy_id)
            verdict, request, state = _risk_check(session, adapter, signal, strategy, limits, now)
            risk_record = _risk_check_record(verdict, request, state, limits)
            if isinstance(verdict, Denied):
                _record_risk_denial(session, signal, request, risk_record, verdict, now, actor)
                session.commit()
                logger.warning(
                    "live_entry_denied",
                    signal_id=str(signal_id),
                    rule=verdict.rule,
                    reason=verdict.reason,
                )
                return LiveEntryDenied(signal_id, verdict.rule, verdict.reason)
            _announce_order(
                session,
                client_order_id=client_order_id,
                kind="entry",
                symbol=signal.symbol,
                requested_quantity=request.quantity,
                now=now,
                actor=actor,
                signal_id=signal_id,
            )
            session.commit()
            result = adapter.place_market_buy(signal.symbol, request.quantity, client_order_id)
            result = _without_open_remainder(adapter, signal.symbol, result)
            signal = _locked_live_signal(session, signal_id)
            position = _record_entry(
                session,
                adapter,
                signal,
                result,
                now=now,
                actor=actor,
                reconciled=False,
                risk_check_result=risk_record,
                reference_price=request.reference_price,
            )
            resolve_live_order_intent(
                session,
                client_order_id,
                _entry_outcome(result, reconciled=False),
                now=now,
                actor=actor,
                details={"position_id": str(position.id)},
            )
            session.commit()
    logger.info(
        "live_entry_filled",
        signal_id=str(signal_id),
        position_id=str(position.id),
        quantity=str(position.quantity),
        average_entry_price=str(position.average_entry_price),
    )
    return position


def _record_known_entry(
    session: Session,
    adapter: ExchangeAdapter,
    signal: Signal,
    known: OrderResult,
    *,
    now: datetime,
    actor: str,
) -> Position:
    """An entry order the exchange knows but the database does not: recorded from it."""
    settled = _without_open_remainder(adapter, signal.symbol, known)
    position = _record_entry(
        session, adapter, signal, settled, now=now, actor=actor, reconciled=True
    )
    resolve_live_order_intent(
        session,
        settled.client_order_id,
        _entry_outcome(settled, reconciled=True),
        now=now,
        actor=actor,
        details={"position_id": str(position.id)},
    )
    return position


def _entry_outcome(result: OrderResult, *, reconciled: bool) -> str:
    if result.filled_quantity < result.requested_quantity:
        return "partially_filled"
    return "reconciled" if reconciled else "recorded"


def _without_open_remainder(
    adapter: ExchangeAdapter, symbol: str, result: OrderResult
) -> OrderResult:
    """An entry still open on the exchange (partly filled) has its remainder canceled;
    the order's final state is returned."""
    if result.status in TERMINAL_ORDER_STATUSES:
        return result
    try:
        adapter.cancel_order(symbol, result.client_order_id)
    except OrderNotOpenError as error:
        logger.warning(
            "live_entry_remainder_cancel_refused",
            client_order_id=result.client_order_id,
            error=error.message,
        )
    final = adapter.fetch_order(symbol, result.client_order_id)
    if final is None or final.status not in TERMINAL_ORDER_STATUSES:
        raise UnexpectedExchangeStateError(
            f"entry order {result.client_order_id} is still"
            f" {'unknown' if final is None else repr(final.status)} after canceling its remainder"
        )
    logger.warning(
        "live_entry_remainder_canceled",
        client_order_id=result.client_order_id,
        filled_quantity=str(final.filled_quantity),
        requested_quantity=str(final.requested_quantity),
    )
    return final


def _reconcile_unresolved_intents(
    session: Session, adapter: ExchangeAdapter, *, now: datetime, actor: str
) -> IntentReconciliation:
    halts: list[LiveHaltSetError] = []
    resolved = entries = 0
    for intent_id in unresolved_live_order_intent_ids(session):
        found = _collecting(
            halts, partial(_reconcile_intent, session, adapter, intent_id, now=now, actor=actor)
        )
        if found is None:
            continue
        kind, entered_position_id = found
        resolved += 1
        if kind == "entry":
            entries += 1
        if entered_position_id is not None:
            _collecting(
                halts,
                partial(
                    _protect_position, session, adapter, entered_position_id, now=now, actor=actor
                ),
            )
    session.commit()
    return IntentReconciliation(resolved, entries, tuple(halts))


def _reconcile_intent(
    session: Session, adapter: ExchangeAdapter, intent_id: uuid.UUID, *, now: datetime, actor: str
) -> tuple[str, uuid.UUID | None] | None:
    """(the intent's kind, or 'failed' when the exchange does not know its order; the
    position an entry intent opened, still to protect), None when nothing was to do."""
    intent = session.get(LiveOrderIntent, intent_id, with_for_update=True, populate_existing=True)
    if intent is None or intent.resolved_at is not None:
        session.commit()
        return None
    client_order_id, kind, symbol = intent.client_order_id, intent.kind, intent.symbol
    signal_id, position_id = intent.signal_id, intent.position_id
    context = {
        "stage": "reconcile_intent",
        "kind": kind,
        "symbol": symbol,
        "client_order_id": client_order_id,
    }
    entered: Position | None = None
    with _halting_on_failure(session, now=now, actor=actor, context=context):
        remote = adapter.fetch_order(symbol, client_order_id)
        if remote is None:
            resolve_live_order_intent(
                session,
                client_order_id,
                "failed",
                now=now,
                actor=actor,
                details={"exchange_knows_order": False},
            )
            session.commit()
            logger.warning("live_intent_never_placed", client_order_id=client_order_id, kind=kind)
            return "failed", None
        if kind == "entry":
            if signal_id is None:
                raise UnexpectedExchangeStateError(f"entry intent {client_order_id} has no signal")
            signal = _locked_live_signal(session, signal_id)
            existing = position_for_signal(session, signal.id)
            if existing is None:
                entered = _record_known_entry(
                    session, adapter, signal, remote, now=now, actor=actor
                )
            else:
                resolve_live_order_intent(
                    session, client_order_id, "reconciled", now=now, actor=actor
                )
        elif kind == "stop":
            if position_id is None:
                raise UnexpectedExchangeStateError(f"stop intent {client_order_id} has no position")
            _record_known_stop(session, adapter, position_id, remote, now=now, actor=actor)
            resolve_live_order_intent(session, client_order_id, "reconciled", now=now, actor=actor)
        else:
            if position_id is None:
                raise UnexpectedExchangeStateError(f"exit intent {client_order_id} has no position")
            _record_known_exit(session, adapter, position_id, remote, now=now, actor=actor)
            resolve_live_order_intent(session, client_order_id, "reconciled", now=now, actor=actor)
        session.commit()
    logger.warning("live_intent_reconciled", client_order_id=client_order_id, kind=kind)
    return kind, None if entered is None else entered.id


def _record_known_stop(
    session: Session,
    adapter: ExchangeAdapter,
    position_id: uuid.UUID,
    remote: OrderResult,
    *,
    now: datetime,
    actor: str,
) -> None:
    position = session.get(Position, position_id, with_for_update=True, populate_existing=True)
    if position is None:
        raise UnexpectedExchangeStateError(f"stop {remote.client_order_id} names no position")
    stop_row = order_by_client_order_id(session, remote.client_order_id, for_update=True)
    if position.status != "open":
        if remote.status not in TERMINAL_ORDER_STATUSES:
            raise UnexpectedExchangeStateError(
                f"stop order {remote.client_order_id} rests on the exchange ({remote.status!r})"
                f" for position {position.id}, which is {position.status!r}"
            )
        return
    if remote.status in ("new", "partially_filled"):
        # A part-filled stop still resting is recorded as resting; the position step of the
        # pass cancels its remainder and books the filled part.
        _record_resting_stop(session, position, stop_row, remote, now, actor, reconciled=True)
    elif remote.status == "filled":
        _record_stop_exit(session, adapter, position, stop_row, remote, now, actor)
    elif remote.status in ("canceled", "expired"):
        _record_ended_stop(session, adapter, position, stop_row, remote, now, actor, "reconciled")
    else:
        raise UnexpectedExchangeStateError(
            f"stop order {remote.client_order_id} is {remote.status!r} with"
            f" {remote.filled_quantity} of {position.quantity} filled"
        )


def _record_known_exit(
    session: Session,
    adapter: ExchangeAdapter,
    position_id: uuid.UUID,
    remote: OrderResult,
    *,
    now: datetime,
    actor: str,
) -> None:
    position = _locked_open_live_position(session, position_id)
    if position is None:
        raise UnexpectedExchangeStateError(
            f"exit order {remote.client_order_id} reached the exchange but position"
            f" {position_id} is not open"
        )
    timeframe = _position_timeframe(session, position)
    exit_candle_open_time = max(
        containing_candle_open_time(remote.timestamp, timeframe), position.entry_candle_open_time
    )
    due_exit = LiveExit(exit_reason_of(remote.client_order_id), exit_candle_open_time)
    _record_market_exit(session, adapter, position, remote, due_exit, now, actor)


def _settle_stale_live_signal(
    session: Session, adapter: ExchangeAdapter, signal_id: uuid.UUID, *, now: datetime, actor: str
) -> SettleOutcome:
    signal = session.get(Signal, signal_id, with_for_update=True, populate_existing=True)
    if signal is None or signal.status != "pending":
        session.commit()
        return "unchanged"
    client_order_id = entry_client_order_id(signal.id)
    context = {
        "stage": "settle_expired_signal",
        "signal_id": str(signal.id),
        "client_order_id": client_order_id,
    }
    with _halting_on_failure(session, now=now, actor=actor, context=context):
        known = adapter.fetch_order(signal.symbol, client_order_id)
        if known is None:
            _set_signal_status(
                session,
                signal,
                "expired",
                now,
                actor,
                {"expires_at": signal.expires_at.isoformat(), "entry_order_on_exchange": False},
            )
            session.commit()
            return "expired"
        position = _record_known_entry(session, adapter, signal, known, now=now, actor=actor)
        session.commit()
    logger.warning("live_entry_reconciled", signal_id=str(signal_id), position_id=str(position.id))
    # The position's stop is placed by this pass's position step, which comes later.
    return "reconciled"


def _symbols_in_play(session: Session) -> list[str]:
    position_symbols = session.scalars(
        select(Position.symbol).where(Position.mode == LIVE_MODE, Position.status == "open")
    )
    intent_symbols = session.scalars(
        select(LiveOrderIntent.symbol).where(LiveOrderIntent.resolved_at.is_(None))
    )
    symbols = sorted(set(position_symbols) | set(intent_symbols))
    session.commit()
    return symbols


def _reconcile_account_symbol(
    session: Session, adapter: ExchangeAdapter, symbol: str, *, now: datetime, actor: str
) -> tuple[list[UnknownLiveOrder], list[ExternalReduction]]:
    context = {"stage": "account_reconciliation", "symbol": symbol}
    with _halting_on_failure(session, now=now, actor=actor, context=context):
        unknown = _flag_unknown_open_orders(session, adapter, symbol, now=now, actor=actor)
        reductions = _record_outside_sales(session, adapter, symbol, now=now, actor=actor)
        session.commit()
    return unknown, reductions


def _flag_unknown_open_orders(
    session: Session, adapter: ExchangeAdapter, symbol: str, *, now: datetime, actor: str
) -> list[UnknownLiveOrder]:
    """Data, not action: an order the engine did not place is recorded and alerted once,
    never canceled (it may be the user's deliberate manual order)."""
    ours = live_client_order_ids(session)
    flagged: list[UnknownLiveOrder] = []
    for order in adapter.list_open_orders(symbol):
        if order.client_order_id in ours:
            continue
        entity_id = uuid.uuid5(
            UNKNOWN_ORDER_NAMESPACE, f"{LIVE_EXCHANGE}:{symbol}:{order.exchange_order_id}"
        )
        already_flagged = session.scalar(
            select(AuditEvent.id)
            .where(AuditEvent.entity_id == entity_id, AuditEvent.event_type == "live_unknown_order")
            .limit(1)
        )
        if already_flagged is not None:
            continue
        record_audit_event(
            session,
            actor=actor,
            entity_type="exchange_order",
            entity_id=entity_id,
            event_type="live_unknown_order",
            payload={
                "exchange": LIVE_EXCHANGE,
                "symbol": symbol,
                "exchange_order_id": order.exchange_order_id,
                "client_order_id": order.client_order_id,
                "side": order.side,
                "type": order.order_type,
                "status": order.status,
                "requested_quantity": str(order.requested_quantity),
                "filled_quantity": str(order.filled_quantity),
                "limit_price": None if order.limit_price is None else str(order.limit_price),
                "stop_price": None if order.stop_price is None else str(order.stop_price),
                "created_at": order.created_at.isoformat(),
                "seen_at": now.isoformat(),
            },
        )
        logger.warning(
            "live_unknown_order",
            symbol=symbol,
            exchange_order_id=order.exchange_order_id,
            client_order_id=order.client_order_id,
            side=order.side,
        )
        flagged.append(
            UnknownLiveOrder(
                symbol=symbol,
                exchange_order_id=order.exchange_order_id,
                client_order_id=order.client_order_id,
                side=order.side,
                order_type=order.order_type,
                requested_quantity=order.requested_quantity,
            )
        )
    return flagged


def _record_outside_sales(
    session: Session, adapter: ExchangeAdapter, symbol: str, *, now: datetime, actor: str
) -> list[ExternalReduction]:
    """Shrinks (oldest first) or closes the open positions of symbol by what was sold
    outside the engine.

    The account's base-asset balance (free + locked) is the test: it may hold more than our
    positions (dust, the user's own coins) but never less, unless something else sold.
    Our own fills not yet recorded (a stop that filled since the last pass) are subtracted
    from the shortfall first. The rest is priced at the outside sells in the trade history,
    newest first; a remainder no trade explains (a transfer, a convert) is priced at the
    ticker and flagged in the audit event.
    """
    positions = [
        position
        for position_id in open_live_position_ids(session)
        if (position := _locked_open_live_position(session, position_id)) is not None
        and position.symbol == symbol
    ]
    if not positions:
        return []
    filters = adapter.symbol_filters(symbol)
    holding = adapter.asset_balance(filters.base_asset).total
    recorded_quantity = sum((position.quantity for position in positions), Decimal(0))
    if holding >= recorded_quantity:
        return []
    trades = adapter.list_my_trades(symbol, min(position.opened_at for position in positions))
    our_orders = live_exchange_order_ids(session, symbol)
    recorded_trade_ids = live_recorded_trade_ids(session, symbol)
    our_unrecorded_sold = sum(
        (
            trade.quantity
            for trade in trades
            if trade.side == "sell"
            and trade.exchange_order_id in our_orders
            and trade.trade_id not in recorded_trade_ids
        ),
        Decimal(0),
    )
    sold_outside = recorded_quantity - holding - our_unrecorded_sold
    if sold_outside <= 0:
        return []
    outside_sells = [
        trade
        for trade in trades
        if trade.side == "sell" and trade.exchange_order_id not in our_orders
    ]
    price = _price_outside_sale(adapter, filters, outside_sells, sold_outside)
    reductions: list[ExternalReduction] = []
    left = sold_outside
    for position in positions:
        if left <= 0:
            break
        cut = min(position.quantity, left)
        left -= cut
        reductions.append(
            _reduce_position_externally(
                session,
                adapter,
                position,
                cut,
                price,
                fee_share=price.fee_in_quote * cut / sold_outside,
                filters=filters,
                holding=holding,
                now=now,
                actor=actor,
            )
        )
    return reductions


def _price_outside_sale(
    adapter: ExchangeAdapter,
    filters: SymbolFilters,
    outside_sells: list[AccountTrade],
    quantity: Decimal,
) -> _OutsideSalePrice:
    left = quantity
    value = fee = Decimal(0)
    trade_ids: list[str] = []
    last_executed_at: datetime | None = None
    for trade in reversed(outside_sells):
        if left <= 0:
            break
        used = min(trade.quantity, left)
        value += used * trade.price
        fee += _fee_in_quote(
            adapter,
            filters,
            trade.fee_amount * used / trade.quantity,
            trade.fee_asset,
            trade.price,
        )
        trade_ids.append(trade.trade_id)
        if last_executed_at is None or trade.executed_at > last_executed_at:
            last_executed_at = trade.executed_at
        left -= used
    if left > 0:
        value += left * adapter.ticker_price(filters.symbol)
    return _OutsideSalePrice(
        average_price=value / quantity,
        fee_in_quote=fee,
        trade_ids=tuple(trade_ids),
        ticker_priced_quantity=max(left, Decimal(0)),
        last_executed_at=last_executed_at,
    )


def _reduce_position_externally(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    cut: Decimal,
    price: _OutsideSalePrice,
    *,
    fee_share: Decimal,
    filters: SymbolFilters,
    holding: Decimal,
    now: datetime,
    actor: str,
) -> ExternalReduction:
    """The remainder is rounded down to the quantity step (the rest is unsellable dust,
    booked at the same price). realized_pnl accumulates while the position stays open."""
    quantity_before = position.quantity
    remaining = align_down(quantity_before - cut, filters.quantity_step)
    reduced = quantity_before - remaining
    realized_so_far = (
        position.realized_pnl if position.realized_pnl is not None else -position.fees_total
    )
    position.realized_pnl = (
        realized_so_far + (price.average_price - position.average_entry_price) * reduced - fee_share
    )
    position.fees_total += fee_share
    position.quantity = remaining
    closed = remaining == 0
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="live_externally_reduced",
        payload={
            "mode": LIVE_MODE,
            "symbol": position.symbol,
            "quantity_before": str(quantity_before),
            "sold_outside_quantity": str(cut),
            "reduced_quantity": str(reduced),
            "remaining_quantity": str(remaining),
            "account_holding": str(holding),
            "average_price": str(price.average_price),
            "fee_in_quote": str(fee_share),
            "trade_ids": list(price.trade_ids),
            "ticker_priced_quantity": str(price.ticker_priced_quantity),
            "realized_pnl": str(position.realized_pnl),
            "closed": closed,
        },
    )
    if closed:
        filled_stop = _take_down_protective_stop(session, adapter, position, now, actor)
        if filled_stop is not None:
            raise UnexpectedExchangeStateError(
                f"position {position.id} was sold outside the engine while its stop"
                f" {filled_stop.client_order_id} also filled"
            )
        timeframe = _position_timeframe(session, position)
        exit_candle_open_time = max(
            containing_candle_open_time(price.last_executed_at or now, timeframe),
            position.entry_candle_open_time,
        )
        position.status = "closed"
        position.closed_at = now
        position.exit_reason = "manual"
        position.exit_candle_open_time = exit_candle_open_time
        record_audit_event(
            session,
            actor=actor,
            entity_type="position",
            entity_id=position.id,
            event_type="position_closed",
            payload={
                "from": "open",
                "to": "closed",
                "mode": LIVE_MODE,
                "exit_reason": "manual",
                "exit_candle_open_time": exit_candle_open_time.isoformat(),
                "exit_price": str(price.average_price),
                "fees_total": str(position.fees_total),
                "realized_pnl": str(position.realized_pnl),
                "sold_outside_the_engine": True,
            },
        )
    logger.warning(
        "live_externally_reduced",
        position_id=str(position.id),
        symbol=position.symbol,
        reduced_quantity=str(reduced),
        remaining_quantity=str(remaining),
        closed=closed,
    )
    return ExternalReduction(
        position_id=position.id,
        symbol=position.symbol,
        reduced_quantity=reduced,
        remaining_quantity=remaining,
        average_price=price.average_price,
        closed=closed,
    )


def _protect_position(
    session: Session, adapter: ExchangeAdapter, position_id: uuid.UUID, *, now: datetime, actor: str
) -> None:
    """Right after an entry is recorded: its stop, without looking at the bar rules yet (a
    market already through the stop price is still sold at once, _ensure_resting_stop)."""
    _manage_live_position(session, adapter, position_id, now=now, actor=actor, consider_exits=False)


def _manage_live_position(
    session: Session,
    adapter: ExchangeAdapter,
    position_id: uuid.UUID,
    *,
    now: datetime,
    actor: str,
    consider_exits: bool = True,
    minute_range: MinuteRangeLookup | None = None,
) -> bool:
    """True when the position closed (its stop filled, or a due exit sold it)."""
    position = _locked_open_live_position(session, position_id)
    if position is None:
        session.commit()
        return False
    if position_has_unresolved_intent(session, position.id):
        # Its reconciliation failed this pass (and set a halt); acting on a position whose
        # last order is unknown could duplicate that order.
        logger.warning("live_position_skipped_unresolved_intent", position_id=str(position.id))
        session.commit()
        return False
    due_exit = _live_exit_decision(session, position, now, minute_range) if consider_exits else None
    attempted_stops: list[str] = []
    context: dict[str, Any] = {
        "stage": "manage_position" if consider_exits else "protect",
        "position_id": str(position.id),
        "symbol": position.symbol,
    }

    def record_if_unprotected(failed_session: Session, error_context: dict[str, Any]) -> None:
        stop_row = _current_stop_order(failed_session, position_id)
        if attempted_stops:
            _record_unprotected_position(
                failed_session, position_id, attempted_stops[-1], error_context, now, actor
            )
        elif stop_row is None or stop_row.status in ("failed", "canceled"):
            _record_unprotected_position(
                failed_session,
                position_id,
                None if stop_row is None else stop_row.client_order_id,
                error_context,
                now,
                actor,
            )

    with _halting_on_failure(
        session, now=now, actor=actor, context=context, on_failure=record_if_unprotected
    ):
        stop_row = _current_stop_order(session, position.id, for_update=True)
        context["client_order_id"] = None if stop_row is None else stop_row.client_order_id
        remote_stop = (
            adapter.fetch_order(position.symbol, stop_row.client_order_id)
            if stop_row is not None and stop_row.status in STOP_STATUSES_TO_FETCH
            else None
        )
        if remote_stop is not None and remote_stop.status == "filled":
            _record_stop_exit(session, adapter, position, stop_row, remote_stop, now, actor)
            session.commit()
            return True
        if due_exit is None:
            protection = _ensure_resting_stop(
                session, adapter, position, stop_row, remote_stop, now, actor, attempted_stops
            )
            if protection != "breached":
                session.commit()
                return protection == "closed"
            # The market is already through the stop price, so no stop can rest: the stop
            # exit is due now, at the market, in the candle trading now.
            due_exit = LiveExit(
                "stop",
                max(
                    containing_candle_open_time(now, _position_timeframe(session, position)),
                    position.entry_candle_open_time,
                ),
            )
    session.commit()
    _exit_live_position(session, adapter, position_id, due_exit, now=now, actor=actor)
    return True


def _exit_live_position(
    session: Session,
    adapter: ExchangeAdapter,
    position_id: uuid.UUID,
    due_exit: LiveExit,
    *,
    now: datetime,
    actor: str,
) -> None:
    """Cancel + verify the resting stop, then a market sell of the whole position.

    The exit order id is fetched first, so a sell that reached the exchange before a
    crash is recorded, not repeated. The stop's cancellation and the exit's intent commit
    before the sell is sent; a sell that fails afterwards leaves an open, recorded-
    unprotected position and the halt, and the next pass sells again (exits are not
    stopped by a halt). A spot account cannot sell what it no longer holds, so a stop that
    fills in the race makes the exchange refuse the sell rather than sell twice.
    """
    position = _locked_open_live_position(session, position_id)
    if position is None:
        session.commit()
        return
    exit_order_id = exit_client_order_id(position.id, due_exit.reason)
    context = {
        "stage": "exit",
        "position_id": str(position.id),
        "symbol": position.symbol,
        "exit_reason": due_exit.reason,
        "client_order_id": exit_order_id,
    }

    def record_if_unprotected(failed_session: Session, error_context: dict[str, Any]) -> None:
        stop_row = _current_stop_order(failed_session, position_id)
        if stop_row is None or stop_row.status in ("canceled", "failed"):
            _record_unprotected_position(
                failed_session,
                position_id,
                None if stop_row is None else stop_row.client_order_id,
                error_context,
                now,
                actor,
            )

    with _halting_on_failure(
        session, now=now, actor=actor, context=context, on_failure=record_if_unprotected
    ):
        known_exit = adapter.fetch_order(position.symbol, exit_order_id)
        filled_stop = _take_down_protective_stop(session, adapter, position, now, actor)
        if filled_stop is not None:
            if known_exit is not None:
                raise UnexpectedExchangeStateError(
                    f"both the stop and the exit sell {exit_order_id} of position"
                    f" {position.id} exist on the exchange"
                )
            stop_row = order_by_client_order_id(session, filled_stop.client_order_id)
            _record_stop_exit(session, adapter, position, stop_row, filled_stop, now, actor)
            session.commit()
            return
        reconciled = known_exit is not None
        if known_exit is None:
            _announce_order(
                session,
                client_order_id=exit_order_id,
                kind="exit",
                symbol=position.symbol,
                requested_quantity=position.quantity,
                now=now,
                actor=actor,
                position_id=position.id,
            )
        session.commit()
        position = _locked_open_live_position(session, position_id)
        if position is None:
            raise UnexpectedExchangeStateError(
                f"position {position_id} closed while its exit was in progress"
            )
        if known_exit is None:
            known_exit = adapter.place_market_sell(
                position.symbol, position.quantity, exit_order_id
            )
            position = _locked_open_live_position(session, position_id)
            if position is None:
                raise UnexpectedExchangeStateError(
                    f"position {position_id} closed while its exit sell was being sent"
                )
        _record_market_exit(session, adapter, position, known_exit, due_exit, now, actor)
        resolve_live_order_intent(
            session,
            exit_order_id,
            "reconciled" if reconciled else "recorded",
            now=now,
            actor=actor,
        )
        session.commit()
    logger.info(
        "live_position_closed",
        position_id=str(position_id),
        exit_reason=due_exit.reason,
        realized_pnl=str(position.realized_pnl),
    )


def _live_exit_decision(
    session: Session, position: Position, now: datetime, minute_range: MinuteRangeLookup | None
) -> LiveExit | None:
    """The paper bar rules (contract 3) on closed candles, then the due time exit.

    The time exit fills at the open of fill candle + max_hold_candles; live sells at the
    market in the first pass after that candle opened.
    """
    timeframe = _position_timeframe(session, position)
    found = first_closed_candle_exit(session, position, timeframe, now, minute_range)
    if found is not None:
        decision, candle_open_time = found
        return LiveExit(decision.exit_reason, candle_open_time)
    current_candle_open_time = containing_candle_open_time(now, timeframe)
    if current_candle_open_time >= position.max_holding_until:
        return LiveExit("time", current_candle_open_time)
    return None


def _ensure_resting_stop(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    stop_row: Order | None,
    remote_stop: OrderResult | None,
    now: datetime,
    actor: str,
    attempted_stops: list[str],
) -> StopProtection:
    """Makes a stop for the position's quantity rest on the exchange.

    "closed": the position closed on the way (its stop filled while being replaced);
    "breached": the market is already through the stop price, so the exchange refused the
    stop and the caller sells at the market. A stop that filled in part has its remainder
    canceled, the filled part booked as a partial exit (_record_partial_stop_fill), and a
    stop of the next generation placed for what is left, without a halt.
    """
    if stop_row is not None and stop_row.status == "filled":
        raise UnexpectedExchangeStateError(
            f"stop order {stop_row.client_order_id} is recorded filled while its position is open"
        )
    if stop_row is not None and stop_row.status in STOP_STATUSES_TO_FETCH:
        if remote_stop is None:
            if stop_row.status != "failed":
                raise UnexpectedExchangeStateError(
                    f"stop order {stop_row.client_order_id} is recorded {stop_row.status!r} but"
                    " unknown to the exchange"
                )
        elif remote_stop.status in ("new", "partially_filled"):
            if remote_stop.status == "new" and stop_row.status != "submitted":
                _record_resting_stop(
                    session, position, stop_row, remote_stop, now, actor, reconciled=True
                )
            if remote_stop.status == "new" and remote_stop.requested_quantity == position.quantity:
                return "resting"
            filled = _cancel_and_verify_stop(session, adapter, position, stop_row, now, actor)
            if filled is not None:
                _record_stop_exit(session, adapter, position, stop_row, filled, now, actor)
                return "closed"
        elif remote_stop.status in ("canceled", "expired"):
            _record_ended_stop(
                session, adapter, position, stop_row, remote_stop, now, actor, "canceled_outside"
            )
        else:
            raise UnexpectedExchangeStateError(
                f"stop order {stop_row.client_order_id} is {remote_stop.status!r} with"
                f" {remote_stop.filled_quantity} filled while its position is open"
            )
    return _place_protective_stop(session, adapter, position, now, actor, attempted_stops)


def _place_protective_stop(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    now: datetime,
    actor: str,
    attempted_stops: list[str],
) -> StopProtection:
    """A new stop under a client order id no earlier stop of the position used.

    The stop-market (STOP_LOSS): at the stop price it sells at the market, so a gap
    through the stop still fills instead of leaving a limit resting under the market.
    Where the symbol refuses it, the same client order id (nothing was placed under it)
    sends the fallback stop-limit with its limit 2% below the stop (stop_market_unsupported
    is logged). When the market is already through the stop price the exchange refuses
    either; the intent is resolved failed and "breached" returned.
    """
    position_id = position.id
    client_order_id = _next_stop_client_order_id(session, position_id)
    known = adapter.fetch_order(position.symbol, client_order_id)
    if known is not None:
        if known.status != "new":
            raise UnexpectedExchangeStateError(
                f"stop order {client_order_id} exists unrecorded on the exchange as"
                f" {known.status!r}"
            )
        _record_resting_stop(session, position, None, known, now, actor, reconciled=True)
        return "resting"
    filters = adapter.symbol_filters(position.symbol)
    symbol, quantity, stop_price = position.symbol, position.quantity, position.stop_price
    _announce_order(
        session,
        client_order_id=client_order_id,
        kind="stop",
        symbol=position.symbol,
        requested_quantity=quantity,
        now=now,
        actor=actor,
        position_id=position_id,
    )
    session.commit()
    attempted_stops.append(client_order_id)
    try:
        placed = _send_protective_stop(
            adapter, symbol, quantity, stop_price, client_order_id, filters.price_step
        )
    except StopWouldTriggerError as error:
        resolve_live_order_intent(
            session,
            client_order_id,
            "failed",
            now=now,
            actor=actor,
            details={"exchange_knows_order": False, "stop_would_trigger": error.message},
        )
        logger.warning(
            "live_stop_breached",
            position_id=str(position_id),
            client_order_id=client_order_id,
            stop_price=str(stop_price),
            error=error.message,
        )
        return "breached"
    if placed.status != "new":
        raise UnexpectedExchangeStateError(
            f"stop order {client_order_id} was placed but is {placed.status!r}"
        )
    relocked = _locked_open_live_position(session, position_id)
    if relocked is None:
        raise UnexpectedExchangeStateError(
            f"position {position_id} closed while its stop {client_order_id} was being placed"
        )
    _record_resting_stop(session, relocked, None, placed, now, actor, reconciled=False)
    resolve_live_order_intent(session, client_order_id, "recorded", now=now, actor=actor)
    return "resting"


def _send_protective_stop(
    adapter: ExchangeAdapter,
    symbol: str,
    quantity: Decimal,
    stop_price: Decimal,
    client_order_id: str,
    price_step: Decimal,
) -> OrderResult:
    try:
        return adapter.place_stop_loss_sell(symbol, quantity, stop_price, client_order_id)
    except OrderTypeUnsupportedError as error:
        limit_price = fallback_stop_limit_price(stop_price, price_step)
        logger.warning(
            "stop_market_unsupported",
            symbol=symbol,
            client_order_id=client_order_id,
            stop_price=str(stop_price),
            fallback_limit_price=str(limit_price),
            error=error.message,
        )
        return adapter.place_stop_loss_limit_sell(
            symbol, quantity, stop_price, limit_price, client_order_id
        )


def _next_stop_client_order_id(session: Session, position_id: uuid.UUID) -> str:
    generations = [
        stop_generation(order.client_order_id) for order in live_stop_orders(session, position_id)
    ] + [
        stop_generation(client_order_id)
        for client_order_id in live_stop_intent_client_order_ids(session, position_id)
    ]
    return stop_client_order_id(position_id, max(generations) + 1 if generations else 0)


def _current_stop_order(
    session: Session, position_id: uuid.UUID, *, for_update: bool = False
) -> Order | None:
    """The position's newest-generation stop order row, None before any was recorded."""
    rows = live_stop_orders(session, position_id)
    if not rows:
        return None
    current = max(rows, key=lambda order: stop_generation(order.client_order_id))
    if for_update:
        return session.get(Order, current.id, with_for_update=True, populate_existing=True)
    return current


def _cancel_and_verify_stop(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    stop_row: Order,
    now: datetime,
    actor: str,
) -> OrderResult | None:
    """Cancels a resting stop and verifies it; returns the stop if it filled instead.

    A stop that filled in part before the cancel took effect has that part booked as a
    partial exit (_record_partial_stop_fill); None is returned then too.
    """
    client_order_id = stop_row.client_order_id
    try:
        adapter.cancel_order(position.symbol, client_order_id)
    except OrderNotOpenError as error:
        logger.warning(
            "live_stop_cancel_refused", client_order_id=client_order_id, error=error.message
        )
    remote_stop = adapter.fetch_order(position.symbol, client_order_id)
    if remote_stop is None:
        raise UnexpectedExchangeStateError(
            f"stop order {client_order_id} vanished from the exchange during its cancel"
        )
    if remote_stop.status == "filled":
        return remote_stop
    if remote_stop.status in ("canceled", "expired"):
        _record_ended_stop(session, adapter, position, stop_row, remote_stop, now, actor, "engine")
        return None
    raise UnexpectedExchangeStateError(
        f"stop order {client_order_id} is {remote_stop.status!r} with"
        f" {remote_stop.filled_quantity} of {position.quantity} filled"
    )


def _take_down_protective_stop(
    session: Session, adapter: ExchangeAdapter, position: Position, now: datetime, actor: str
) -> OrderResult | None:
    """Cancels the resting stop and verifies it; returns the stop if it filled instead.

    None means no stop rests any more: it is canceled (recorded here) or was never
    placed (an unprotected position).
    """
    stop_row = _current_stop_order(session, position.id, for_update=True)
    if stop_row is None or stop_row.status not in STOP_STATUSES_TO_FETCH:
        return None
    remote_stop = adapter.fetch_order(position.symbol, stop_row.client_order_id)
    if remote_stop is None:
        if stop_row.status != "failed":
            raise UnexpectedExchangeStateError(
                f"stop order {stop_row.client_order_id} is recorded {stop_row.status!r} but"
                " unknown to the exchange"
            )
        return None
    if remote_stop.status == "filled":
        return remote_stop
    if remote_stop.status in ("new", "partially_filled"):
        return _cancel_and_verify_stop(session, adapter, position, stop_row, now, actor)
    if remote_stop.status in ("canceled", "expired"):
        _record_ended_stop(
            session, adapter, position, stop_row, remote_stop, now, actor, "canceled_outside"
        )
        return None
    raise UnexpectedExchangeStateError(
        f"stop order {stop_row.client_order_id} is {remote_stop.status!r} with"
        f" {remote_stop.filled_quantity} of {position.quantity} filled"
    )


def _announce_order(
    session: Session,
    *,
    client_order_id: str,
    kind: str,
    symbol: str,
    requested_quantity: Decimal,
    now: datetime,
    actor: str,
    signal_id: uuid.UUID | None = None,
    position_id: uuid.UUID | None = None,
) -> None:
    try:
        record_live_order_intent(
            session,
            client_order_id=client_order_id,
            kind=kind,
            symbol=symbol,
            requested_quantity=requested_quantity,
            now=now,
            actor=actor,
            signal_id=signal_id,
            position_id=position_id,
        )
    except LiveOrderIntentError as error:
        raise UnexpectedExchangeStateError(str(error)) from error


def _risk_check(
    session: Session,
    adapter: ExchangeAdapter,
    signal: Signal,
    strategy: Strategy,
    limits: RiskLimits,
    now: datetime,
) -> tuple[RiskVerdict, OrderRequest, AccountState]:
    spec = strategy_spec(strategy)
    filters = adapter.symbol_filters(signal.symbol)
    state = live_account_state(session, adapter, quote_asset=filters.quote_asset, now=now)
    reference_price = adapter.ticker_price(signal.symbol)
    equity_fraction = decimal_from_research_float(spec.equity_fraction)
    last_close = latest_hot_candle_close(session, signal.symbol, signal.timeframe)
    request = OrderRequest(
        strategy_id=strategy.id,
        symbol=signal.symbol,
        side="buy",
        quantity=live_entry_quantity(
            state.equity,
            equity_fraction,
            reference_price,
            filters.quantity_step,
            limits.max_order_notional_usdt,
        ),
        reference_price=reference_price,
        # Without a hot candle the risk engine denies the non-positive close (price_sanity).
        last_closed_candle_close=Decimal(0) if last_close is None else last_close,
        signal_expires_at=signal.expires_at,
        now=now,
        idempotency_key=entry_client_order_id(signal.id),
        equity_fraction=equity_fraction,
        strategy_live_enabled=strategy.live_enabled and strategy.status == SCANNING_STATUS,
        symbol_in_spec=signal.symbol in spec.symbols,
        exchange_minimum_notional=filters.minimum_notional,
        exchange_quantity_step=filters.quantity_step,
    )
    return evaluate_order(state, request, limits), request, state


def _risk_check_record(
    verdict: RiskVerdict, request: OrderRequest, state: AccountState, limits: RiskLimits
) -> dict[str, Any]:
    """What the risk engine saw and decided, for orders.risk_check_result."""
    return {
        "verdict": "allowed" if isinstance(verdict, Allowed) else "denied",
        "rule": None if isinstance(verdict, Allowed) else verdict.rule,
        "reason": None if isinstance(verdict, Allowed) else verdict.reason,
        "limits": limits.model_dump(mode="json"),
        "request": {
            "symbol": request.symbol,
            "side": request.side,
            "quantity": str(request.quantity),
            "reference_price": str(request.reference_price),
            "notional": str(order_notional(request)),
            "last_closed_candle_close": str(request.last_closed_candle_close),
            "equity_fraction": str(request.equity_fraction),
            "exchange_minimum_notional": str(request.exchange_minimum_notional),
            "exchange_quantity_step": str(request.exchange_quantity_step),
            "idempotency_key": request.idempotency_key,
            "strategy_live_enabled": request.strategy_live_enabled,
            "symbol_in_spec": request.symbol_in_spec,
        },
        "state": {
            "free_cash": str(state.free_cash),
            "equity": str(state.equity),
            "peak_equity": str(state.peak_equity),
            "realized_pnl_today": str(state.realized_pnl_today),
            "entries_today": state.entries_today,
            "open_positions": [
                {
                    "strategy_id": str(position.strategy_id),
                    "symbol": position.symbol,
                    "quantity": str(position.quantity),
                    "marked_value": str(position.marked_value),
                }
                for position in state.open_positions
            ],
        },
    }


def _record_risk_denial(
    session: Session,
    signal: Signal,
    request: OrderRequest,
    risk_record: dict[str, Any],
    verdict: Denied,
    now: datetime,
    actor: str,
) -> None:
    order = Order(
        id=uuid.uuid4(),
        signal_id=signal.id,
        position_id=None,
        mode=LIVE_MODE,
        exchange=LIVE_EXCHANGE,
        client_order_id=request.idempotency_key,
        exchange_order_id=None,
        purpose="entry",
        type="market",
        side="buy",
        requested_quantity=request.quantity,
        requested_price=None,
        status="rejected_by_risk",
        risk_check_result=risk_record,
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    session.flush()
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=order.id,
        event_type="risk_rejected",
        payload={
            "client_order_id": order.client_order_id,
            "rule": verdict.rule,
            "reason": verdict.reason,
            "quantity": str(request.quantity),
            "reference_price": str(request.reference_price),
        },
    )
    _set_signal_status(
        session,
        signal,
        "rejected_by_risk",
        now,
        actor,
        {"order_id": str(order.id), "rule": verdict.rule, "reason": verdict.reason},
    )


def _record_entry(
    session: Session,
    adapter: ExchangeAdapter,
    signal: Signal,
    result: OrderResult,
    *,
    now: datetime,
    actor: str,
    reconciled: bool,
    risk_check_result: dict[str, Any] | None = None,
    reference_price: Decimal | None = None,
) -> Position:
    """Order, fills and open position from the exchange's account of the entry.

    The position holds what was received and can be sold: the filled quantity (all of it,
    or the part a partial fill bought) minus a fee paid in the base asset, rounded down to
    the quantity step (the rest stays as dust). Its stop is anchored at the actual average
    fill price; fees_total is the entry fee valued in the quote asset.
    """
    if (
        result.status not in TERMINAL_ORDER_STATUSES
        or result.filled_quantity <= 0
        or result.average_fill_price is None
    ):
        raise UnexpectedExchangeStateError(
            f"entry order {result.client_order_id} is {result.status!r} with"
            f" {result.filled_quantity} filled; a market buy fills at once"
        )
    strategy = session.get_one(Strategy, signal.strategy_id)
    spec = strategy_spec(strategy)
    filters = adapter.symbol_filters(signal.symbol)
    fill_price = result.average_fill_price
    fee_in_base = result.fee_amount if result.fee_asset == filters.base_asset else Decimal(0)
    quantity = align_down(result.filled_quantity - fee_in_base, filters.quantity_step)
    if quantity <= 0:
        raise UnexpectedExchangeStateError(
            f"entry order {result.client_order_id} left no sellable {filters.base_asset}"
            f" (filled {result.filled_quantity}, fee {result.fee_amount} {result.fee_asset})"
        )
    entry_fee = _fee_in_quote(adapter, filters, result.fee_amount, result.fee_asset, fill_price)
    stop_price = protective_stop_price(
        fill_price, decimal_from_research_float(spec.stop_loss_fraction), filters.price_step
    )
    take_profit_price = (
        None
        if spec.take_profit_fraction is None
        else fill_price * (Decimal(1) + decimal_from_research_float(spec.take_profit_fraction))
    )
    entry_candle_open_time = fill_candle_open_time(signal.signal_candle_open_time, signal.timeframe)
    partially_filled = result.filled_quantity < result.requested_quantity
    position = Position(
        id=uuid.uuid4(),
        strategy_id=signal.strategy_id,
        signal_id=signal.id,
        mode=LIVE_MODE,
        symbol=signal.symbol,
        status="open",
        quantity=quantity,
        average_entry_price=fill_price,
        stop_price=stop_price,
        take_profit_price=take_profit_price,
        max_holding_until=max_holding_deadline(
            signal.signal_candle_open_time, signal.timeframe, spec.max_hold_candles
        ),
        entry_candle_open_time=entry_candle_open_time,
        opened_at=result.timestamp,
        fees_total=entry_fee,
    )
    session.add(position)
    session.flush()
    order = _add_exchange_order(
        session,
        result,
        signal_id=signal.id,
        position_id=position.id,
        purpose="entry",
        order_type="market",
        side="buy",
        requested_price=None,
        risk_check_result=risk_check_result,
        now=now,
    )
    _add_fills(session, order, result)
    _audit_order_filled(
        session,
        order,
        result,
        fee_in_quote=entry_fee,
        actor=actor,
        extra={
            "reconciled": reconciled,
            "partially_filled": partially_filled,
            "reference_price": None if reference_price is None else str(reference_price),
            "signal_reference_price": str(signal.reference_price),
        },
    )
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="position_opened",
        payload={
            "signal_id": str(signal.id),
            "mode": LIVE_MODE,
            "symbol": position.symbol,
            "client_order_id": result.client_order_id,
            "requested_quantity": str(result.requested_quantity),
            "filled_quantity": str(result.filled_quantity),
            "partially_filled": partially_filled,
            "quantity": str(quantity),
            "average_entry_price": str(fill_price),
            "stop_price": str(stop_price),
            "take_profit_price": None if take_profit_price is None else str(take_profit_price),
            "entry_candle_open_time": entry_candle_open_time.isoformat(),
            "max_holding_until": position.max_holding_until.isoformat(),
            "fees_total": str(entry_fee),
            "reconciled": reconciled,
        },
    )
    _set_signal_status(
        session,
        signal,
        "confirmed",
        now,
        actor,
        {"position_id": str(position.id), "reconciled": reconciled},
    )
    return position


def _record_resting_stop(
    session: Session,
    position: Position,
    stop_row: Order | None,
    result: OrderResult,
    now: datetime,
    actor: str,
    *,
    reconciled: bool,
) -> None:
    if stop_row is None:
        stop_row = order_by_client_order_id(session, result.client_order_id, for_update=True)
    if stop_row is None:
        stop_row = _add_exchange_order(
            session,
            result,
            signal_id=None,
            position_id=position.id,
            purpose="stop_loss",
            order_type=stop_order_type(result),
            side="sell",
            requested_price=result.limit_price,
            risk_check_result=None,
            now=now,
        )
    else:
        stop_row.status = "submitted"
        stop_row.type = stop_order_type(result)
        stop_row.exchange_order_id = result.exchange_order_id
        stop_row.requested_quantity = result.requested_quantity
        stop_row.requested_price = result.limit_price
        stop_row.updated_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=stop_row.id,
        event_type="order_submitted",
        payload={
            "mode": LIVE_MODE,
            "client_order_id": result.client_order_id,
            "exchange_order_id": result.exchange_order_id,
            "position_id": str(position.id),
            "purpose": "stop_loss",
            "type": stop_order_type(result),
            "quantity": str(result.requested_quantity),
            "stop_price": None if result.stop_price is None else str(result.stop_price),
            "limit_price": None if result.limit_price is None else str(result.limit_price),
            "reconciled": reconciled,
        },
    )


def _record_unprotected_position(
    session: Session,
    position_id: uuid.UUID,
    client_order_id: str | None,
    error_context: dict[str, Any],
    now: datetime,
    actor: str,
) -> None:
    """In the halt's transaction: the position has no resting stop on the exchange.

    The attempted stop order is recorded 'failed' when it has no row yet; the next live
    pass (halted or not) reconciles its intent and places a stop again under a new id.
    """
    position = session.get_one(Position, position_id)
    if client_order_id is not None and order_by_client_order_id(session, client_order_id) is None:
        session.add(
            Order(
                id=uuid.uuid4(),
                signal_id=None,
                position_id=position.id,
                mode=LIVE_MODE,
                exchange=LIVE_EXCHANGE,
                client_order_id=client_order_id,
                exchange_order_id=None,
                purpose="stop_loss",
                type=PRIMARY_STOP_ORDER_TYPE,
                side="sell",
                requested_quantity=position.quantity,
                requested_price=None,
                status="failed",
                risk_check_result=None,
                created_at=now,
                updated_at=now,
            )
        )
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="live_position_unprotected",
        payload={
            "client_order_id": client_order_id,
            "stop_price": str(position.stop_price),
            "quantity": str(position.quantity),
            **error_context,
        },
    )


def _record_canceled_stop(
    session: Session,
    position: Position,
    stop_row: Order | None,
    result: OrderResult,
    now: datetime,
    actor: str,
    *,
    reason: StopCancelReason,
) -> None:
    if stop_row is None:
        stop_row = _add_exchange_order(
            session,
            result,
            signal_id=None,
            position_id=position.id,
            purpose="stop_loss",
            order_type=stop_order_type(result),
            side="sell",
            requested_price=result.limit_price,
            risk_check_result=None,
            now=now,
        )
    elif stop_row.status == "canceled":
        return
    stop_row.status = "canceled"
    stop_row.updated_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=stop_row.id,
        event_type="order_canceled",
        payload={
            "mode": LIVE_MODE,
            "client_order_id": result.client_order_id,
            "exchange_order_id": result.exchange_order_id,
            "position_id": str(position.id),
            "purpose": "stop_loss",
            "exchange_status": result.status,
            "canceled_by": reason,
        },
    )


def _record_ended_stop(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    stop_row: Order | None,
    result: OrderResult,
    now: datetime,
    actor: str,
    reason: StopCancelReason,
) -> None:
    """A stop that ended unfilled (canceled or expired) or with part of it filled."""
    if result.filled_quantity == 0:
        _record_canceled_stop(session, position, stop_row, result, now, actor, reason=reason)
    else:
        _record_partial_stop_fill(session, adapter, position, stop_row, result, now, actor, reason)


def _record_partial_stop_fill(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    stop_row: Order | None,
    result: OrderResult,
    now: datetime,
    actor: str,
    reason: StopCancelReason,
) -> None:
    """A stop that ended with part of the position sold: a partial exit, not a halt.

    The stop row ends 'canceled' with its fills recorded; the position shrinks by what was
    sold and stays open (its caller re-protects the rest under the next stop generation),
    and realized_pnl accrues the sold part net of its fee, as an outside sale does
    (_reduce_position_externally), so the final exit adds only the rest.
    """
    sold = result.filled_quantity
    sell_price = result.average_fill_price
    if sell_price is None or not Decimal(0) < sold < position.quantity:
        raise UnexpectedExchangeStateError(
            f"stop order {result.client_order_id} ended {result.status!r} with {sold} of the"
            f" position's {position.quantity} filled"
        )
    if stop_row is None:
        stop_row = _add_exchange_order(
            session,
            result,
            signal_id=None,
            position_id=position.id,
            purpose="stop_loss",
            order_type=stop_order_type(result),
            side="sell",
            requested_price=result.limit_price,
            risk_check_result=None,
            now=now,
        )
    stop_row.status = "canceled"
    stop_row.exchange_order_id = result.exchange_order_id
    stop_row.updated_at = now
    _add_fills(session, stop_row, result)
    filters = adapter.symbol_filters(position.symbol)
    sell_fee = _fee_in_quote(adapter, filters, result.fee_amount, result.fee_asset, sell_price)
    quantity_before = position.quantity
    realized_so_far = (
        position.realized_pnl if position.realized_pnl is not None else -position.fees_total
    )
    position.realized_pnl = (
        realized_so_far + (sell_price - position.average_entry_price) * sold - sell_fee
    )
    position.fees_total += sell_fee
    position.quantity = quantity_before - sold
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=stop_row.id,
        event_type="order_canceled",
        payload={
            "mode": LIVE_MODE,
            "client_order_id": result.client_order_id,
            "exchange_order_id": result.exchange_order_id,
            "position_id": str(position.id),
            "purpose": "stop_loss",
            "exchange_status": result.status,
            "canceled_by": reason,
            "requested_quantity": str(result.requested_quantity),
            "filled_quantity": str(sold),
            "average_fill_price": str(sell_price),
            "fee": str(result.fee_amount),
            "fee_asset": result.fee_asset,
        },
    )
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="live_stop_partially_filled",
        payload={
            "mode": LIVE_MODE,
            "symbol": position.symbol,
            "client_order_id": result.client_order_id,
            "quantity_before": str(quantity_before),
            "sold_quantity": str(sold),
            "remaining_quantity": str(position.quantity),
            "average_price": str(sell_price),
            "fee_in_quote": str(sell_fee),
            "realized_pnl": str(position.realized_pnl),
        },
    )
    logger.warning(
        "live_stop_partially_filled",
        position_id=str(position.id),
        client_order_id=result.client_order_id,
        sold_quantity=str(sold),
        remaining_quantity=str(position.quantity),
    )


def stop_order_type(result: OrderResult) -> str:
    """orders.type of a stop as the exchange reports it: a limit price makes it the
    fallback stop-limit, none the stop-market."""
    return "stop_loss_limit" if result.limit_price is not None else PRIMARY_STOP_ORDER_TYPE


def _record_stop_exit(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    stop_row: Order | None,
    result: OrderResult,
    now: datetime,
    actor: str,
) -> None:
    if result.filled_quantity != position.quantity:
        raise UnexpectedExchangeStateError(
            f"stop order {result.client_order_id} filled {result.filled_quantity} of the"
            f" position's {position.quantity}"
        )
    if stop_row is None:
        stop_row = _add_exchange_order(
            session,
            result,
            signal_id=None,
            position_id=position.id,
            purpose="stop_loss",
            order_type=stop_order_type(result),
            side="sell",
            requested_price=result.limit_price,
            risk_check_result=None,
            now=now,
        )
    stop_row.status = "filled"
    stop_row.exchange_order_id = result.exchange_order_id
    stop_row.updated_at = now
    timeframe = _position_timeframe(session, position)
    exit_candle_open_time = max(
        containing_candle_open_time(result.timestamp, timeframe), position.entry_candle_open_time
    )
    _close_live_position(
        session, adapter, position, stop_row, result, "stop", exit_candle_open_time, now, actor
    )


def _record_market_exit(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    result: OrderResult,
    due_exit: LiveExit,
    now: datetime,
    actor: str,
) -> None:
    if result.status != "filled" or result.filled_quantity != position.quantity:
        raise UnexpectedExchangeStateError(
            f"exit order {result.client_order_id} is {result.status!r} with"
            f" {result.filled_quantity} of {position.quantity} filled"
        )
    order = _add_exchange_order(
        session,
        result,
        signal_id=None,
        position_id=position.id,
        purpose=EXIT_ORDER_PURPOSES[due_exit.reason],
        order_type="market",
        side="sell",
        requested_price=None,
        risk_check_result=None,
        now=now,
    )
    _close_live_position(
        session,
        adapter,
        position,
        order,
        result,
        due_exit.reason,
        due_exit.candle_open_time,
        now,
        actor,
    )


def _close_live_position(
    session: Session,
    adapter: ExchangeAdapter,
    position: Position,
    order: Order,
    result: OrderResult,
    exit_reason: ExitReason,
    exit_candle_open_time: datetime,
    now: datetime,
    actor: str,
) -> None:
    """realized_pnl = (exit fill - entry fill) x quantity - both fees in the quote asset,
    plus what an earlier outside sale of part of the position realized (net of its fee)."""
    exit_price = result.average_fill_price
    if exit_price is None:
        raise UnexpectedExchangeStateError(f"exit order {result.client_order_id} has no fill")
    filters = adapter.symbol_filters(position.symbol)
    exit_fee = _fee_in_quote(adapter, filters, result.fee_amount, result.fee_asset, exit_price)
    _add_fills(session, order, result)
    _audit_order_filled(session, order, result, fee_in_quote=exit_fee, actor=actor, extra={})
    realized_so_far = (
        position.realized_pnl if position.realized_pnl is not None else -position.fees_total
    )
    fees_total = position.fees_total + exit_fee
    realized_pnl = (
        realized_so_far + (exit_price - position.average_entry_price) * position.quantity - exit_fee
    )
    position.status = "closed"
    position.closed_at = now
    position.exit_candle_open_time = exit_candle_open_time
    position.exit_reason = exit_reason
    position.fees_total = fees_total
    position.realized_pnl = realized_pnl
    record_audit_event(
        session,
        actor=actor,
        entity_type="position",
        entity_id=position.id,
        event_type="position_closed",
        payload={
            "from": "open",
            "to": "closed",
            "mode": LIVE_MODE,
            "exit_reason": exit_reason,
            "exit_candle_open_time": exit_candle_open_time.isoformat(),
            "client_order_id": result.client_order_id,
            "exit_price": str(exit_price),
            "exit_fee": str(exit_fee),
            "fees_total": str(fees_total),
            "realized_pnl": str(realized_pnl),
        },
    )


def _add_exchange_order(
    session: Session,
    result: OrderResult,
    *,
    signal_id: uuid.UUID | None,
    position_id: uuid.UUID,
    purpose: str,
    order_type: str,
    side: str,
    requested_price: Decimal | None,
    risk_check_result: dict[str, Any] | None,
    now: datetime,
) -> Order:
    order = Order(
        id=uuid.uuid4(),
        signal_id=signal_id,
        position_id=position_id,
        mode=LIVE_MODE,
        exchange=LIVE_EXCHANGE,
        client_order_id=result.client_order_id,
        exchange_order_id=result.exchange_order_id,
        purpose=purpose,
        type=order_type,
        side=side,
        requested_quantity=result.requested_quantity,
        requested_price=requested_price,
        status=DATABASE_ORDER_STATUSES[result.status],
        risk_check_result=risk_check_result,
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    session.flush()
    return order


def _add_fills(session: Session, order: Order, result: OrderResult) -> None:
    """One row per exchange trade; a trade already recorded for the order is skipped."""
    for trade in result.trades:
        session.execute(
            insert(Fill)
            .values(
                id=uuid.uuid4(),
                order_id=order.id,
                exchange_trade_id=trade.trade_id,
                price=trade.price,
                quantity=trade.quantity,
                fee=trade.fee_amount,
                fee_asset=trade.fee_asset,
                executed_at=trade.executed_at,
            )
            .on_conflict_do_nothing(index_elements=[Fill.order_id, Fill.exchange_trade_id])
        )


def _audit_order_filled(
    session: Session,
    order: Order,
    result: OrderResult,
    *,
    fee_in_quote: Decimal,
    actor: str,
    extra: dict[str, Any],
) -> None:
    record_audit_event(
        session,
        actor=actor,
        entity_type="order",
        entity_id=order.id,
        event_type="order_filled",
        payload={
            "mode": LIVE_MODE,
            "client_order_id": result.client_order_id,
            "exchange_order_id": result.exchange_order_id,
            "purpose": order.purpose,
            "type": order.type,
            "side": order.side,
            "exchange_status": result.status,
            "requested_quantity": str(result.requested_quantity),
            "filled_quantity": str(result.filled_quantity),
            "average_fill_price": str(result.average_fill_price),
            "fee": str(result.fee_amount),
            "fee_asset": result.fee_asset,
            "fee_in_quote": str(fee_in_quote),
            "exchange_timestamp": result.timestamp.isoformat(),
            **extra,
        },
    )


def _fee_in_quote(
    adapter: ExchangeAdapter,
    filters: SymbolFilters,
    fee_amount: Decimal,
    fee_asset: str | None,
    fill_price: Decimal,
) -> Decimal:
    """A fee in any asset valued in the symbol's quote asset (BNB at its own ticker)."""
    if fee_asset is None or fee_amount == 0 or fee_asset == filters.quote_asset:
        return fee_amount
    if fee_asset == filters.base_asset:
        return fee_amount * fill_price
    return fee_amount * adapter.ticker_price(f"{fee_asset}{filters.quote_asset}")


def _set_signal_status(
    session: Session,
    signal: Signal,
    new_status: str,
    now: datetime,
    actor: str,
    extra_payload: dict[str, Any],
) -> None:
    previous_status = signal.status
    signal.status = new_status
    signal.decided_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="signal",
        entity_id=signal.id,
        event_type=f"signal_{new_status}",
        payload={"from": previous_status, "to": new_status, "mode": LIVE_MODE, **extra_payload},
    )


def _require_actionable(
    signal: Signal, now: datetime, *, action: str, require_fill_candle: bool = True
) -> None:
    if signal.status != "pending":
        raise LiveTradingError(
            f"cannot {action} signal {signal.id}: it is already {signal.status!r}"
        )
    if now >= signal.expires_at:
        raise LiveTradingError(
            f"cannot {action} signal {signal.id}: it expired at {signal.expires_at.isoformat()}"
            f" (now {now.isoformat()})"
        )
    entry_candle_open_time = fill_candle_open_time(signal.signal_candle_open_time, signal.timeframe)
    if require_fill_candle and now < entry_candle_open_time:
        raise LiveTradingError(
            f"cannot {action} signal {signal.id} before its fill candle opens at"
            f" {entry_candle_open_time.isoformat()} (now {now.isoformat()})"
        )


def _locked_live_signal(session: Session, signal_id: uuid.UUID) -> Signal:
    signal = session.get(Signal, signal_id, with_for_update=True, populate_existing=True)
    if signal is None:
        session.rollback()
        raise SignalNotFoundError(f"no signal with id {signal_id}")
    if signal.mode != LIVE_MODE:
        session.rollback()
        raise LiveTradingError(f"signal {signal_id} is {signal.mode!r}, not a live signal")
    return signal


def _locked_open_live_position(session: Session, position_id: uuid.UUID) -> Position | None:
    position = session.get(Position, position_id, with_for_update=True, populate_existing=True)
    if position is None or position.mode != LIVE_MODE or position.status != "open":
        return None
    return position


def _position_timeframe(session: Session, position: Position) -> str:
    return session.get_one(Signal, position.signal_id).timeframe


def _refuse_while_halted(session: Session) -> None:
    halts = active_live_halts(session)
    if not halts:
        return
    first = halts[0]
    session.rollback()
    raise LiveHaltedError(
        f"live trading is halted since {first.created_at.isoformat()} ({first.reason});"
        " inspect the exchange and the audit trail, then run `engine live resume-after-halt`"
    )


@contextmanager
def _halting_on_failure(
    session: Session,
    *,
    now: datetime,
    actor: str,
    context: dict[str, Any],
    on_failure: Callable[[Session, dict[str, Any]], None] | None = None,
) -> Iterator[None]:
    """Domain rule 11 around one step: on an exchange failure or unexpected state, roll
    the step back, record (on_failure) and set the halt in a committed transaction of
    their own, then raise LiveHaltSetError. A LiveTradingError only rolls back."""
    try:
        yield
    except LiveTradingError:
        session.rollback()
        raise
    except (ExchangeError, UnexpectedExchangeStateError) as error:
        session.rollback()
        error_context = (
            error.context()
            if isinstance(error, ExchangeError)
            else {"error": str(error), "error_type": type(error).__name__}
        )
        if on_failure is not None:
            on_failure(session, error_context)
        reason = f"{context['stage']}: {error}"
        halt = set_live_halt(
            session, reason=reason, context={**context, **error_context}, now=now, actor=actor
        )
        session.commit()
        logger.error("live_halt_set", halt_id=str(halt.id), reason=reason, **context)
        raise LiveHaltSetError(halt.id, reason) from error


def _require_utc(name: str, moment: datetime) -> None:
    offset = moment.utcoffset()
    if offset is None or offset != timedelta(0):
        raise LiveTradingError(f"{name} must be a timezone-aware UTC datetime, got {moment!r}")
