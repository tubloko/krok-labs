"""Shadow paper track: simulated observation with every signal confirmed by the scanner.

A shadow strategy is scanned like a live one, with every signal confirmed by the scanner
and tagged mode 'shadow' (docs/decisions.md): no BUY button, no Telegram message, no
money. Shadow never promotes itself: it accumulates future-born trades, and after enough
of them a human decides.

Two doors lead into shadow, each honest about what it means:
- enrolled (enroll_shadow, `engine shadow enroll`): the failed-only-validation redesign
  path; the hypothesis passed all five train-side gates and failed nothing but the thin
  validation period, so shadow extends that exam with unseeable data.
- observed (observe_shadow, `engine shadow observe`): a user decision to watch a candidate
  or a paper-scanned strategy without buttons, whatever its hypothesis's gate history; it
  makes no evidential claim and its track record licenses none.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.models import Hypothesis, PaperAccount, Position, Signal, Strategy
from engine.db.research import HypothesisNotFoundError, StatusTransitionError, latest_strategy
from engine.db.strategies import StrategyNotFoundError, check_strategy_transition
from engine.research.validation.checks import VALIDATION_PERIOD

SHADOW_STATUS: Final = "shadow"
# The exact reason engine.research.orchestrator.rejection_reason_from writes when the
# validation period is the only failed check and every check ran; any extra failed or
# skipped check makes the reason longer, so it does not match.
SHADOW_ELIGIBLE_REJECTION_REASON: Final = f"failed validation checks: {VALIDATION_PERIOD}"
CLOSED_TRADES_FOR_REVIEW: Final = 30
# Observation skips the lifecycle table on purpose: live -> shadow is no lifecycle step, it
# is the user taking a paper-scanned strategy's BUY buttons away to watch it in silence.
OBSERVATION_SOURCE_STATUSES: Final = frozenset({"candidate", "live"})
OBSERVATION_NOTE: Final = (
    "user decision to observe the strategy in shadow; no gate earned it, and its shadow"
    " track record makes no evidential claim"
)


class ShadowEnrollmentError(ValueError):
    pass


@dataclass(frozen=True)
class ShadowTrackRecord:
    closed_trade_count: int
    win_count: int
    loss_count: int
    realized_pnl_total: Decimal
    # None without any closed trade; None also with wins and no loss (profit factor is
    # infinite), told apart by win_count.
    profit_factor: Decimal | None
    open_position_count: int

    @property
    def ready_for_review(self) -> bool:
        return self.closed_trade_count >= CLOSED_TRADES_FOR_REVIEW


def eligible_shadow_hypotheses(session: Session) -> list[Hypothesis]:
    return list(
        session.scalars(
            select(Hypothesis)
            .where(
                Hypothesis.status == "rejected",
                Hypothesis.rejection_reason == SHADOW_ELIGIBLE_REJECTION_REASON,
            )
            .order_by(Hypothesis.created_at, Hypothesis.id)
        )
    )


def enroll_shadow(session: Session, hypothesis_id: uuid.UUID, *, actor: str) -> Strategy:
    """The hypothesis's latest strategy goes candidate -> shadow, audited as shadow_enrolled."""
    hypothesis = session.get(Hypothesis, hypothesis_id)
    if hypothesis is None:
        raise HypothesisNotFoundError(f"no hypothesis with id {hypothesis_id}")
    if (
        hypothesis.status != "rejected"
        or hypothesis.rejection_reason != SHADOW_ELIGIBLE_REJECTION_REASON
    ):
        raise ShadowEnrollmentError(
            f"hypothesis {hypothesis_id} is not eligible for shadow: it is {hypothesis.status!r}"
            f" with rejection reason {hypothesis.rejection_reason!r}; only"
            f" {SHADOW_ELIGIBLE_REJECTION_REASON!r} qualifies"
        )
    latest = latest_strategy(session, hypothesis_id)
    if latest is None:
        raise ShadowEnrollmentError(f"hypothesis {hypothesis_id} has no strategy")
    strategy = session.get(Strategy, latest.id, with_for_update=True)
    if strategy is None:
        raise ShadowEnrollmentError(f"strategy {latest.id} vanished during enrollment")
    previous_status = strategy.status
    check_strategy_transition(previous_status, SHADOW_STATUS)
    strategy.status = SHADOW_STATUS
    record_audit_event(
        session,
        actor=actor,
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="shadow_enrolled",
        payload={
            "from": previous_status,
            "to": SHADOW_STATUS,
            "hypothesis_id": str(hypothesis.id),
            "reason": hypothesis.rejection_reason,
        },
    )
    return strategy


