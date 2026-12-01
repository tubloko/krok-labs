"""One scanner pass: refresh the hot window, expire, manage positions, signal, log, record.

Live strategies signal for the human. Shadow strategies (docs/decisions.md, shadow paper
track) signal too, and the scanner confirms each shadow signal itself right away at the
current ticker price (plus the modeled slippage), through the same confirm_signal a human
BUY uses. The pass ends by appending the hour's open interest and order-book depth to the
best-effort forward_metrics log.

Real-money trading (engine.trading.live): the one live-enabled strategy signals in mode
'live', with NO automatic confirmation anywhere (the human BUY routes to
confirm_live_signal), and its proposals are sized on the real account. The live stage
manages open live positions on the exchange. A live halt stops new live entries only: while
one is in force the live strategy is not scanned (no new live signals), but the live stage
still reconciles order intents, records stop fills, places missing stops and executes due
exits (fix wave 1a). A live stage that sets a halt does not stop the paper stages, but the
pass is then recorded failed and raises, so the halt is never silent.

Every pass that finishes records one equity snapshot per simulated mode and, once live
trading is configured and in play, one of the real account (fix wave 2), which the
dashboard's curves are drawn from.

When Telegram is configured (engine.notify.telegram), every new paper and live signal and
every live halt this pass sets is also messaged to the user, best effort, as is every
unknown order and outside sale the live stage finds on the account. The pass also edits
the announcements of signals decided since (expired ones above all) to show their outcome
(engine.notify.signal_messages).

Stage order is the executor's order within one bar time (docs/execution-contract.md):
exits triggered by closed candles and by the open of the candle now trading come before
the signals evaluated on the newest closed candle, so an exit's proceeds can fund the
entries filling at the same open, and a symbol whose exit filled at this open was not
flat at the signal candle's close.

Each stage commits on its own; the scanner_runs row commits in a transaction of its own,
also when a stage fails, so "the scanner silently died" is always visible in the data.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final, Literal

import httpx
import pandas as pd
import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from engine.db.dashboard import account_books, account_figures, dashboard_totals, mark_prices
from engine.db.live import (
    LIVE_MODE,
    is_live_halted,
    live_enabled_strategy,
    live_work_exists,
    open_live_position_ids,
    set_live_halt,
)
from engine.db.models import (
    SIMULATED_MODES,
    TRADING_MODES,
    Position,
    ScannerRun,
    Signal,
    Strategy,
)
from engine.db.trading import SCANNED_STRATEGY_STATUSES, open_positions, scanned_strategies
from engine.exchange.adapter import ExchangeAdapter, ExchangeError
from engine.marketdata.binance import fetch_klines, fetch_ticker_price
from engine.marketdata.forward_metrics import capture_forward_metrics
from engine.marketdata.funding import fetch_recent_funding
from engine.marketdata.long_short import fetch_recent_long_short
from engine.marketdata.open_interest import fetch_recent_open_interest
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE, timeframe_milliseconds
from engine.notify.signal_messages import (
    mark_decided_signal_messages,
    record_signal_message_ids,
)
from engine.notify.telegram import (
    TelegramNotifier,
    live_externally_reduced_message,
    live_halt_message,
    live_unknown_order_message,
    signal_created_message,
    telegram_notifier_from_settings,
)
from engine.risk.limits import load_risk_limits
from engine.scanner.evaluate import (
    FundingLoader,
    LongShortLoader,
    OpenInterestLoader,
    SignalDraft,
    missed_signal_drafts,
    scan_strategy,
)
from engine.scanner.hotcandles import (
    latest_hot_candle_open_time,
    update_hot_candles,
)
from engine.settings import MarketConfig, Settings
from engine.strategyspec.interpreter import BTC_SYMBOL, uses_btc_data
from engine.trading.live import (
    LiveHaltSetError,
    LivePassOutcome,
    estimate_live_equity,
    manage_live_positions,
    record_live_equity_snapshot,
)
from engine.trading.paper import (
    PAPER_MODE,
    SHADOW_MODE,
    CandlePrices,
    EntrySkipped,
    ExitDecision,
    MinuteRangeLookup,
    PaperTradingError,
    TradingMode,
    close_position,
    confirm_signal,
    containing_candle_open_time,
    create_signal,
    evaluate_exit_at_open,
    expire_missed_signal,
    expire_stale_signals,
    first_closed_candle_exit,
    open_paper_account,
    paper_account,
    record_account_snapshot,
    strategy_spec,
    timeframe_duration,
)
from engine.utc import milliseconds_from_datetime

logger = structlog.get_logger()

SCANNER_ACTOR: Final = "scanner"
# scanner_runs.candle_open_time names the newest closed candle of the finest timeframe
# strategies use; every hourly pass is triggered by exactly one such close.
TRIGGER_TIMEFRAME: Final = "1h"

SKIPPED_FOR_CASH: Final = "skipped_insufficient_cash"
ShadowConfirmOutcome = Literal["confirmed", "skipped_insufficient_cash", "failed"]

# (symbol, timeframe, candle open time) -> that candle's open while it is still trading, or
# None when it cannot be observed; exits at the open of the current candle need it.
CurrentCandleOpenLookup = Callable[[str, str, datetime], Decimal | None]


@dataclass(frozen=True)
class ScanOutcome:
    candles_added: int
    # Paper signals, the ones waiting for a human decision.
    signals_created: int
    shadow_signals_created: int
    shadow_signals_confirmed: int
    signals_expired: int
    # Signals of candles no pass saw (scanner down), recorded as expired right away.
    missed_signals_recorded: int
    positions_closed: int
    # Shadow fills the strategy's paper account could not fund (skipped_insufficient_cash).
    shadow_signals_skipped_for_cash: int
    strategies_evaluated: int
    # Best effort: 0 when the capture stage failed, which never fails the pass.
    forward_metrics_captured: int
    # Live signals, waiting for a human decision like the paper ones.
    live_signals_created: int
    # Pending live signals past expiry whose entry order the exchange did not know.
    live_signals_expired: int
    # Entries recorded from the exchange after a crashed confirm (by intent or at expiry).
    live_entries_reconciled: int
    live_positions_closed: int
    live_intents_resolved: int = 0
    live_unknown_orders: int = 0
    live_external_reductions: int = 0


@dataclass
class _ScanProgress:
    candles_added: int = 0
    signals_created: int = 0
    shadow_signals_created: int = 0
    shadow_signals_confirmed: int = 0
    signals_expired: int = 0
    missed_signals_recorded: int = 0
    positions_closed: int = 0
    shadow_signals_skipped_for_cash: int = 0
    strategies_evaluated: int = 0
    forward_metrics_captured: int = 0
    live_signals_created: int = 0
    live_signals_expired: int = 0
    live_entries_reconciled: int = 0
    live_positions_closed: int = 0
    live_intents_resolved: int = 0
    live_unknown_orders: int = 0
    live_external_reductions: int = 0
    # The first halt a live step set during this pass; raised once the paper stages are done.
    live_failure: LiveHaltSetError | None = None

    def outcome(self) -> ScanOutcome:
        return ScanOutcome(
            candles_added=self.candles_added,
            signals_created=self.signals_created,
            shadow_signals_created=self.shadow_signals_created,
            shadow_signals_confirmed=self.shadow_signals_confirmed,
            signals_expired=self.signals_expired,
            missed_signals_recorded=self.missed_signals_recorded,
            positions_closed=self.positions_closed,
            shadow_signals_skipped_for_cash=self.shadow_signals_skipped_for_cash,
            strategies_evaluated=self.strategies_evaluated,
            forward_metrics_captured=self.forward_metrics_captured,
            live_signals_created=self.live_signals_created,
            live_signals_expired=self.live_signals_expired,
            live_entries_reconciled=self.live_entries_reconciled,
            live_positions_closed=self.live_positions_closed,
            live_intents_resolved=self.live_intents_resolved,
            live_unknown_orders=self.live_unknown_orders,
            live_external_reductions=self.live_external_reductions,
        )


def run_scan(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    market_config: MarketConfig,
    settings: Settings,
    *,
    now: datetime,
    exchange_adapter: ExchangeAdapter | None = None,
) -> ScanOutcome:
    """exchange_adapter is needed only once there is live work (a live-enabled strategy,
    an open live position or a pending live signal); live work without one sets the halt."""
    progress = _ScanProgress()
    notifier = telegram_notifier_from_settings(settings)
    try:
        _run_stages(
            session_factory,
            client,
            market_config,
            settings,
            now,
            progress,
            exchange_adapter,
            notifier,
        )
    except Exception as error:
        # Recorded, then re-raised: the failure must reach both the data and the caller.
        logger.error("scan_failed", error=f"{type(error).__name__}: {error}")
        _record_run(session_factory, now, progress, error=f"{type(error).__name__}: {error}")
        raise
    _record_equity_snapshots(session_factory, now)
    _record_live_equity_snapshot(session_factory, exchange_adapter, now)
    _record_run(session_factory, now, progress, error=None)
    outcome = progress.outcome()
    logger.info("scan_finished", **outcome.__dict__)
    return outcome


def _record_equity_snapshots(session_factory: sessionmaker[Session], now: datetime) -> None:
    """One equity point per mode per pass: the dashboard's curve is drawn from these.

    A mode with no accounts writes nothing; a mode whose open positions cannot all be
    marked (missing hot candle) writes nothing rather than a dishonest value.
    """
    for mode in ("paper", "shadow"):
        with session_factory.begin() as session:
            books = account_books(session, mode)
            if not books:
                continue
            marks = mark_prices(session, books)
            figures = [account_figures(book, marks, now) for book in books]
            totals = dashboard_totals(figures)
            if totals.equity is None:
                logger.warning("scan_equity_snapshot_unmarked", mode=mode)
                continue
            record_account_snapshot(
                session,
                mode=mode,
                balances={"USDT": {"free": totals.free_cash, "locked": totals.committed_at_cost}},
                total_value_usdt=totals.equity,
                now=now,
            )


def _record_live_equity_snapshot(
    session_factory: sessionmaker[Session], exchange_adapter: ExchangeAdapter | None, now: datetime
) -> None:
    """One live equity point per pass from the exchange (fix wave 2) once live trading is
    configured and in play: a live-enabled strategy or an open live position. Taken while
    halted too, since a halt stops entries, not watching the money. Monitoring only: an
    exchange failure is logged and skips the point, never halts or fails the pass (the live
    stage of the same pass halts on the exchange where it matters)."""
    if exchange_adapter is None:
        return
    with session_factory() as session:
        if live_enabled_strategy(session) is None and not open_live_position_ids(session):
            return
        try:
            snapshot = record_live_equity_snapshot(session, exchange_adapter, now=now)
        except ExchangeError as error:
            logger.error("scan_live_equity_snapshot_failed", error=str(error))
            return
        logger.info("scan_live_equity_snapshot", equity=str(snapshot.total_value_usdt))


def needed_candle_pairs(session: Session) -> list[tuple[str, str]]:
    """(symbol, timeframe) for every live and shadow strategy, its BTC input, open positions.

    Open positions of every mode count even when their strategy no longer scans: a paused
    or retired strategy must not leave a position without its exits.
    """
    pairs: set[tuple[str, str]] = set()
    for strategy in scanned_strategies(session):
        spec = strategy_spec(strategy)
        pairs.update((symbol, spec.timeframe) for symbol in spec.symbols)
        if uses_btc_data(spec):
            pairs.add((BTC_SYMBOL, spec.timeframe))
    for position in open_positions(session, *TRADING_MODES):
        pairs.add((position.symbol, _position_timeframe(session, position.signal_id)))
    return sorted(pairs)


def manage_open_positions(
    session: Session,
    *,
    now: datetime,
    current_candle_open: CurrentCandleOpenLookup | None = None,
    minute_range: MinuteRangeLookup | None = None,
) -> int:
    """Closes each open paper or shadow position at the first candle that exits it.

    Closed candles are walked strictly in order from the position's fill candle on
    (evaluate_position_exits), so a pass after downtime books every exit retroactively at
    the price its candle implies (docs/execution-contract.md, 6). A fill candle entered
    after its open is judged on its post-entry minutes, which minute_range supplies
    (fill_candle_prices). When none exits and the walk reached the candle right before the
    one now trading, that candle's open decides the exits that fill at an open (time exit,
    gap through a level) in this pass, as the executor fills them before that open's
    entries; current_candle_open supplies it. When the open cannot be observed, the next
    pass books the same exit from the closed candle.
    """
    closed = 0
    for position in open_positions(session, *SIMULATED_MODES):
        timeframe = _position_timeframe(session, position.signal_id)
        exit_found = first_closed_candle_exit(session, position, timeframe, now, minute_range)
        if exit_found is None and current_candle_open is not None:
            exit_found = _exit_at_current_candle_open(
                session, position, timeframe, now, current_candle_open
            )
        if exit_found is None:
            continue
        decision, exit_candle_open_time = exit_found
        closed_position = close_position(
            session,
            position.id,
            market_price=decision.exit_price,
            exit_reason=decision.exit_reason,
            exit_candle_open_time=exit_candle_open_time,
            now=now,
            actor=SCANNER_ACTOR,
        )
        logger.info(
            "scan_position_closed",
            position_id=str(position.id),
            symbol=position.symbol,
            exit_reason=decision.exit_reason,
            market_price=str(decision.exit_price),
            realized_pnl=str(closed_position.realized_pnl),
            candle_open_time=exit_candle_open_time.isoformat(),
        )
        closed += 1
    return closed


def record_missed_signals(
    session: Session,
    strategy: Strategy,
    mode: TradingMode,
    *,
    now: datetime,
    funding_loader: FundingLoader | None = None,
    open_interest_loader: OpenInterestLoader | None = None,
    long_short_loader: LongShortLoader | None = None,
    equity_estimate: Decimal | None = None,
    max_order_notional: Decimal | None = None,
) -> int:
    """Records every missed_signal_drafts signal as created and expired; returns how many."""
    recorded = 0
    for draft in missed_signal_drafts(
        session,
        strategy,
        now=now,
        funding_loader=funding_loader,
        open_interest_loader=open_interest_loader,
        long_short_loader=long_short_loader,
        equity_estimate=equity_estimate,
        max_order_notional=max_order_notional,
    ):
        signal = _create_signal_from_draft(session, strategy, mode, draft)
        if signal is None:
            continue
        expire_missed_signal(session, signal.id, now=now, actor=SCANNER_ACTOR)
        recorded += 1
    return recorded


def mark_strategy_scanned(session: Session, strategy: Strategy, *, now: datetime) -> None:
    """Moves the strategy's scan cursor to the newest closed candle at now."""
    account = paper_account(session, strategy.id, for_update=True)
    if account is None:
        raise PaperTradingError(f"strategy {strategy.id} has no paper account to mark scanned")
    timeframe = strategy_spec(strategy).timeframe
    account.last_scanned_candle_open_time = containing_candle_open_time(
        now, timeframe
    ) - timeframe_duration(timeframe)


