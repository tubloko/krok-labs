"""Live trading state outside the order lifecycle: the live halt, live enablement, the
account lock and the order intents.

Live enablement is CLI-only (`engine live enable`), like the paper-test shortcut, and
limited to ONE strategy at a time: live trades the one real exchange account, and until
cross-strategy capital on that account is a deliberate decision, a single live strategy
keeps a small live pilot simple (docs/experiment-001-execution-fidelity.md). The partial
unique index uq_strategies_single_live_enabled backs the rule in the database.

The live account lock (live_account_lock) is a Postgres advisory lock that every live flow
holds from before its first row lock until it is done, across its own commits: two BUYs
can then never both pass the account-level risk checks, and a pass that reconciles an
order intent never races the send that intent announced.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import structlog
from sqlalchemy import Connection, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.models import (
    Fill,
    LiveDeposit,
    LiveHalt,
    LiveOrderIntent,
    Order,
    Position,
    Signal,
    Strategy,
)

logger = structlog.get_logger()

LIVE_MODE: Final = "live"
# The strategy status under which the scanner evaluates a strategy at all.
SCANNING_STATUS: Final = "live"
# One key for the one live account: "KROKLIVE" in ASCII, a stable arbitrary bigint.
LIVE_ACCOUNT_LOCK_KEY: Final = 0x4B524F4B4C495645


class LiveOrderIntentError(RuntimeError):
    """An intent for an order that was already sent and recorded: a lifecycle bug."""


@contextmanager
def live_account_lock(session: Session) -> Iterator[None]:
    """Holds the live account's advisory lock while the block runs; waits for it.

    The lock lives on a connection of its own, because the session commits (and so may
    return its connection to the pool) between exchange calls. A dead process loses its
    connection and with it the lock, so a crash never leaves the account locked.
    """
    bind = session.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind
    connection = engine.connect()
    try:
        connection.execute(select(func.pg_advisory_lock(LIVE_ACCOUNT_LOCK_KEY)))
        connection.commit()
        yield
    finally:
        try:
            connection.execute(select(func.pg_advisory_unlock(LIVE_ACCOUNT_LOCK_KEY)))
            connection.commit()
        except SQLAlchemyError as error:
            # Never back into the pool still holding the lock: a discarded connection ends
            # its database session, which releases it.
            logger.error("live_account_unlock_failed", error=str(error))
            connection.invalidate()
        connection.close()


class LiveEnablementError(ValueError):
    pass


class LiveDepositError(ValueError):
    pass


def active_live_halts(session: Session) -> list[LiveHalt]:
    return list(
        session.scalars(
            select(LiveHalt)
            .where(LiveHalt.cleared_at.is_(None))
            .order_by(LiveHalt.created_at, LiveHalt.id)
        )
    )


def is_live_halted(session: Session) -> bool:
    return bool(active_live_halts(session))


def set_live_halt(
    session: Session, *, reason: str, context: dict[str, Any], now: datetime, actor: str
) -> LiveHalt:
    halt = LiveHalt(id=uuid.uuid4(), created_at=now, reason=reason, cleared_at=None)
    session.add(halt)
    record_audit_event(
        session,
        actor=actor,
        entity_type="live_halt",
        entity_id=halt.id,
        event_type="live_halt_set",
        payload={"reason": reason, **context},
    )
    return halt


def clear_live_halts(
    session: Session, *, now: datetime, actor: str, note: str | None = None
) -> list[LiveHalt]:
    """Clears every halt in force, each with its own audit event; [] when none was set."""
    halts = list(
        session.scalars(select(LiveHalt).where(LiveHalt.cleared_at.is_(None)).with_for_update())
    )
    for halt in halts:
        halt.cleared_at = now
        record_audit_event(
            session,
            actor=actor,
            entity_type="live_halt",
            entity_id=halt.id,
            event_type="live_halt_cleared",
            payload={"reason": halt.reason, "set_at": halt.created_at.isoformat(), "note": note},
        )
    return halts


def live_enabled_strategy(session: Session) -> Strategy | None:
    return session.scalars(select(Strategy).where(Strategy.live_enabled.is_(True))).one_or_none()


def enable_live_trading(session: Session, strategy_id: uuid.UUID, *, actor: str) -> Strategy:
    strategy = session.get(Strategy, strategy_id, with_for_update=True)
    if strategy is None:
        raise LiveEnablementError(f"no strategy with id {strategy_id}")
    if strategy.live_enabled:
        raise LiveEnablementError(f"strategy {strategy_id} is already live-enabled")
    if strategy.status != SCANNING_STATUS:
        raise LiveEnablementError(
            f"strategy {strategy_id} is {strategy.status!r}; only a {SCANNING_STATUS!r}"
            " (scanned) strategy can be live-enabled"
        )
    other = live_enabled_strategy(session)
    if other is not None:
        raise LiveEnablementError(
            f"strategy {other.id} ({other.name!r}) is already live-enabled; only one strategy"
            " may trade the real account at a time. Disable it first with"
            f" `engine live disable --strategy {str(other.id)[:8]}`"
        )
    strategy.live_enabled = True
    record_audit_event(
        session,
        actor=actor,
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="strategy_live_enabled",
        payload={"status": strategy.status},
    )
    return strategy


def disable_live_trading(session: Session, strategy_id: uuid.UUID, *, actor: str) -> Strategy:
    """New signals go back to paper; open live positions stay managed until they exit."""
    strategy = session.get(Strategy, strategy_id, with_for_update=True)
    if strategy is None:
        raise LiveEnablementError(f"no strategy with id {strategy_id}")
    if not strategy.live_enabled:
        raise LiveEnablementError(f"strategy {strategy_id} is not live-enabled")
    strategy.live_enabled = False
    record_audit_event(
        session,
        actor=actor,
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="strategy_live_disabled",
        payload={"status": strategy.status},
    )
    return strategy


def order_by_client_order_id(
    session: Session, client_order_id: str, *, for_update: bool = False
) -> Order | None:
    query = select(Order).where(Order.client_order_id == client_order_id)
    if for_update:
        query = query.with_for_update()
    return session.scalars(query).one_or_none()


def position_for_signal(session: Session, signal_id: uuid.UUID) -> Position | None:
    return session.scalars(select(Position).where(Position.signal_id == signal_id)).one_or_none()


def open_live_position_ids(session: Session) -> list[uuid.UUID]:
    return list(
        session.scalars(
            select(Position.id)
            .where(Position.mode == LIVE_MODE, Position.status == "open")
            .order_by(Position.opened_at, Position.id)
        )
    )


def stale_pending_live_signal_ids(session: Session, now: datetime) -> list[uuid.UUID]:
    return list(
        session.scalars(
            select(Signal.id)
            .where(Signal.mode == LIVE_MODE, Signal.status == "pending", Signal.expires_at <= now)
            .order_by(Signal.expires_at, Signal.id)
        )
    )


def live_work_exists(session: Session) -> bool:
    """Anything the scanner's live stage or a live strategy scan would act on."""
    pending_live_signal = session.scalar(
        select(Signal.id).where(Signal.mode == LIVE_MODE, Signal.status == "pending").limit(1)
    )
    return (
        live_enabled_strategy(session) is not None
        or bool(open_live_position_ids(session))
        or pending_live_signal is not None
        or bool(unresolved_live_order_intent_ids(session))
    )


