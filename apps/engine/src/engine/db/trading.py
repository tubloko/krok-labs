"""Read queries over the trading tables: signals, positions, live strategies, scanner runs."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.db.models import (
    SIMULATED_MODES,
    AuditEvent,
    HotCandle,
    Hypothesis,
    Position,
    ScannerRun,
    Signal,
    Strategy,
)

SCANNED_STRATEGY_STATUSES: Final = ("live", "shadow")


@dataclass(frozen=True)
class SignalRow:
    signal: Signal
    strategy_name: str
    # Signals carry no creation column; the signal_created audit event is the record of it.
    created_at: datetime | None


@dataclass(frozen=True)
class PositionRow:
    position: Position
    strategy_name: str
    timeframe: str


@dataclass(frozen=True)
class StrategyRow:
    strategy: Strategy
    hypothesis_title: str
    hypothesis_status: str


@dataclass(frozen=True)
class StrategyPaperStats:
    open_position_count: int
    closed_position_count: int
    realized_pnl_total: Decimal


def pending_signals(session: Session, now: datetime) -> list[Signal]:
    """Pending and still actionable (not yet past expires_at), newest signal candle first."""
    return list(
        session.scalars(
            select(Signal)
            .where(Signal.status == "pending", Signal.expires_at > now)
            .order_by(Signal.signal_candle_open_time.desc(), Signal.id)
        )
    )


def signals_for_ui(session: Session, *, status: str | None, limit: int) -> list[SignalRow]:
    """Newest signal candle first, optionally one status only."""
    created_at = (
        select(func.min(AuditEvent.occurred_at))
        .where(
            AuditEvent.entity_type == "signal",
            AuditEvent.entity_id == Signal.id,
            AuditEvent.event_type == "signal_created",
        )
        .scalar_subquery()
    )
    query = (
        select(Signal, Strategy.name, created_at)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .order_by(Signal.signal_candle_open_time.desc(), Signal.id)
        .limit(limit)
    )
    if status is not None:
        query = query.where(Signal.status == status)
    return [
        SignalRow(signal=signal, strategy_name=name, created_at=created)
        for signal, name, created in session.execute(query)
    ]


def signal_for_ui(session: Session, signal_id: uuid.UUID) -> SignalRow | None:
    created_at = session.scalar(
        select(func.min(AuditEvent.occurred_at)).where(
            AuditEvent.entity_type == "signal",
            AuditEvent.entity_id == signal_id,
            AuditEvent.event_type == "signal_created",
        )
    )
    row = session.execute(
        select(Signal, Strategy.name)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .where(Signal.id == signal_id)
    ).one_or_none()
    if row is None:
        return None
    signal, name = row
    return SignalRow(signal=signal, strategy_name=name, created_at=created_at)


def open_positions(session: Session, *modes: str) -> list[Position]:
    return list(
        session.scalars(
            select(Position)
            .where(Position.status == "open", Position.mode.in_(modes))
            .order_by(Position.opened_at, Position.id)
        )
    )


def positions_for_ui(session: Session, *, status: str | None, limit: int) -> list[PositionRow]:
    """Most recently opened first, optionally one status only; timeframe is the signal's."""
    query = (
        select(Position, Strategy.name, Signal.timeframe)
        .join(Strategy, Strategy.id == Position.strategy_id)
        .join(Signal, Signal.id == Position.signal_id)
        .order_by(Position.opened_at.desc(), Position.id)
        .limit(limit)
    )
    if status is not None:
        query = query.where(Position.status == status)
    return [
        PositionRow(position=position, strategy_name=name, timeframe=timeframe)
        for position, name, timeframe in session.execute(query)
    ]


def position_for_ui(session: Session, position_id: uuid.UUID) -> PositionRow | None:
    row = session.execute(
        select(Position, Strategy.name, Signal.timeframe)
        .join(Strategy, Strategy.id == Position.strategy_id)
        .join(Signal, Signal.id == Position.signal_id)
        .where(Position.id == position_id)
    ).one_or_none()
    if row is None:
        return None
    position, name, timeframe = row
    return PositionRow(position=position, strategy_name=name, timeframe=timeframe)