def binance_current_candle_open(client: httpx.Client) -> CurrentCandleOpenLookup:
    """The candle's open is the open of its first 1m kline, final once that minute began.

    A failed fetch is logged and returns None (domain rule 11): the exit is not lost, the
    next pass books it from the closed candle at the same open.
    """

    def lookup(symbol: str, timeframe: str, candle_open_time: datetime) -> Decimal | None:
        start = milliseconds_from_datetime(candle_open_time)
        try:
            rows = fetch_klines(client, symbol, start, start + MILLISECONDS_PER_MINUTE)
        # RuntimeError: the Binance client gave up after its transient-error retries.
        except (httpx.HTTPError, RuntimeError) as error:
            logger.error(
                "scan_current_candle_open_failed",
                symbol=symbol,
                timeframe=timeframe,
                candle_open_time=candle_open_time.isoformat(),
                error=f"{type(error).__name__}: {error}",
            )
            return None
        if not rows or int(str(rows[0][0])) != start:
            return None
        return Decimal(str(rows[0][1]))

    return lookup


def binance_minute_range(client: httpx.Client) -> MinuteRangeLookup:
    """The 1m klines of [start, end) aggregated, None unless every minute came back.

    A failed fetch is logged and returns None (domain rule 11): the caller then judges the
    fill candle whole, the pessimistic reading, and asks again on the next pass.
    """

    def lookup(symbol: str, start: datetime, end: datetime) -> CandlePrices | None:
        start_milliseconds = milliseconds_from_datetime(start)
        end_milliseconds = milliseconds_from_datetime(end)
        try:
            rows = fetch_klines(client, symbol, start_milliseconds, end_milliseconds)
            open_times = [int(str(row[0])) for row in rows]
            if open_times != list(
                range(start_milliseconds, end_milliseconds, MILLISECONDS_PER_MINUTE)
            ):
                logger.warning(
                    "scan_minute_range_incomplete",
                    symbol=symbol,
                    start=start.isoformat(),
                    end=end.isoformat(),
                    minutes=len(rows),
                )
                return None
            return CandlePrices(
                open=Decimal(str(rows[0][1])),
                high=max(Decimal(str(row[2])) for row in rows),
                low=min(Decimal(str(row[3])) for row in rows),
                close=Decimal(str(rows[-1][4])),
            )
        # RuntimeError: the Binance client gave up after its transient-error retries;
        # the others: a response that is not the klines it should be.
        except (httpx.HTTPError, RuntimeError, ValueError, IndexError, ArithmeticError) as error:
            logger.error(
                "scan_minute_range_failed",
                symbol=symbol,
                start=start.isoformat(),
                end=end.isoformat(),
                error=f"{type(error).__name__}: {error}",
            )
            return None

    return lookup


