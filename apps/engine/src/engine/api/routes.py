import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from engine.api.dependencies import (
    Clock,
    PriceLookup,
    RiskLimitsLoader,
    get_clock,
    get_exchange_adapter,
    get_notifier,
    get_price_lookup,
    get_risk_limits_loader,
    get_session,
    get_session_factory,
    get_settings,
)
from engine.api.schemas import (
    AiSpend,
    DashboardAccount,
    DashboardMode,
    DashboardModes,
    DashboardStrategies,
    DashboardStrategy,
    DashboardSummary,
    EquityCurve,
    EquityPoint,
    Health,
    LastScan,
    PositionItem,
    PositionStatus,
    Release,
    ResearchFunnel,
    SignalItem,
    SignalStatus,
    StrategyItem,
    StrategyStatusChange,
    decimal_text,
    optional_decimal_text,
)
from engine.db.dashboard import (
    MAXIMUM_EQUITY_CURVE_POINTS,
    AccountFigures,
    StrategyFigures,
    account_books,
    account_figures,
    dashboard_totals,
    downsample,
    equity_snapshots,
    latest_train_profit_factors,
    live_dashboard_available,
    live_strategy_books,
    live_strategy_figures,
    live_summary,
    mark_prices,
)
from engine.db.live import LIVE_MODE
from engine.db.models import Position, Signal
from engine.db.research import funnel_summary
from engine.db.strategies import StrategyNotFoundError, set_strategy_status
from engine.db.trading import (
    PositionRow,
    SignalRow,
    StrategyPaperStats,
    StrategyRow,
    latest_hot_candle_close,
    latest_scanner_run,
    paper_stats_by_strategy,
    position_for_ui,
    positions_for_ui,
    signal_for_ui,
    signals_for_ui,
    strategies_for_ui,
    strategy_for_ui,
)
from engine.exchange.adapter import ExchangeAdapter
from engine.notify.signal_messages import mark_signal_message
from engine.notify.telegram import TelegramNotifier
from engine.release import read_release_file
from engine.research.ai.budget import monthly_ai_spend_usd
from engine.settings import Settings
from engine.trading.live import (
    LiveEntryDenied,
    LiveEntryDeniedError,
    LiveTradingError,
    confirm_live_signal,
    skip_live_signal,
)
from engine.trading.paper import (
    SHADOW_MODE,
    EntrySkipped,
    PaperTradingError,
    SignalNotFoundError,
    confirm_signal,
    skip_signal,
)

logger = structlog.get_logger()

USER_ACTOR: Final = "user"
DEFAULT_LIST_LIMIT: Final = 50
MAXIMUM_LIST_LIMIT: Final = 500
NO_PAPER_POSITIONS: Final = StrategyPaperStats(0, 0, Decimal(0))

SessionDependency = Annotated[Session, Depends(get_session)]
SettingsDependency = Annotated[Settings, Depends(get_settings)]
ClockDependency = Annotated[Clock, Depends(get_clock)]
PriceLookupDependency = Annotated[PriceLookup, Depends(get_price_lookup)]
ExchangeAdapterDependency = Annotated[ExchangeAdapter | None, Depends(get_exchange_adapter)]
RiskLimitsLoaderDependency = Annotated[RiskLimitsLoader, Depends(get_risk_limits_loader)]
SessionFactoryDependency = Annotated[sessionmaker[Session], Depends(get_session_factory)]
NotifierDependency = Annotated[TelegramNotifier | None, Depends(get_notifier)]
ListLimit = Annotated[int, Query(ge=1, le=MAXIMUM_LIST_LIMIT)]

router = APIRouter(prefix="/v1")


@router.get("/health")
def health(session: SessionDependency, settings: SettingsDependency) -> Health:
    record = read_release_file(settings.release_file)
    release = (
        None
        if record is None
        else Release(commit=record.commit, dirty=record.dirty, deployed_at=record.deployed_at)
    )
    try:
        session.execute(text("SELECT 1"))
        latest_run = latest_scanner_run(session)
    except SQLAlchemyError as error:
        logger.warning("api_health_database_error", error=str(error))
        return Health(status="ok", database="error", last_scan=None, release=release)
    last_scan = (
        None
        if latest_run is None
        else LastScan(
            started_at=latest_run.started_at,
            status=latest_run.status,
            signals_created=latest_run.signals_created,
        )
    )
    return Health(status="ok", database="ok", last_scan=last_scan, release=release)


