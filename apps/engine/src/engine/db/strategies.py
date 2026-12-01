"""Strategy status lifecycle, including the paper-test shortcut used to verify the plumbing."""

import uuid
from collections.abc import Mapping
from typing import Final

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.models import Strategy
from engine.db.research import StatusTransitionError

# Promotion out of shadow is deliberately not a transition: shadow evidence feeds a new
# human decision outside this lifecycle, it never turns a shadow strategy into a live one.
ALLOWED_STRATEGY_TRANSITIONS: Final[Mapping[str, frozenset[str]]] = {
    "candidate": frozenset({"approved", "shadow"}),
    "approved": frozenset({"live", "retired"}),
    "live": frozenset({"paused"}),
    "paused": frozenset({"live", "retired"}),
    "shadow": frozenset({"retired"}),
}
# Entered only through engine.db.shadow: enroll_shadow (checks the validation-only failure
# first) or observe_shadow (a user decision, also from live, outside this table).
ENROLLMENT_ONLY_STATUS: Final = "shadow"
PAPER_TEST_TRANSITION: Final = ("candidate", "live")
PAPER_TEST_NOTE: Final = (
    "bypassed the hypothesis lifecycle (validation, review, approval) to verify the"
    " paper-trading plumbing; results say nothing about the strategy's edge"
)


class StrategyNotFoundError(LookupError):
    pass


def check_strategy_transition(previous_status: str, new_status: str) -> None:
    allowed = ALLOWED_STRATEGY_TRANSITIONS.get(previous_status, frozenset())
    if new_status not in allowed:
        raise StatusTransitionError(
            f"strategy cannot go from {previous_status!r} to {new_status!r};"
            f" allowed from {previous_status!r}: {sorted(allowed) or 'none (final status)'}"
        )


def set_strategy_status(
    session: Session,
    strategy_id: uuid.UUID,
    new_status: str,
    *,
    actor: str,
    paper_test: bool = False,
    reason: str | None = None,
) -> Strategy:
    """paper_test additionally allows candidate -> live, and nothing else beyond the lifecycle.

    A reason, when given, is recorded in the audit payload.
    """
    if new_status == ENROLLMENT_ONLY_STATUS:
        raise StatusTransitionError(
            f"a strategy enters {ENROLLMENT_ONLY_STATUS!r} only through one of two doors:"
            " `engine shadow enroll`, which checks that its hypothesis failed nothing but the"
            " validation period, or `engine shadow observe --strategy <id> --reason ...`, a"
            " user decision to watch a candidate or live strategy that makes no evidential claim"
        )
    strategy = session.get(Strategy, strategy_id, with_for_update=True)
    if strategy is None:
        raise StrategyNotFoundError(f"no strategy with id {strategy_id}")
    previous_status = strategy.status
    is_paper_test = paper_test and (previous_status, new_status) == PAPER_TEST_TRANSITION
    if not is_paper_test:
        try:
            check_strategy_transition(previous_status, new_status)
        except StatusTransitionError as error:
            if (previous_status, new_status) != PAPER_TEST_TRANSITION:
                raise
            raise StatusTransitionError(
                f"{error}; use --paper-test to run a candidate in paper mode for plumbing"
                " verification"
            ) from None
    strategy.status = new_status
    if is_paper_test:
        record_audit_event(
            session,
            actor=actor,
            entity_type="strategy",
            entity_id=strategy.id,
            event_type="strategy_paper_test_enabled",
            payload={
                "from": previous_status,
                "to": new_status,
                "bypassed_hypothesis_lifecycle": True,
                "note": PAPER_TEST_NOTE,
            },
        )
    else:
        record_audit_event(
            session,
            actor=actor,
            entity_type="strategy",
            entity_id=strategy.id,
            event_type="strategy_status_changed",
            payload={
                "from": previous_status,
                "to": new_status,
                **({} if reason is None else {"reason": reason}),
            },
        )
    return strategy


def list_strategies(session: Session) -> list[Strategy]:
    return list(session.scalars(select(Strategy).order_by(Strategy.created_at.desc(), Strategy.id)))


def find_strategy(session: Session, id_or_prefix: str) -> Strategy:
    """By full id or by a unique id prefix (as printed by `engine strategy list`)."""
    text = id_or_prefix.strip().lower()
    try:
        strategy = session.get(Strategy, uuid.UUID(text))
    except ValueError:
        matches = list(
            session.scalars(
                select(Strategy).where(cast(Strategy.id, String).startswith(text)).limit(2)
            )
        )
        if len(matches) > 1:
            raise StrategyNotFoundError(
                f"id prefix {id_or_prefix!r} matches several strategies; use more characters"
            ) from None
        strategy = matches[0] if matches else None
    if strategy is None:
        raise StrategyNotFoundError(f"no strategy with id {id_or_prefix!r}")
    return strategy