def _exit_at_current_candle_open(
    session: Session,
    position: Position,
    timeframe: str,
    now: datetime,
    current_candle_open: CurrentCandleOpenLookup,
) -> tuple[ExitDecision, datetime] | None:
    current_candle_open_time = containing_candle_open_time(now, timeframe)
    if current_candle_open_time <= position.entry_candle_open_time:
        return None
    previous_candle_open_time = current_candle_open_time - timeframe_duration(timeframe)
    if latest_hot_candle_open_time(session, position.symbol, timeframe) != (
        previous_candle_open_time
    ):
        return None
    open_price = current_candle_open(position.symbol, timeframe, current_candle_open_time)
    if open_price is None:
        return None
    decision = evaluate_exit_at_open(position, current_candle_open_time, open_price)
    if decision is None:
        return None
    return decision, current_candle_open_time


def _run_stages(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    market_config: MarketConfig,
    settings: Settings,
    now: datetime,
    progress: _ScanProgress,
    exchange_adapter: ExchangeAdapter | None,
    notifier: TelegramNotifier | None,
) -> None:
    with session_factory.begin() as session:
        pairs = needed_candle_pairs(session)
    logger.info("scan_pairs", pairs=[f"{symbol} {timeframe}" for symbol, timeframe in pairs])

    for symbol, timeframe in pairs:
        if symbol not in market_config.symbols:
            logger.warning("scan_symbol_outside_universe", symbol=symbol)
        with session_factory.begin() as session:
            added = update_hot_candles(session, client, symbol, timeframe, now=now)
        progress.candles_added += added
        logger.info("scan_hot_candles_updated", symbol=symbol, timeframe=timeframe, added=added)

    minute_range = binance_minute_range(client)
    with session_factory.begin() as session:
        progress.signals_expired = expire_stale_signals(session, now=now, actor=SCANNER_ACTOR)
    logger.info("scan_signals_expired", count=progress.signals_expired)

    with session_factory.begin() as session:
        progress.positions_closed = manage_open_positions(
            session,
            now=now,
            current_candle_open=binance_current_candle_open(client),
            minute_range=minute_range,
        )
    logger.info("scan_positions_managed", closed=progress.positions_closed)

    _run_live_stage(session_factory, exchange_adapter, now, progress, notifier, minute_range)

    with session_factory.begin() as session:
        strategy_ids = [strategy.id for strategy in scanned_strategies(session)]
        live_strategy = live_enabled_strategy(session)
        live_strategy_id = None if live_strategy is None else live_strategy.id

    def funding_loader(symbol: str) -> pd.DataFrame:
        return fetch_recent_funding(client, symbol)

    # One fetch per symbol per pass: the windows are weeks of 5-minute rows (many pages), and
    # catching up missed candles evaluates the same symbol once per candle.
    open_interest_by_symbol: dict[str, pd.DataFrame] = {}
    long_short_by_symbol: dict[str, pd.DataFrame] = {}

    def open_interest_loader(symbol: str) -> pd.DataFrame:
        if symbol not in open_interest_by_symbol:
            open_interest_by_symbol[symbol] = fetch_recent_open_interest(client, symbol, now)
        return open_interest_by_symbol[symbol]

    def long_short_loader(symbol: str) -> pd.DataFrame:
        if symbol not in long_short_by_symbol:
            long_short_by_symbol[symbol] = fetch_recent_long_short(client, symbol, now)
        return long_short_by_symbol[symbol]

    for strategy_id in strategy_ids:
        live_equity: Decimal | None = None
        live_order_cap: Decimal | None = None
        if strategy_id == live_strategy_id:
            live_equity = _live_equity_for_scan(
                session_factory, exchange_adapter, now, progress, notifier
            )
            if live_equity is None:
                continue
            live_order_cap = _live_order_notional_cap(settings)
        shadow_signal_ids: list[uuid.UUID] = []
        created: list[tuple[uuid.UUID, SignalDraft]] = []
        with session_factory.begin() as session:
            strategy = session.get(Strategy, strategy_id)
            if strategy is None or strategy.status not in SCANNED_STRATEGY_STATUSES:
                continue
            strategy_name = strategy.name
            mode = _signal_mode(strategy, live_strategy_id)
            open_paper_account(
                session,
                strategy,
                starting_cash=settings.paper_equity_usdt,
                now=now,
                actor=SCANNER_ACTOR,
            )
            progress.missed_signals_recorded += record_missed_signals(
                session,
                strategy,
                mode,
                now=now,
                funding_loader=funding_loader,
                open_interest_loader=open_interest_loader,
                long_short_loader=long_short_loader,
                equity_estimate=live_equity,
                max_order_notional=live_order_cap,
            )
            drafts = scan_strategy(
                session,
                strategy,
                now=now,
                funding_loader=funding_loader,
                open_interest_loader=open_interest_loader,
                long_short_loader=long_short_loader,
                equity_estimate=live_equity,
                max_order_notional=live_order_cap,
            )
            mark_strategy_scanned(session, strategy, now=now)
            for draft in drafts:
                signal = _create_signal_from_draft(session, strategy, mode, draft)
                if signal is None:
                    continue
                created.append((signal.id, draft))
                if mode == SHADOW_MODE:
                    progress.shadow_signals_created += 1
                    shadow_signal_ids.append(signal.id)
                elif mode == LIVE_MODE:
                    progress.live_signals_created += 1
                else:
                    progress.signals_created += 1
        # After the commit: never a message for a signal that rolled back, and never a slow
        # Telegram call while the transaction holds the paper account's row lock.
        record_signal_message_ids(
            session_factory, notify_signals_created(notifier, strategy_name, mode, created)
        )
        # After the signals commit, so a failed confirmation leaves them pending, not lost.
        for signal_id in shadow_signal_ids:
            outcome = _auto_confirm_shadow_signal(session_factory, client, signal_id, now=now)
            if outcome == "confirmed":
                progress.shadow_signals_confirmed += 1
            elif outcome == SKIPPED_FOR_CASH:
                progress.shadow_signals_skipped_for_cash += 1
        progress.strategies_evaluated += 1

    # Last, so the order-book fetches (5000 levels per symbol) never delay a shadow
    # confirmation's ticker price.
    progress.forward_metrics_captured = _capture_forward_metrics_best_effort(
        session_factory, client, market_config, now
    )
    _mark_signal_messages_best_effort(session_factory, notifier)
    if progress.live_failure is not None:
        raise progress.live_failure