@router.get("/signals")
def list_signals(
    session: SessionDependency,
    clock: ClockDependency,
    status: SignalStatus | None = None,
    limit: ListLimit = DEFAULT_LIST_LIMIT,
) -> list[SignalItem]:
    now = clock()
    return [_signal_item(row, now) for row in signals_for_ui(session, status=status, limit=limit)]


@router.post("/signals/{signal_id}/confirm")
def confirm(
    signal_id: uuid.UUID,
    session: SessionDependency,
    clock: ClockDependency,
    price_lookup: PriceLookupDependency,
    exchange_adapter: ExchangeAdapterDependency,
    risk_limits: RiskLimitsLoaderDependency,
    background_tasks: BackgroundTasks,
    session_factory: SessionFactoryDependency,
    notifier: NotifierDependency,
) -> PositionItem:
    """Paper BUY at the current Binance price; 409 when the signal is no longer actionable.

    Also 409 when the strategy's paper account cannot fund the entry: the signal is then
    recorded (committed) as skipped_insufficient_cash before the error is returned.
    A live signal is a real order through engine.trading.live.confirm_live_signal instead:
    409 risk_denied (recorded) when the risk engine denies it, 502 live_halt_set when the
    exchange failed and the live halt was set.

    After a BUY the signal's Telegram announcement is marked once the response is out
    (engine.notify.signal_messages); a refused BUY's is left to the next scanner pass.
    """
    # The symbol as a plain column, not the Signal row: confirm_signal must load the signal
    # itself, under lock.
    found = session.execute(
        select(Signal.symbol, Signal.mode).where(Signal.id == signal_id)
    ).one_or_none()
    if found is None:
        raise SignalNotFoundError(f"no signal with id {signal_id}")
    symbol, mode = found
    _refuse_shadow_signal(signal_id, mode, action="confirm")
    if mode == LIVE_MODE:
        session.rollback()
        live_position = _confirm_live(session, signal_id, clock(), exchange_adapter, risk_limits)
        background_tasks.add_task(mark_signal_message, session_factory, notifier, signal_id)
        return _position_response(session, live_position)
    market_price = price_lookup(symbol)
    position = confirm_signal(
        session,
        signal_id,
        market_price=market_price,
        mark_price=price_lookup,
        now=clock(),
        actor=USER_ACTOR,
    )
    session.commit()
    if isinstance(position, EntrySkipped):
        logger.info(
            "api_signal_skipped_for_cash",
            signal_id=str(signal_id),
            commitment=str(position.commitment),
            free_cash=str(position.free_cash),
        )
        raise PaperTradingError(
            f"signal {signal_id} skipped: the paper account's free cash {position.free_cash}"
            f" cannot fund the commitment {position.commitment}"
        )
    logger.info(
        "api_signal_confirmed",
        signal_id=str(signal_id),
        position_id=str(position.id),
        market_price=str(market_price),
        fill_price=str(position.average_entry_price),
    )
    background_tasks.add_task(mark_signal_message, session_factory, notifier, signal_id)
    return _position_response(session, position)


@router.post("/signals/{signal_id}/skip")
def skip(
    signal_id: uuid.UUID,
    session: SessionDependency,
    clock: ClockDependency,
    exchange_adapter: ExchangeAdapterDependency,
    background_tasks: BackgroundTasks,
    session_factory: SessionFactoryDependency,
    notifier: NotifierDependency,
) -> SignalItem:
    """A live signal is skipped only once the exchange confirms no entry order of it exists;
    otherwise it is reconciled as confirmed, which the returned signal shows."""
    now = clock()
    mode = session.scalar(select(Signal.mode).where(Signal.id == signal_id))
    _refuse_shadow_signal(signal_id, mode, action="skip")
    if mode == LIVE_MODE:
        session.rollback()
        skip_live_signal(
            session, _require_adapter(exchange_adapter), signal_id, now=now, actor=USER_ACTOR
        )
    else:
        skip_signal(session, signal_id, now=now, actor=USER_ACTOR)
    session.commit()
    logger.info("api_signal_skipped", signal_id=str(signal_id))
    background_tasks.add_task(mark_signal_message, session_factory, notifier, signal_id)
    row = signal_for_ui(session, signal_id)
    if row is None:
        raise SignalNotFoundError(f"no signal with id {signal_id}")
    return _signal_item(row, now)