def unresolved_live_order_intent_ids(session: Session) -> list[uuid.UUID]:
    return list(
        session.scalars(
            select(LiveOrderIntent.id)
            .where(LiveOrderIntent.resolved_at.is_(None))
            .order_by(LiveOrderIntent.created_at, LiveOrderIntent.id)
        )
    )


def live_order_intent(
    session: Session, client_order_id: str, *, for_update: bool = False
) -> LiveOrderIntent | None:
    query = select(LiveOrderIntent).where(LiveOrderIntent.client_order_id == client_order_id)
    if for_update:
        query = query.with_for_update()
    return session.scalars(query).one_or_none()


def record_live_order_intent(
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
) -> LiveOrderIntent:
    """The intent to send one live order; the caller commits it BEFORE the send.

    An intent of the same client order id resolved 'failed' (the exchange never knew the
    order) is re-armed for the new attempt; any other existing intent is refused, since
    sending its order again could duplicate it.
    """
    intent = live_order_intent(session, client_order_id, for_update=True)
    payload: dict[str, Any] = {
        "client_order_id": client_order_id,
        "kind": kind,
        "symbol": symbol,
        "requested_quantity": str(requested_quantity),
        "signal_id": None if signal_id is None else str(signal_id),
        "position_id": None if position_id is None else str(position_id),
    }
    if intent is None:
        intent = LiveOrderIntent(
            id=uuid.uuid4(),
            client_order_id=client_order_id,
            kind=kind,
            signal_id=signal_id,
            position_id=position_id,
            symbol=symbol,
            requested_quantity=requested_quantity,
            created_at=now,
            resolved_at=None,
            outcome=None,
        )
        session.add(intent)
        session.flush()
        event_type = "live_order_intent_created"
    elif intent.outcome == "failed":
        payload["previous_created_at"] = intent.created_at.isoformat()
        intent.requested_quantity = requested_quantity
        intent.created_at = now
        intent.resolved_at = None
        intent.outcome = None
        event_type = "live_order_intent_rearmed"
    else:
        raise LiveOrderIntentError(
            f"order {client_order_id} already has an intent"
            f" {'(unresolved)' if intent.outcome is None else f'resolved {intent.outcome!r}'};"
            " it must not be sent again"
        )
    record_audit_event(
        session,
        actor=actor,
        entity_type="live_order_intent",
        entity_id=intent.id,
        event_type=event_type,
        payload=payload,
    )
    return intent