def notify_signals_created(
    notifier: TelegramNotifier | None,
    strategy_name: str,
    mode: TradingMode,
    created: Sequence[tuple[uuid.UUID, SignalDraft]],
) -> dict[uuid.UUID, int]:
    """Paper and live signals wait for the human; shadow ones are confirmed by the scanner
    itself and are experimental noise to them, so they are never sent. Returns the Telegram
    message id of each signal whose announcement went out."""
    if notifier is None or mode == SHADOW_MODE:
        return {}
    message_ids: dict[uuid.UUID, int] = {}
    for signal_id, draft in created:
        message_id = notifier.send_returning_message_id(
            signal_created_message(
                draft.symbol, strategy_name, mode, draft.expires_at, notifier.public_url
            )
        )
        if message_id is not None:
            message_ids[signal_id] = message_id
    return message_ids


def notify_live_pass(notifier: TelegramNotifier | None, outcome: LivePassOutcome) -> None:
    """What the live stage found on the account outside the engine; halts go separately."""
    if notifier is None:
        return
    for order in outcome.unknown_orders:
        notifier.send(
            live_unknown_order_message(
                order.symbol,
                order.client_order_id,
                order.side,
                order.order_type,
                order.requested_quantity,
            )
        )
    for reduction in outcome.external_reductions:
        notifier.send(
            live_externally_reduced_message(
                reduction.symbol,
                reduction.reduced_quantity,
                reduction.remaining_quantity,
                reduction.closed,
            )
        )