@router.get("/positions")
def list_positions(
    session: SessionDependency,
    status: PositionStatus | None = None,
    limit: ListLimit = DEFAULT_LIST_LIMIT,
) -> list[PositionItem]:
    last_prices: dict[tuple[str, str], Decimal | None] = {}
    items = []
    for row in positions_for_ui(session, status=status, limit=limit):
        last_price = None
        if row.position.status == "open":
            pair = (row.position.symbol, row.timeframe)
            if pair not in last_prices:
                last_prices[pair] = latest_hot_candle_close(session, *pair)
            last_price = last_prices[pair]
        items.append(_position_item(row, last_price=last_price))
    return items


@router.get("/strategies")
def list_strategies(session: SessionDependency) -> list[StrategyItem]:
    stats = paper_stats_by_strategy(session)
    return [
        _strategy_item(row, stats.get(row.strategy.id, NO_PAPER_POSITIONS))
        for row in strategies_for_ui(session)
    ]


@router.post("/strategies/{strategy_id}/status")
def change_strategy_status(
    strategy_id: uuid.UUID, change: StrategyStatusChange, session: SessionDependency
) -> StrategyItem:
    """409 with the lifecycle rule when the transition is not allowed."""
    strategy = set_strategy_status(
        session, strategy_id, change.to, actor=USER_ACTOR, paper_test=change.paper_test
    )
    session.commit()
    logger.info(
        "api_strategy_status_changed",
        strategy_id=str(strategy.id),
        status=change.to,
        paper_test=change.paper_test,
    )
    row = strategy_for_ui(session, strategy_id)
    if row is None:
        raise StrategyNotFoundError(f"no strategy with id {strategy_id}")
    stats = paper_stats_by_strategy(session).get(strategy_id, NO_PAPER_POSITIONS)
    return _strategy_item(row, stats)


@router.get("/research/funnel")
def research_funnel(
    session: SessionDependency, settings: SettingsDependency, clock: ClockDependency
) -> ResearchFunnel:
    counts = funnel_summary(session)
    spent = monthly_ai_spend_usd(session, clock())
    cap = settings.ai_monthly_budget_usd
    return ResearchFunnel(
        counts=counts,
        total=sum(counts.values()),
        ai_spend=AiSpend(
            month_to_date_usd=decimal_text(spent),
            monthly_cap_usd=decimal_text(cap),
            remaining_usd=decimal_text(cap - spent),
        ),
    )


@router.get("/dashboard/modes")
def dashboard_modes(session: SessionDependency) -> DashboardModes:
    simulated: list[DashboardMode] = ["paper", "shadow"]
    live: list[DashboardMode] = ["live"] if live_dashboard_available(session) else []
    return DashboardModes(modes=simulated + live)


@router.get("/dashboard/summary")
def dashboard_summary(
    session: SessionDependency, clock: ClockDependency, mode: DashboardMode = "paper"
) -> DashboardSummary:
    if mode == LIVE_MODE:
        return _live_dashboard_summary(session, clock())
    figures = _account_figures(session, mode, clock())
    totals = dashboard_totals(figures)
    return DashboardSummary(
        mode=mode,
        as_of=None,
        equity=optional_decimal_text(totals.equity),
        free_cash=decimal_text(totals.free_cash),
        committed=optional_decimal_text(totals.committed),
        committed_at_cost=decimal_text(totals.committed_at_cost),
        realized_pnl=decimal_text(totals.realized_pnl),
        unrealized_pnl=optional_decimal_text(totals.unrealized_pnl),
        deposits_total=decimal_text(totals.deposits_total),
        trading_pnl=optional_decimal_text(totals.trading_pnl),
        accounts=[
            DashboardAccount(
                strategy_id=account.strategy_id,
                strategy_name=account.strategy_name,
                status=account.strategy_status,
                cash=decimal_text(account.cash),
                equity=optional_decimal_text(account.equity),
                realized_pnl=decimal_text(account.realized_pnl),
                unrealized_pnl=optional_decimal_text(account.unrealized_pnl),
                closed_trade_count=account.closed_trade_count,
            )
            for account in figures
        ],
    )


