"""Keeps a signal's Telegram announcement in step with the signal: once the signal is
decided (bought, skipped, expired, or refused for cash or by the risk engine) its message
is edited in place to say so, so handled signals stand apart from pending ones in the chat.

The scanner records the announcement's message id right after sending it. The API marks
the message after a BUY or skip commits; each scanner pass marks a bounded batch of every
other decided signal whose message is still unmarked: expiries, refusals and any mark the
API could not make. telegram_marked_outcome is written only after Telegram accepted the
edit, and only while still null, so a mark is made once whatever restarts or races happen
(an identical second edit is accepted as "not modified").

Best effort like every notification (docs/decisions.md, 2026-11-10): the edit happens after
the decision committed and outside any transaction, a database error here is logged and
swallowed, and nothing here can fail a trading decision or a scanner pass.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

import structlog
from sqlalchemy import Select, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import Signal, Strategy
from engine.notify.telegram import (
    SIGNAL_OUTCOME_LABELS,
    NotifiedSignalMode,
    SignalOutcome,
    TelegramNotifier,
    signal_created_message,
    signal_marked_message,
)

logger = structlog.get_logger()

# Bounds the Telegram calls one scanner pass spends on marking; the rest wait a pass.
MARK_BATCH_SIZE: Final = 50
NOTIFIED_MODES: Final = ("paper", "live")


@dataclass(frozen=True)
class _MarkTarget:
    signal_id: uuid.UUID
    message_id: int
    outcome: SignalOutcome
    marked_text: str


def record_signal_message_ids(
    session_factory: sessionmaker[Session], message_ids: Mapping[uuid.UUID, int]
) -> None:
    """Never overwrites an id already recorded; a failure leaves the signal without one."""
    if not message_ids:
        return
    try:
        with session_factory.begin() as session:
            for signal_id, message_id in message_ids.items():
                session.execute(
                    update(Signal)
                    .where(Signal.id == signal_id, Signal.telegram_message_id.is_(None))
                    .values(telegram_message_id=message_id)
                )
    except SQLAlchemyError as error:
        logger.error(
            "signal_message_ids_not_recorded",
            signal_ids=[str(signal_id) for signal_id in message_ids],
            error=f"{type(error).__name__}: {error}",
        )


def mark_signal_message(
    session_factory: sessionmaker[Session], notifier: TelegramNotifier | None, signal_id: uuid.UUID
) -> bool:
    """True when this call wrote the signal's outcome into its message."""
    if notifier is None:
        return False
    try:
        with session_factory() as session:
            targets = _mark_targets(
                session, _unmarked_decided_signals().where(Signal.id == signal_id), notifier
            )
        return any(_mark(session_factory, notifier, target) for target in targets)
    except SQLAlchemyError as error:
        logger.error(
            "signal_message_mark_failed",
            signal_id=str(signal_id),
            error=f"{type(error).__name__}: {error}",
        )
        return False


def mark_decided_signal_messages(
    session_factory: sessionmaker[Session],
    notifier: TelegramNotifier | None,
    *,
    limit: int = MARK_BATCH_SIZE,
) -> int:
    """Marks up to limit unmarked messages of decided signals, newest decision first;
    returns how many. Stops at the first failed edit: Telegram is then most likely
    unreachable, and one timeout per pass is enough to learn that."""
    if notifier is None:
        return 0
    marked = 0
    try:
        with session_factory() as session:
            targets = _mark_targets(
                session,
                _unmarked_decided_signals()
                .order_by(Signal.decided_at.desc(), Signal.id)
                .limit(limit),
                notifier,
            )
        for target in targets:
            if not _mark(session_factory, notifier, target):
                logger.warning("signal_message_marking_paused", remaining=len(targets) - marked)
                break
            marked += 1
    except SQLAlchemyError as error:
        logger.error("signal_message_marking_failed", error=f"{type(error).__name__}: {error}")
    return marked


def _unmarked_decided_signals() -> Select[Signal, str]:
    return (
        select(Signal, Strategy.name)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .where(
            Signal.status != "pending",
            Signal.mode.in_(NOTIFIED_MODES),
            Signal.telegram_message_id.is_not(None),
            Signal.telegram_marked_outcome.is_(None),
        )
    )


def _mark_targets(
    session: Session, query: Select[Signal, str], notifier: TelegramNotifier
) -> list[_MarkTarget]:
    targets: list[_MarkTarget] = []
    for signal, strategy_name in session.execute(query):
        target = _mark_target(signal, strategy_name, notifier.public_url)
        if target is not None:
            targets.append(target)
    return targets


def _mark_target(signal: Signal, strategy_name: str, public_url: str | None) -> _MarkTarget | None:
    if (
        signal.telegram_message_id is None
        or signal.decided_at is None
        or signal.status not in SIGNAL_OUTCOME_LABELS
    ):
        return None
    outcome: SignalOutcome = signal.status
    mode: NotifiedSignalMode = "live" if signal.mode == "live" else "paper"
    created_message = signal_created_message(
        signal.symbol, strategy_name, mode, signal.expires_at, public_url
    )
    return _MarkTarget(
        signal_id=signal.id,
        message_id=signal.telegram_message_id,
        outcome=outcome,
        marked_text=signal_marked_message(created_message, outcome, signal.decided_at),
    )


def _mark(
    session_factory: sessionmaker[Session], notifier: TelegramNotifier, target: _MarkTarget
) -> bool:
    """Edits outside any transaction, so no row lock waits on Telegram. An uneditable
    message is recorded as marked too: asking again could never succeed."""
    edit_outcome = notifier.edit(target.message_id, target.marked_text)
    if edit_outcome == "failed":
        return False
    with session_factory.begin() as session:
        session.execute(
            update(Signal)
            .where(Signal.id == target.signal_id, Signal.telegram_marked_outcome.is_(None))
            .values(telegram_marked_outcome=target.outcome)
        )
    logger.info(
        "signal_message_marked",
        signal_id=str(target.signal_id),
        outcome=target.outcome,
        edited=edit_outcome == "edited",
    )
    return True