def _record_live_failure(
    progress: _ScanProgress, error: LiveHaltSetError, notifier: TelegramNotifier | None
) -> None:
    if progress.live_failure is None:
        progress.live_failure = error
    if notifier is not None:
        notifier.send(live_halt_message(error.reason))


def _signal_mode(strategy: Strategy, live_strategy_id: uuid.UUID | None) -> TradingMode:
    if strategy.status == SHADOW_MODE:
        return SHADOW_MODE
    return LIVE_MODE if strategy.id == live_strategy_id else PAPER_MODE


def _run_live_stage(
    session_factory: sessionmaker[Session],
    exchange_adapter: ExchangeAdapter | None,
    now: datetime,
    progress: _ScanProgress,
    notifier: TelegramNotifier | None,
    minute_range: MinuteRangeLookup,
) -> None:
    """Reconciliation, exits and protection of live positions, settlement of expired live
    signals; runs while halted too, since a halt stops new entries only."""
    with session_factory() as session:
        if not live_work_exists(session):
            return
        halted = is_live_halted(session)
        if exchange_adapter is None:
            if halted:
                logger.warning("scan_live_stage_without_adapter_while_halted")
                return
            _halt_without_exchange_adapter(session, now, progress, notifier)
            return
        if halted:
            logger.warning("scan_live_stage_halted_entries_only")
        outcome = manage_live_positions(
            session, exchange_adapter, now=now, actor=SCANNER_ACTOR, minute_range=minute_range
        )
    for error in outcome.halts:
        logger.error("scan_live_stage_halted", halt_id=str(error.halt_id), reason=error.reason)
        _record_live_failure(progress, error, notifier)
    notify_live_pass(notifier, outcome)
    progress.live_signals_expired = outcome.signals_expired
    progress.live_entries_reconciled = outcome.entries_reconciled
    progress.live_positions_closed = outcome.positions_closed
    progress.live_intents_resolved = outcome.intents_resolved
    progress.live_unknown_orders = len(outcome.unknown_orders)
    progress.live_external_reductions = len(outcome.external_reductions)
    logger.info(
        "scan_live_positions_managed",
        signals_expired=outcome.signals_expired,
        entries_reconciled=outcome.entries_reconciled,
        positions_closed=outcome.positions_closed,
        intents_resolved=outcome.intents_resolved,
        unknown_orders=len(outcome.unknown_orders),
        external_reductions=len(outcome.external_reductions),
        halts=len(outcome.halts),
    )


