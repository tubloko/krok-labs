"""Money dashboard figures over the per-strategy simulated accounts (docs/decisions.md,
2026-11-08 dashboard v1). Loading is at the edges; the arithmetic is pure functions.

One mode at a time: an account counts only in its own mode, and so do the positions read
for it, so a shadow account never reaches a paper figure and vice versa.

Open positions are marked at the newest hot candle close of their (symbol, signal
timeframe), the mark the positions screen uses. When any open position of an account has
no hot candle, the account's marked figures (market value, equity, unrealized PnL) are
None rather than silently falling back to cost, and every total built from them is None.

Live (fix wave 2) has no simulated account: its cash and equity are the newest live
account snapshot the scanner records from the exchange each pass (as_of says when), its
PnL comes from the live positions, and its deposits from live_deposits. Paper-account
concepts (starting cash, per-strategy cash) do not exist there and are never invented.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from engine.db.live import LIVE_MODE, live_deposits_total
from engine.db.models import (
    AccountSnapshot,
    LiveDeposit,
    PaperAccount,
    Position,
    ResearchRun,
    Signal,
    Strategy,
)
from engine.db.trading import latest_hot_candle_close
from engine.research.validation.checks import TRAIN_BACKTEST
from engine.trading.live import LIVE_QUOTE_ASSET

MAXIMUM_EQUITY_CURVE_POINTS: Final = 500
MICROSECONDS_PER_HOUR: Final = Decimal(3_600_000_000)
MICROSECONDS_PER_DAY: Final = Decimal(86_400_000_000)

MarkKey = tuple[str, str]


@dataclass(frozen=True)
class BookedPosition:
    position: Position
    timeframe: str


@dataclass(frozen=True)
class AccountBook:
    account: PaperAccount
    strategy_name: str
    strategy_status: str
    positions: Sequence[BookedPosition]


@dataclass(frozen=True)
class StrategyFigures:
    strategy_id: uuid.UUID
    strategy_name: str
    strategy_status: str
    # Entry notional + entry fee of the open positions: what they took out of cash (the
    # remainder's notional alone once a partial sale has booked the fees into realized PnL).
    open_cost: Decimal
    open_market_value: Decimal | None
    realized_pnl: Decimal
    unrealized_pnl: Decimal | None
    closed_trade_count: int
    win_rate: Decimal | None
    average_hold_hours: Decimal | None
    utilization_fraction: Decimal | None
    return_per_dollar_day: Decimal | None


@dataclass(frozen=True)
class AccountFigures(StrategyFigures):
    starting_cash: Decimal
    cash: Decimal

    @property
    def equity(self) -> Decimal | None:
        return None if self.open_market_value is None else self.cash + self.open_market_value


@dataclass(frozen=True)
class LiveStrategyBook:
    strategy_id: uuid.UUID
    strategy_name: str
    strategy_status: str
    positions: Sequence[BookedPosition]


@dataclass(frozen=True)
class LiveSummary:
    """equity and free_cash are the newest live snapshot's (taken at as_of), committed is
    their difference: the open live positions at the tickers of that moment. The PnL
    figures are the live positions' own, marked like the paper ones. deposits_total is None
    while no deposit is recorded, and trading_pnl with it: without the money put in, the
    equity says nothing about trading."""

    as_of: datetime | None
    equity: Decimal | None
    free_cash: Decimal | None
    committed_at_cost: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal | None
    deposits_total: Decimal | None

    @property
    def committed(self) -> Decimal | None:
        if self.equity is None or self.free_cash is None:
            return None
        return self.equity - self.free_cash

    @property
    def trading_pnl(self) -> Decimal | None:
        if self.equity is None or self.deposits_total is None:
            return None
        return self.equity - self.deposits_total


@dataclass(frozen=True)
class DashboardTotals:
    equity: Decimal | None
    free_cash: Decimal
    committed: Decimal | None
    committed_at_cost: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal | None
    deposits_total: Decimal

    @property
    def trading_pnl(self) -> Decimal | None:
        return None if self.equity is None else self.equity - self.deposits_total


def account_books(session: Session, mode: str) -> list[AccountBook]:
    """The mode's accounts by strategy name, each with its strategy's positions in that mode."""
    accounts = session.execute(
        select(PaperAccount, Strategy.name, Strategy.status)
        .join(Strategy, Strategy.id == PaperAccount.strategy_id)
        .where(PaperAccount.mode == mode)
        .order_by(Strategy.name, Strategy.id)
    ).all()
    positions_by_strategy: dict[uuid.UUID, list[BookedPosition]] = {}
    for position, timeframe in session.execute(
        select(Position, Signal.timeframe)
        .join(Signal, Signal.id == Position.signal_id)
        .where(
            Position.mode == mode,
            Position.strategy_id.in_([account.strategy_id for account, _, _ in accounts]),
        )
        .order_by(Position.opened_at, Position.id)
    ):
        positions_by_strategy.setdefault(position.strategy_id, []).append(
            BookedPosition(position=position, timeframe=timeframe)
        )
    return [
        AccountBook(
            account=account,
            strategy_name=name,
            strategy_status=status,
            positions=positions_by_strategy.get(account.strategy_id, []),
        )
        for account, name, status in accounts
    ]


def mark_prices(
    session: Session, books: Sequence[AccountBook | LiveStrategyBook]
) -> dict[MarkKey, Decimal | None]:
    keys = {
        (booked.position.symbol, booked.timeframe)
        for book in books
        for booked in book.positions
        if booked.position.status == "open"
    }
    return {key: latest_hot_candle_close(session, *key) for key in keys}


def live_strategy_books(session: Session) -> list[LiveStrategyBook]:
    """Every strategy that ever held a live position, by name, with its live positions."""
    rows = session.execute(
        select(Position, Signal.timeframe, Strategy.name, Strategy.status)
        .join(Signal, Signal.id == Position.signal_id)
        .join(Strategy, Strategy.id == Position.strategy_id)
        .where(Position.mode == LIVE_MODE)
        .order_by(Strategy.name, Strategy.id, Position.opened_at, Position.id)
    ).all()
    strategies: dict[uuid.UUID, tuple[str, str]] = {}
    positions_by_strategy: dict[uuid.UUID, list[BookedPosition]] = {}
    for position, timeframe, name, status in rows:
        strategies[position.strategy_id] = (name, status)
        positions_by_strategy.setdefault(position.strategy_id, []).append(
            BookedPosition(position=position, timeframe=timeframe)
        )
    return [
        LiveStrategyBook(strategy_id, name, status, positions_by_strategy[strategy_id])
        for strategy_id, (name, status) in strategies.items()
    ]


def latest_live_snapshot(session: Session) -> AccountSnapshot | None:
    return session.scalars(
        select(AccountSnapshot)
        .where(AccountSnapshot.mode == LIVE_MODE)
        .order_by(AccountSnapshot.taken_at.desc(), AccountSnapshot.id.desc())
        .limit(1)
    ).first()


def live_dashboard_available(session: Session) -> bool:
    """Whether there is any live money to show: a live snapshot, position or deposit."""
    queries = (
        select(AccountSnapshot.id).where(AccountSnapshot.mode == LIVE_MODE),
        select(Position.id).where(Position.mode == LIVE_MODE),
        select(LiveDeposit.id),
    )
    return any(session.scalar(query.limit(1)) is not None for query in queries)


def live_strategy_figures(
    book: LiveStrategyBook, marks: dict[MarkKey, Decimal | None], now: datetime
) -> StrategyFigures:
    """utilization_fraction is measured from the strategy's first live position, since a
    live strategy has no account of its own that opened."""
    return strategy_figures(
        book.strategy_id,
        book.strategy_name,
        book.strategy_status,
        book.positions,
        marks,
        since=min(booked.position.opened_at for booked in book.positions),
        now=now,
    )


def live_summary(session: Session, figures: Sequence[StrategyFigures]) -> LiveSummary:
    snapshot = latest_live_snapshot(session)
    free_cash_text = (
        None if snapshot is None else snapshot.balances.get(LIVE_QUOTE_ASSET, {}).get("free")
    )
    return LiveSummary(
        as_of=None if snapshot is None else snapshot.taken_at,
        equity=None if snapshot is None else snapshot.total_value_usdt,
        free_cash=None if free_cash_text is None else Decimal(free_cash_text),
        committed_at_cost=sum((figure.open_cost for figure in figures), Decimal(0)),
        realized_pnl=sum((figure.realized_pnl for figure in figures), Decimal(0)),
        unrealized_pnl=_sum_or_none([figure.unrealized_pnl for figure in figures]),
        deposits_total=live_deposits_total(session),
    )


def latest_train_profit_factors(
    session: Session, strategy_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Decimal | None]:
    """The profit factor of each strategy's newest train backtest; absent without one."""
    runs = session.execute(
        select(ResearchRun.strategy_id, ResearchRun.metrics)
        .where(
            ResearchRun.strategy_id.in_(strategy_ids),
            ResearchRun.metrics["check"].astext == TRAIN_BACKTEST,
        )
        .order_by(ResearchRun.strategy_id, ResearchRun.created_at.desc())
        .ext(distinct_on(ResearchRun.strategy_id))
    )
    return {
        strategy_id: _research_number(metrics.get("profit_factor")) for strategy_id, metrics in runs
    }