def observe_shadow(
    session: Session, strategy_id: uuid.UUID, *, reason: str, actor: str, now: datetime
) -> Strategy:
    """candidate or live -> shadow as an observation, audited as strategy_status_changed.

    Refused while the strategy touches real money (live-enabled, an open live position or a
    pending live signal) and while its paper book is not flat (an open paper position or a
    pending paper signal a human could still BUY): a paper row inside a shadow account
    would corrupt both modes' books. A paper account the strategy already has becomes its
    shadow account, restarted at its current cash from now, so the shadow track counts
    only what happens under observation; the closed paper history stays mode 'paper'.
    """
    stripped_reason = reason.strip()
    if not stripped_reason:
        raise ShadowEnrollmentError("an observation enrollment needs a non-empty reason")
    strategy = session.get(Strategy, strategy_id, with_for_update=True)
    if strategy is None:
        raise StrategyNotFoundError(f"no strategy with id {strategy_id}")
    previous_status = strategy.status
    if previous_status not in OBSERVATION_SOURCE_STATUSES:
        raise StatusTransitionError(
            f"strategy {strategy_id} is {previous_status!r}; observation enrolls only from"
            f" {sorted(OBSERVATION_SOURCE_STATUSES)}"
        )
    _refuse_observation_with_money_or_open_paper_work(session, strategy, now)
    account = session.scalars(
        select(PaperAccount).where(PaperAccount.strategy_id == strategy.id).with_for_update()
    ).one_or_none()
    if account is not None:
        _restart_account_in_shadow(session, account, now=now, actor=actor)
    strategy.status = SHADOW_STATUS
    hypothesis = session.get(Hypothesis, strategy.hypothesis_id)
    record_audit_event(
        session,
        actor=actor,
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="strategy_status_changed",
        payload={
            "from": previous_status,
            "to": SHADOW_STATUS,
            "observation_enrollment": True,
            "reason": stripped_reason,
            "note": OBSERVATION_NOTE,
            "hypothesis_id": str(strategy.hypothesis_id),
            "hypothesis_status": None if hypothesis is None else hypothesis.status,
            "hypothesis_rejection_reason": None
            if hypothesis is None
            else hypothesis.rejection_reason,
        },
    )
    return strategy


def _refuse_observation_with_money_or_open_paper_work(
    session: Session, strategy: Strategy, now: datetime
) -> None:
    if strategy.live_enabled:
        raise ShadowEnrollmentError(
            f"strategy {strategy.id} is live-enabled for real trading; disable it first with"
            f" `engine live disable --strategy {str(strategy.id)[:8]}`"
        )
    open_modes = set(
        session.scalars(
            select(Position.mode).where(
                Position.strategy_id == strategy.id, Position.status == "open"
            )
        )
    )
    pending_modes = set(
        session.scalars(
            select(Signal.mode).where(
                Signal.strategy_id == strategy.id,
                Signal.status == "pending",
                Signal.expires_at > now,
            )
        )
    )
    if "live" in open_modes or "live" in pending_modes:
        raise ShadowEnrollmentError(
            f"strategy {strategy.id} holds an open live position or a pending live signal;"
            " observation never takes over real money"
        )
    if open_modes or pending_modes:
        raise ShadowEnrollmentError(
            f"strategy {strategy.id} has an open paper position or a pending paper signal;"
            " observe it once its paper positions have exited and its signals are decided"
            " or expired"
        )


def _restart_account_in_shadow(
    session: Session, account: PaperAccount, *, now: datetime, actor: str
) -> None:
    if account.cash <= 0:
        raise ShadowEnrollmentError(
            f"paper account {account.id} holds {account.cash} cash; a shadow account cannot"
            " restart from nothing"
        )
    previous = {
        "mode": account.mode,
        "starting_cash": str(account.starting_cash),
        "opened_at": account.opened_at.isoformat(),
    }
    account.mode = SHADOW_STATUS
    account.starting_cash = account.cash
    account.opened_at = now
    account.updated_at = now
    record_audit_event(
        session,
        actor=actor,
        entity_type="paper_account",
        entity_id=account.id,
        event_type="paper_account_moved_to_shadow",
        payload={
            "strategy_id": str(account.strategy_id),
            "previous": previous,
            "mode": SHADOW_STATUS,
            "starting_cash": str(account.starting_cash),
            "cash": str(account.cash),
            "opened_at": now.isoformat(),
        },
    )


def shadow_strategies(session: Session) -> list[Strategy]:
    return list(
        session.scalars(
            select(Strategy)
            .where(Strategy.status == SHADOW_STATUS)
            .order_by(Strategy.created_at, Strategy.id)
        )
    )


def shadow_track_record_for(session: Session, strategy_id: uuid.UUID) -> ShadowTrackRecord:
    positions = list(
        session.scalars(
            select(Position).where(
                Position.strategy_id == strategy_id, Position.mode == SHADOW_STATUS
            )
        )
    )
    return shadow_track_record(
        [
            position.realized_pnl
            for position in positions
            if position.status == "closed" and position.realized_pnl is not None
        ],
        open_position_count=sum(1 for position in positions if position.status == "open"),
    )


def shadow_track_record(
    closed_trade_pnls: Sequence[Decimal], *, open_position_count: int
) -> ShadowTrackRecord:
    """Profit factor = gross profit / gross loss; a trade at exactly zero is neither."""
    gross_profit = sum((pnl for pnl in closed_trade_pnls if pnl > 0), Decimal(0))
    gross_loss = -sum((pnl for pnl in closed_trade_pnls if pnl < 0), Decimal(0))
    win_count = sum(1 for pnl in closed_trade_pnls if pnl > 0)
    loss_count = sum(1 for pnl in closed_trade_pnls if pnl < 0)
    return ShadowTrackRecord(
        closed_trade_count=len(closed_trade_pnls),
        win_count=win_count,
        loss_count=loss_count,
        realized_pnl_total=sum(closed_trade_pnls, Decimal(0)),
        profit_factor=gross_profit / gross_loss if gross_loss > 0 else None,
        open_position_count=open_position_count,
    )