def _live_equity_for_scan(
    session_factory: sessionmaker[Session],
    exchange_adapter: ExchangeAdapter | None,
    now: datetime,
    progress: _ScanProgress,
    notifier: TelegramNotifier | None,
) -> Decimal | None:
    """The real account's equity to draft live proposals on; None skips the live strategy
    (halted, or the estimate itself set the halt)."""
    with session_factory() as session:
        if is_live_halted(session):
            logger.warning("scan_live_strategy_skipped_halted")
            return None
        if exchange_adapter is None:
            _halt_without_exchange_adapter(session, now, progress, notifier)
            return None
        try:
            return estimate_live_equity(session, exchange_adapter, now=now, actor=SCANNER_ACTOR)
        except LiveHaltSetError as error:
            logger.error("scan_live_equity_halted", halt_id=str(error.halt_id), reason=error.reason)
            _record_live_failure(progress, error, notifier)
            return None


def _live_order_notional_cap(settings: Settings) -> Decimal | None:
    """The risk limits' per-order cap the live proposals are sized within (fix wave 1b).

    Unreadable limits are logged and leave the proposal uncapped: it is only the estimate
    shown to the human; the BUY itself loads the limits again and is capped (or denied)
    there.
    """
    try:
        return load_risk_limits(settings.risk_config_path).max_order_notional_usdt
    # ValueError: an invalid TOML file or limits that fail validation.
    except (OSError, ValueError) as error:
        logger.error(
            "scan_risk_limits_unavailable",
            path=str(settings.risk_config_path),
            error=f"{type(error).__name__}: {error}",
        )
        return None