def equity_snapshots(session: Session, mode: str) -> list[tuple[datetime, Decimal]]:
    return [
        (taken_at, total_value)
        for taken_at, total_value in session.execute(
            select(AccountSnapshot.taken_at, AccountSnapshot.total_value_usdt)
            .where(AccountSnapshot.mode == mode)
            .order_by(AccountSnapshot.taken_at, AccountSnapshot.id)
        )
    ]


def downsample[Point](points: Sequence[Point], limit: int) -> list[Point]:
    """At most limit points, evenly spaced by index, always keeping the first and the last."""
    if len(points) <= limit:
        return list(points)
    if limit < 2:
        raise ValueError(f"downsampling needs room for the first and last point, got {limit}")
    last_index = len(points) - 1
    return [points[step * last_index // (limit - 1)] for step in range(limit)]


def account_figures(
    book: AccountBook, marks: dict[MarkKey, Decimal | None], now: datetime
) -> AccountFigures:
    account = book.account
    figures = strategy_figures(
        account.strategy_id,
        book.strategy_name,
        book.strategy_status,
        book.positions,
        marks,
        since=account.opened_at,
        now=now,
    )
    return AccountFigures(
        **{field.name: getattr(figures, field.name) for field in fields(StrategyFigures)},
        starting_cash=account.starting_cash,
        cash=account.cash,
    )


def strategy_figures(
    strategy_id: uuid.UUID,
    strategy_name: str,
    strategy_status: str,
    positions: Sequence[BookedPosition],
    marks: dict[MarkKey, Decimal | None],
    *,
    since: datetime,
    now: datetime,
) -> StrategyFigures:
    """utilization_fraction = time with at least one open position inside [since, now] /
    (now - since), overlaps merged (never above 1). return_per_dollar_day = realized PnL of
    the closed trades / sum over them of (entry notional * days held). Hold time is
    opened_at to closed_at.

    realized_pnl also counts what an open live position realized from a partial sale
    (engine.trading.live); that position's fees are then inside its realized PnL, so its
    cost is the remaining notional alone. Paper positions realize only when they close.
    """
    open_positions = [booked for booked in positions if booked.position.status == "open"]
    closed = [booked.position for booked in positions if booked.position.status == "closed"]

    open_cost = sum((_open_cost(booked.position) for booked in open_positions), Decimal(0))
    position_marks = [
        (booked.position, marks.get((booked.position.symbol, booked.timeframe)))
        for booked in open_positions
    ]
    open_market_value: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    if all(mark is not None for _, mark in position_marks):
        open_market_value = sum(
            (position.quantity * mark for position, mark in position_marks if mark is not None),
            Decimal(0),
        )
        unrealized_pnl = open_market_value - open_cost

    closed_realized_pnl = sum((_realized(position) for position in closed), Decimal(0))
    realized_while_open = sum(
        (
            booked.position.realized_pnl
            for booked in open_positions
            if booked.position.realized_pnl is not None
        ),
        Decimal(0),
    )
    hold_microseconds = [_microseconds(_held(position)) for position in closed]
    win_count = sum(1 for position in closed if _realized(position) > 0)
    dollar_days = sum(
        (
            position.quantity * position.average_entry_price * held / MICROSECONDS_PER_DAY
            for position, held in zip(closed, hold_microseconds, strict=True)
        ),
        Decimal(0),
    )

    measured_span = _microseconds(now - since)
    position_time = _microseconds(
        _union_open_time([booked.position for booked in positions], since, now)
    )
    return StrategyFigures(
        strategy_id=strategy_id,
        strategy_name=strategy_name,
        strategy_status=strategy_status,
        open_cost=open_cost,
        open_market_value=open_market_value,
        realized_pnl=closed_realized_pnl + realized_while_open,
        unrealized_pnl=unrealized_pnl,
        closed_trade_count=len(closed),
        win_rate=Decimal(win_count) / len(closed) if closed else None,
        average_hold_hours=(
            Decimal(sum(hold_microseconds)) / len(closed) / MICROSECONDS_PER_HOUR
            if closed
            else None
        ),
        utilization_fraction=(
            Decimal(position_time) / measured_span if measured_span > 0 else None
        ),
        return_per_dollar_day=closed_realized_pnl / dollar_days if dollar_days > 0 else None,
    )


def dashboard_totals(figures: Sequence[AccountFigures]) -> DashboardTotals:
    market_values = [account.open_market_value for account in figures]
    unrealized = [account.unrealized_pnl for account in figures]
    free_cash = sum((account.cash for account in figures), Decimal(0))
    committed = _sum_or_none(market_values)
    return DashboardTotals(
        equity=None if committed is None else free_cash + committed,
        free_cash=free_cash,
        committed=committed,
        committed_at_cost=sum((account.open_cost for account in figures), Decimal(0)),
        realized_pnl=sum((account.realized_pnl for account in figures), Decimal(0)),
        unrealized_pnl=_sum_or_none(unrealized),
        deposits_total=sum((account.starting_cash for account in figures), Decimal(0)),
    )


def _sum_or_none(values: Sequence[Decimal | None]) -> Decimal | None:
    total = Decimal(0)
    for value in values:
        if value is None:
            return None
        total += value
    return total


def _open_cost(position: Position) -> Decimal:
    notional = position.quantity * position.average_entry_price
    return notional if position.realized_pnl is not None else notional + position.fees_total


def _realized(position: Position) -> Decimal:
    if position.realized_pnl is None:
        raise ValueError(f"closed position {position.id} has no realized pnl")
    return position.realized_pnl


def _held(position: Position) -> timedelta:
    if position.closed_at is None:
        raise ValueError(f"closed position {position.id} has no closed_at")
    return position.closed_at - position.opened_at


def _union_open_time(
    positions: Sequence[Position], account_opened_at: datetime, now: datetime
) -> timedelta:
    """Time with at least one position open ("share of time in positions", decisions.md):
    overlapping holdings are merged, so the fraction never exceeds 1."""
    intervals = []
    for position in positions:
        start = max(position.opened_at, account_opened_at)
        end = now if position.closed_at is None else min(position.closed_at, now)
        if end > start:
            intervals.append((start, end))
    total = timedelta(0)
    merged_end: datetime | None = None
    for start, end in sorted(intervals):
        if merged_end is None or start > merged_end:
            total += end - start
            merged_end = end
        elif end > merged_end:
            total += end - merged_end
            merged_end = end
    return total


def _microseconds(duration: timedelta) -> int:
    return duration // timedelta(microseconds=1)


def _research_number(value: object) -> Decimal | None:
    """Research metrics are JSON floats (domain rule 1 lets research use float); the
    reference crosses into Decimal through its shortest repr, never its binary expansion."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return Decimal(str(value))