@router.get("/dashboard/equity-curve")
def dashboard_equity_curve(
    session: SessionDependency, mode: DashboardMode = "paper"
) -> EquityCurve:
    points = downsample(equity_snapshots(session, mode), MAXIMUM_EQUITY_CURVE_POINTS)
    return EquityCurve(
        mode=mode,
        points=[
            EquityPoint(taken_at=taken_at, equity=decimal_text(equity))
            for taken_at, equity in points
        ],
    )


@router.get("/dashboard/strategies")
def dashboard_strategies(
    session: SessionDependency, clock: ClockDependency, mode: DashboardMode = "paper"
) -> DashboardStrategies:
    figures: Sequence[StrategyFigures] = (
        _live_strategy_figures(session, clock())
        if mode == LIVE_MODE
        else _account_figures(session, mode, clock())
    )
    profit_factors = latest_train_profit_factors(
        session, [strategy.strategy_id for strategy in figures]
    )
    return DashboardStrategies(
        mode=mode,
        strategies=[
            DashboardStrategy(
                strategy_id=strategy.strategy_id,
                strategy_name=strategy.strategy_name,
                status=strategy.strategy_status,
                closed_trade_count=strategy.closed_trade_count,
                win_rate=optional_decimal_text(strategy.win_rate),
                realized_pnl=decimal_text(strategy.realized_pnl),
                unrealized_pnl=optional_decimal_text(strategy.unrealized_pnl),
                average_hold_hours=optional_decimal_text(strategy.average_hold_hours),
                utilization_fraction=optional_decimal_text(strategy.utilization_fraction),
                actual_return_per_dollar_day=optional_decimal_text(strategy.return_per_dollar_day),
                train_profit_factor=optional_decimal_text(profit_factors.get(strategy.strategy_id)),
            )
            for strategy in figures
        ],
    )


def _account_figures(session: Session, mode: str, now: datetime) -> list[AccountFigures]:
    books = account_books(session, mode)
    marks = mark_prices(session, books)
    return [account_figures(book, marks, now) for book in books]


def _live_strategy_figures(session: Session, now: datetime) -> list[StrategyFigures]:
    books = live_strategy_books(session)
    marks = mark_prices(session, books)
    return [live_strategy_figures(book, marks, now) for book in books]


def _live_dashboard_summary(session: Session, now: datetime) -> DashboardSummary:
    summary = live_summary(session, _live_strategy_figures(session, now))
    return DashboardSummary(
        mode=LIVE_MODE,
        as_of=summary.as_of,
        equity=optional_decimal_text(summary.equity),
        free_cash=optional_decimal_text(summary.free_cash),
        committed=optional_decimal_text(summary.committed),
        committed_at_cost=decimal_text(summary.committed_at_cost),
        realized_pnl=decimal_text(summary.realized_pnl),
        unrealized_pnl=optional_decimal_text(summary.unrealized_pnl),
        deposits_total=optional_decimal_text(summary.deposits_total),
        trading_pnl=optional_decimal_text(summary.trading_pnl),
        accounts=[],
    )


def _signal_item(row: SignalRow, now: datetime) -> SignalItem:
    signal = row.signal
    return SignalItem(
        id=signal.id,
        strategy_id=signal.strategy_id,
        strategy_name=row.strategy_name,
        symbol=signal.symbol,
        timeframe=signal.timeframe,
        mode=signal.mode,
        status=signal.status,
        reference_price=decimal_text(signal.reference_price),
        proposed_quantity=decimal_text(signal.proposed_quantity),
        proposed_notional=decimal_text(signal.proposed_notional),
        stop_price=decimal_text(signal.stop_price),
        take_profit_price=optional_decimal_text(signal.take_profit_price),
        signal_candle_open_time=signal.signal_candle_open_time,
        created_at=row.created_at,
        expires_at=signal.expires_at,
        decided_at=signal.decided_at,
        actionable=signal.mode != SHADOW_MODE
        and signal.status == "pending"
        and now < signal.expires_at,
    )