def _halt_without_exchange_adapter(
    session: Session, now: datetime, progress: _ScanProgress, notifier: TelegramNotifier | None
) -> None:
    reason = (
        "live work exists but the scanner has no exchange adapter"
        " (KROK_BINANCE_API_KEY / KROK_BINANCE_API_SECRET not set)"
    )
    halt = set_live_halt(
        session, reason=reason, context={"stage": "scanner"}, now=now, actor=SCANNER_ACTOR
    )
    session.commit()
    logger.error("scan_live_halted_without_adapter", halt_id=str(halt.id))
    _record_live_failure(progress, LiveHaltSetError(halt.id, reason), notifier)


def _capture_forward_metrics_best_effort(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    market_config: MarketConfig,
    now: datetime,
) -> int:
    """Hourly open interest and depth for the whole universe; a failure is logged, not raised.

    Deliberately broad: the forward log is a side product (engine.marketdata.forward_metrics)
    and must never turn a good scanner pass into a failed one.
    """
    try:
        with session_factory.begin() as session:
            return capture_forward_metrics(session, client, market_config.symbols, now=now)
    except Exception as error:
        logger.error("scan_forward_metrics_failed", error=f"{type(error).__name__}: {error}")
        return 0


def _mark_signal_messages_best_effort(
    session_factory: sessionmaker[Session], notifier: TelegramNotifier | None
) -> None:
    """Expired and otherwise decided signals' messages (engine.notify.signal_messages).

    Deliberately broad, like the forward-metrics capture: a chat side channel must never
    turn a good scanner pass into a failed one.
    """
    try:
        marked = mark_decided_signal_messages(session_factory, notifier)
    except Exception as error:
        logger.error("scan_signal_messages_failed", error=f"{type(error).__name__}: {error}")
        return
    logger.info("scan_signal_messages_marked", count=marked)