def latest_hot_candle_close(session: Session, symbol: str, timeframe: str) -> Decimal | None:
    close: Decimal | None = session.scalar(
        select(HotCandle.close)
        .where(HotCandle.symbol == symbol, HotCandle.timeframe == timeframe)
        .order_by(HotCandle.open_time.desc())
        .limit(1)
    )
    return close


def latest_exit_candle_open_time(
    session: Session, strategy_id: uuid.UUID, symbol: str
) -> datetime | None:
    """The newest exit candle among the strategy's closed positions in symbol."""
    latest: datetime | None = session.scalar(
        select(func.max(Position.exit_candle_open_time)).where(
            Position.strategy_id == strategy_id,
            Position.symbol == symbol,
            Position.status == "closed",
        )
    )
    return latest


def position_held_at_close(
    session: Session, strategy_id: uuid.UUID, symbol: str, candle_open_time: datetime
) -> bool:
    """Whether the strategy held symbol at the close of the candle, in any mode."""
    held = session.scalar(
        select(func.count()).where(
            Position.strategy_id == strategy_id,
            Position.symbol == symbol,
            Position.entry_candle_open_time <= candle_open_time,
            (Position.status != "closed") | (Position.exit_candle_open_time > candle_open_time),
        )
    )
    return bool(held)


def live_strategies(session: Session) -> list[Strategy]:
    return list(
        session.scalars(
            select(Strategy).where(Strategy.status == "live").order_by(Strategy.created_at)
        )
    )


def scanned_strategies(session: Session) -> list[Strategy]:
    """Live strategies signal for the human; shadow strategies signal for the record only."""
    return list(
        session.scalars(
            select(Strategy)
            .where(Strategy.status.in_(SCANNED_STRATEGY_STATUSES))
            .order_by(Strategy.created_at, Strategy.id)
        )
    )


def strategies_for_ui(session: Session) -> list[StrategyRow]:
    """Newest first, each with its hypothesis title and status."""
    return [
        StrategyRow(strategy=strategy, hypothesis_title=title, hypothesis_status=status)
        for strategy, title, status in session.execute(
            select(Strategy, Hypothesis.title, Hypothesis.status)
            .join(Hypothesis, Hypothesis.id == Strategy.hypothesis_id)
            .order_by(Strategy.created_at.desc(), Strategy.id)
        )
    ]


def strategy_for_ui(session: Session, strategy_id: uuid.UUID) -> StrategyRow | None:
    row = session.execute(
        select(Strategy, Hypothesis.title, Hypothesis.status)
        .join(Hypothesis, Hypothesis.id == Strategy.hypothesis_id)
        .where(Strategy.id == strategy_id)
    ).one_or_none()
    if row is None:
        return None
    strategy, title, status = row
    return StrategyRow(strategy=strategy, hypothesis_title=title, hypothesis_status=status)


def paper_stats_by_strategy(session: Session) -> dict[uuid.UUID, StrategyPaperStats]:
    """Simulated (paper and shadow) positions; strategies without any are absent."""
    rows = session.execute(
        select(
            Position.strategy_id,
            func.count().filter(Position.status == "open"),
            func.count().filter(Position.status == "closed"),
            func.coalesce(func.sum(Position.realized_pnl).filter(Position.status == "closed"), 0),
        )
        .where(Position.mode.in_(SIMULATED_MODES))
        .group_by(Position.strategy_id)
    )
    return {
        strategy_id: StrategyPaperStats(
            open_position_count=open_count,
            closed_position_count=closed_count,
            realized_pnl_total=Decimal(realized_total or 0),
        )
        for strategy_id, open_count, closed_count, realized_total in rows
    }


def latest_scanner_run(session: Session) -> ScannerRun | None:
    return session.scalars(
        select(ScannerRun).order_by(ScannerRun.started_at.desc()).limit(1)
    ).first()