def _position_item(row: PositionRow, *, last_price: Decimal | None) -> PositionItem:
    """unrealized_pnl marks an open position at last_price after the fees paid so far
    (the entry fee); the exit fee is not anticipated, so realized pnl will be lower by it."""
    position = row.position
    unrealized_pnl = (
        None
        if last_price is None
        else (last_price - position.average_entry_price) * position.quantity - position.fees_total
    )
    return PositionItem(
        id=position.id,
        strategy_id=position.strategy_id,
        strategy_name=row.strategy_name,
        signal_id=position.signal_id,
        symbol=position.symbol,
        timeframe=row.timeframe,
        mode=position.mode,
        status=position.status,
        quantity=decimal_text(position.quantity),
        average_entry_price=decimal_text(position.average_entry_price),
        stop_price=decimal_text(position.stop_price),
        take_profit_price=optional_decimal_text(position.take_profit_price),
        max_holding_until=position.max_holding_until,
        opened_at=position.opened_at,
        closed_at=position.closed_at,
        exit_reason=position.exit_reason,
        realized_pnl=optional_decimal_text(position.realized_pnl),
        fees_total=decimal_text(position.fees_total),
        last_price=optional_decimal_text(last_price),
        unrealized_pnl=optional_decimal_text(unrealized_pnl),
    )


def _strategy_item(row: StrategyRow, stats: StrategyPaperStats) -> StrategyItem:
    strategy = row.strategy
    return StrategyItem(
        id=strategy.id,
        name=strategy.name,
        status=strategy.status,
        timeframe=_text_or_none(strategy.spec.get("timeframe")),
        symbols=[str(symbol) for symbol in strategy.spec.get("symbols", [])],
        hypothesis_id=strategy.hypothesis_id,
        hypothesis_title=row.hypothesis_title,
        hypothesis_status=row.hypothesis_status,
        created_at=strategy.created_at,
        open_position_count=stats.open_position_count,
        closed_position_count=stats.closed_position_count,
        realized_pnl_total=decimal_text(stats.realized_pnl_total),
    )


def _confirm_live(
    session: Session,
    signal_id: uuid.UUID,
    now: datetime,
    exchange_adapter: ExchangeAdapter | None,
    risk_limits: RiskLimitsLoader,
) -> Position:
    outcome = confirm_live_signal(
        session,
        _require_adapter(exchange_adapter),
        signal_id,
        now=now,
        actor=USER_ACTOR,
        limits=risk_limits(),
    )
    if isinstance(outcome, LiveEntryDenied):
        raise LiveEntryDeniedError(
            f"signal {signal_id} denied by the risk engine ({outcome.rule}): {outcome.reason}"
        )
    logger.info(
        "api_live_signal_confirmed",
        signal_id=str(signal_id),
        position_id=str(outcome.id),
        fill_price=str(outcome.average_entry_price),
    )
    return outcome


def _require_adapter(exchange_adapter: ExchangeAdapter | None) -> ExchangeAdapter:
    if exchange_adapter is None:
        raise LiveTradingError(
            "live signals need the exchange: KROK_BINANCE_API_KEY and KROK_BINANCE_API_SECRET"
            " are not configured for the engine API"
        )
    return exchange_adapter


def _position_response(session: Session, position: Position) -> PositionItem:
    row = position_for_ui(session, position.id)
    if row is None:
        raise RuntimeError(f"position {position.id} vanished right after its commit")
    return _position_item(row, last_price=None)


def _refuse_shadow_signal(signal_id: uuid.UUID, mode: str | None, *, action: str) -> None:
    """Shadow signals are decided by the scanner alone; a human decision would taint them."""
    if mode == SHADOW_MODE:
        raise PaperTradingError(
            f"cannot {action} signal {signal_id}: shadow signals are confirmed by the scanner,"
            " never by hand"
        )


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None