def _create_signal_from_draft(
    session: Session, strategy: Strategy, mode: TradingMode, draft: SignalDraft
) -> Signal | None:
    signal = create_signal(
        session,
        strategy=strategy,
        mode=mode,
        symbol=draft.symbol,
        timeframe=draft.timeframe,
        signal_candle_open_time=draft.signal_candle_open_time,
        reference_price=draft.reference_price,
        proposed_quantity=draft.proposed_quantity,
        proposed_notional=draft.proposed_notional,
        stop_price=draft.stop_price,
        take_profit_price=draft.take_profit_price,
        expires_at=draft.expires_at,
        actor=SCANNER_ACTOR,
    )
    if signal is None:
        logger.info(
            "scan_signal_duplicate",
            strategy_id=str(strategy.id),
            mode=mode,
            symbol=draft.symbol,
            signal_candle_open_time=draft.signal_candle_open_time.isoformat(),
        )
        return None
    logger.info(
        "scan_signal_created",
        signal_id=str(signal.id),
        strategy_id=str(strategy.id),
        mode=mode,
        symbol=draft.symbol,
    )
    return signal


def _auto_confirm_shadow_signal(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    signal_id: uuid.UUID,
    *,
    now: datetime,
) -> ShadowConfirmOutcome:
    """Confirms a shadow signal at the current ticker price; "failed" leaves it pending.

    The account's other open positions are marked at their tickers too. A pending shadow
    signal is never retried: it expires at its normal deadline, an honest record that the
    scanner could not observe an entry price in time.
    """
    with session_factory.begin() as session:
        signal = session.get(Signal, signal_id)
        if signal is None:
            raise LookupError(f"shadow signal {signal_id} vanished right after its commit")
        symbol = signal.symbol
    # Raised out of the transaction below, so a failure rolls back whatever it began.
    try:
        with session_factory.begin() as session:
            market_price = fetch_ticker_price(client, symbol)
            outcome = confirm_signal(
                session,
                signal_id,
                market_price=market_price,
                mark_price=lambda marked_symbol: fetch_ticker_price(client, marked_symbol),
                now=now,
                actor=SCANNER_ACTOR,
            )
            entry = (
                None
                if isinstance(outcome, EntrySkipped)
                else (outcome.id, outcome.average_entry_price)
            )
    # RuntimeError: the Binance client gave up after its transient-error retries.
    except (httpx.HTTPError, RuntimeError) as error:
        logger.error(
            "scan_shadow_confirm_failed",
            signal_id=str(signal_id),
            symbol=symbol,
            stage="ticker",
            error=f"{type(error).__name__}: {error}",
        )
        return "failed"
    except PaperTradingError as error:
        logger.error(
            "scan_shadow_confirm_failed",
            signal_id=str(signal_id),
            symbol=symbol,
            stage="confirm",
            error=str(error),
        )
        return "failed"
    if entry is None:
        logger.info("scan_shadow_signal_skipped_for_cash", signal_id=str(signal_id), symbol=symbol)
        return SKIPPED_FOR_CASH
    position_id, fill_price = entry
    logger.info(
        "scan_shadow_signal_confirmed",
        signal_id=str(signal_id),
        position_id=str(position_id),
        symbol=symbol,
        market_price=str(market_price),
        fill_price=str(fill_price),
    )
    return "confirmed"


def _record_run(
    session_factory: sessionmaker[Session],
    now: datetime,
    progress: _ScanProgress,
    *,
    error: str | None,
) -> None:
    try:
        with session_factory.begin() as session:
            session.add(
                ScannerRun(
                    started_at=now,
                    finished_at=datetime.now(UTC),
                    candle_open_time=containing_candle_open_time(now, TRIGGER_TIMEFRAME)
                    - timedelta(milliseconds=timeframe_milliseconds(TRIGGER_TIMEFRAME)),
                    status="ok" if error is None else "failed",
                    strategies_evaluated=progress.strategies_evaluated,
                    # Every signal row the pass created, shadow and live ones included.
                    signals_created=progress.signals_created
                    + progress.shadow_signals_created
                    + progress.live_signals_created,
                    error=error,
                )
            )
    except SQLAlchemyError as record_error:
        logger.error("scan_run_not_recorded", error=str(record_error), scan_error=error)
        if error is None:
            raise


def _position_timeframe(session: Session, signal_id: uuid.UUID) -> str:
    signal = session.get(Signal, signal_id)
    if signal is None:
        raise LookupError(f"position references missing signal {signal_id}")
    return signal.timeframe