def resolve_live_order_intent(
    session: Session,
    client_order_id: str,
    outcome: str,
    *,
    now: datetime,
    actor: str,
    details: dict[str, Any] | None = None,
) -> LiveOrderIntent | None:
    """Stamps the unresolved intent of client_order_id; None (a no-op) when there is none,
    as for orders sent before intents existed."""
    intent = live_order_intent(session, client_order_id, for_update=True)
    if intent is None or intent.resolved_at is not None:
        return None
    intent.resolved_at = now
    intent.outcome = outcome
    record_audit_event(
        session,
        actor=actor,
        entity_type="live_order_intent",
        entity_id=intent.id,
        event_type="live_order_intent_resolved",
        payload={
            "client_order_id": client_order_id,
            "kind": intent.kind,
            "outcome": outcome,
            **(details or {}),
        },
    )
    return intent


def live_client_order_ids(session: Session) -> set[str]:
    """Every client order id the engine ever recorded or announced on the live account."""
    recorded = session.scalars(select(Order.client_order_id).where(Order.mode == LIVE_MODE))
    announced = session.scalars(select(LiveOrderIntent.client_order_id))
    return set(recorded) | set(announced)


def live_exchange_order_ids(session: Session, symbol: str) -> set[str]:
    """Exchange ids of our live orders on symbol (Binance numbers orders per symbol)."""
    return {
        exchange_order_id
        for exchange_order_id in session.scalars(
            select(Order.exchange_order_id)
            .join(Position, Position.id == Order.position_id)
            .where(
                Order.mode == LIVE_MODE,
                Order.exchange_order_id.is_not(None),
                Position.symbol == symbol,
            )
        )
        if exchange_order_id is not None
    }


def live_recorded_trade_ids(session: Session, symbol: str) -> set[str]:
    """Exchange trade ids of the fills recorded for our live orders on symbol."""
    return set(
        session.scalars(
            select(Fill.exchange_trade_id)
            .join(Order, Order.id == Fill.order_id)
            .join(Position, Position.id == Order.position_id)
            .where(Order.mode == LIVE_MODE, Position.symbol == symbol)
        )
    )


def live_stop_orders(session: Session, position_id: uuid.UUID) -> list[Order]:
    return list(
        session.scalars(
            select(Order).where(Order.position_id == position_id, Order.purpose == "stop_loss")
        )
    )


def live_stop_intent_client_order_ids(session: Session, position_id: uuid.UUID) -> list[str]:
    return list(
        session.scalars(
            select(LiveOrderIntent.client_order_id).where(
                LiveOrderIntent.position_id == position_id, LiveOrderIntent.kind == "stop"
            )
        )
    )


def position_has_unresolved_intent(session: Session, position_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            select(LiveOrderIntent.id)
            .where(
                LiveOrderIntent.position_id == position_id, LiveOrderIntent.resolved_at.is_(None)
            )
            .limit(1)
        )
        is not None
    )


def record_live_deposit(
    session: Session, *, amount: Decimal, note: str | None, now: datetime, actor: str
) -> LiveDeposit:
    """A transfer onto (amount > 0) or off (amount < 0) the live account, audited."""
    if not amount.is_finite() or amount == 0:
        raise LiveDepositError(f"a deposit amount must be a non-zero number, got {amount}")
    deposit = LiveDeposit(id=uuid.uuid4(), amount=amount, recorded_at=now, note=note)
    session.add(deposit)
    record_audit_event(
        session,
        actor=actor,
        entity_type="live_deposit",
        entity_id=deposit.id,
        event_type="live_deposit_recorded",
        payload={"amount": str(amount), "note": note},
    )
    return deposit


def live_deposits_total(session: Session) -> Decimal | None:
    """The net of every recorded deposit and withdrawal; None while none is recorded."""
    total: Decimal | None = session.scalar(select(func.sum(LiveDeposit.amount)))
    return total
