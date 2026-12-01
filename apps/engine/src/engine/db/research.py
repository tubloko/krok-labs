"""Repository for the research pipeline: hypotheses, strategies, research runs.

Plain functions over a Session; the caller owns the transaction. Every state
change adds its audit event to that same transaction.
"""

import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from engine.db.audit import record_audit_event
from engine.db.models import (
    HYPOTHESIS_SOURCES,
    HYPOTHESIS_STATUSES,
    REVIEW_VERDICTS,
    Hypothesis,
    ResearchRun,
    Review,
    Strategy,
)
from engine.research.validation.checks import (
    CROSS_ASSET,
    NULL_BASELINE,
    PARAMETER_NEIGHBORHOOD,
    PROFIT_CONCENTRATION,
    REGIME_SPLIT,
    TRAIN_BACKTEST,
    VALIDATION_PERIOD,
    WALK_FORWARD,
    CheckResult,
    MetricValue,
    ValidationThresholds,
)
from engine.research.validation.suite import ValidationReport
from engine.strategyspec.interpreter import BTC_SYMBOL
from engine.strategyspec.spec import StrategySpec

ACTOR: Final = "research"

ALLOWED_TRANSITIONS: Final[Mapping[str, frozenset[str]]] = {
    "proposed": frozenset({"specced"}),
    "specced": frozenset({"testing"}),
    "testing": frozenset({"validated", "rejected"}),
    "validated": frozenset({"reviewed", "rejected"}),
    "reviewed": frozenset({"approved", "rejected"}),
}

# check name -> (research_runs.kind, research_runs.data_split)
CHECK_RUN_KINDS: Final[Mapping[str, tuple[str, str]]] = {
    TRAIN_BACKTEST: ("backtest", "train"),
    NULL_BASELINE: ("robustness", "train"),
    PROFIT_CONCENTRATION: ("robustness", "train"),
    WALK_FORWARD: ("walk_forward", "train"),
    PARAMETER_NEIGHBORHOOD: ("parameter_sweep", "train"),
    CROSS_ASSET: ("robustness", "train"),
    REGIME_SPLIT: ("robustness", "train"),
    VALIDATION_PERIOD: ("backtest", "validation"),
}

# The checks that draw random numbers (bootstrap interval, random-entry simulations); their
# rows carry the report's seed, every other row is deterministic and gets none.
RANDOMIZED_CHECKS: Final = frozenset({TRAIN_BACKTEST, NULL_BASELINE})

STRATEGY_STATUS_ON_CREATE: Final = "candidate"
# The scanned status (engine.db.trading.SCANNED_STRATEGY_STATUSES): approval keeps scanning.
APPROVED_STRATEGY_STATUS: Final = "live"
# A shadow or retired strategy is never revived by approving its hypothesis.
STRATEGY_STATUSES_APPROVABLE: Final = frozenset({"candidate", "approved", "live", "paused"})
STATUSES_ACCEPTING_STRATEGIES: Final = frozenset({"proposed", "specced"})


class StatusTransitionError(ValueError):
    pass


class HypothesisNotFoundError(LookupError):
    pass


class StrategyMismatchError(ValueError):
    pass


def check_status_transition(
    current_status: str, new_status: str, rejection_reason: str | None
) -> None:
    if new_status not in ALLOWED_TRANSITIONS.get(current_status, frozenset()):
        allowed = sorted(ALLOWED_TRANSITIONS.get(current_status, frozenset()))
        raise StatusTransitionError(
            f"hypothesis cannot go from {current_status!r} to {new_status!r};"
            f" allowed from {current_status!r}: {allowed or 'none (final status)'}"
        )
    if new_status == "rejected" and not (rejection_reason and rejection_reason.strip()):
        raise StatusTransitionError("rejecting a hypothesis requires a rejection reason")


def default_success_criteria() -> dict[str, Any]:
    return asdict(ValidationThresholds())


def create_hypothesis(
    session: Session,
    *,
    source: str,
    title: str,
    rationale: str,
    success_criteria: dict[str, Any],
    ai_model: str | None = None,
    ai_cost_usd: Decimal = Decimal("0"),
) -> Hypothesis:
    """Creates a hypothesis in 'proposed'; add_strategy moves it to 'specced'."""
    if source not in HYPOTHESIS_SOURCES:
        raise ValueError(f"source must be one of {HYPOTHESIS_SOURCES}, got {source!r}")
    if not rationale.strip():
        raise ValueError("a hypothesis needs a rationale")
    hypothesis = Hypothesis(
        id=uuid.uuid4(),
        source=source,
        title=title,
        rationale=rationale,
        success_criteria=success_criteria,
        status="proposed",
        ai_model=ai_model,
        ai_cost_usd=ai_cost_usd,
    )
    session.add(hypothesis)
    record_audit_event(
        session,
        actor=ACTOR,
        entity_type="hypothesis",
        entity_id=hypothesis.id,
        event_type="hypothesis_created",
        payload={
            "source": source,
            "title": title,
            "status": hypothesis.status,
            "ai_model": ai_model,
            "ai_cost_usd": str(ai_cost_usd),
        },
    )
    return hypothesis


def add_strategy(
    session: Session, hypothesis_id: uuid.UUID, name: str, spec: StrategySpec
) -> Strategy:
    hypothesis = _get_hypothesis_for_update(session, hypothesis_id)
    if hypothesis.status not in STATUSES_ACCEPTING_STRATEGIES:
        raise StatusTransitionError(
            f"cannot add a strategy to a hypothesis in status {hypothesis.status!r}"
        )
    strategy = Strategy(
        id=uuid.uuid4(),
        hypothesis_id=hypothesis.id,
        name=name,
        spec=spec.model_dump(mode="json"),
        spec_schema_version=spec.spec_schema_version,
        status=STRATEGY_STATUS_ON_CREATE,
    )
    session.add(strategy)
    record_audit_event(
        session,
        actor=ACTOR,
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="strategy_created",
        payload={
            "hypothesis_id": str(hypothesis.id),
            "name": name,
            "status": strategy.status,
            "spec": strategy.spec,
        },
    )
    if hypothesis.status == "proposed":
        _change_status(session, hypothesis, "specced", rejection_reason=None)
    return strategy


def set_hypothesis_status(
    session: Session,
    hypothesis_id: uuid.UUID,
    new_status: str,
    rejection_reason: str | None = None,
) -> Hypothesis:
    hypothesis = _get_hypothesis_for_update(session, hypothesis_id)
    _change_status(session, hypothesis, new_status, rejection_reason)
    return hypothesis


def approve_hypothesis(session: Session, hypothesis_id: uuid.UUID) -> Hypothesis:
    """Human approval: the hypothesis becomes 'approved' and its latest strategy 'live'.

    An approved hypothesis's strategy stays 'live' (the status the scanner scans, so its
    paper record keeps growing); 'approved' as a strategy status alone used to stop the
    scanning silently (third independent audit, 2026-11-10). The approval itself stays in
    the audit trail: the strategy's status event carries approved_hypothesis_id.
    """
    hypothesis = set_hypothesis_status(session, hypothesis_id, "approved")
    strategy = latest_strategy(session, hypothesis_id)
    if strategy is None:
        raise StrategyMismatchError(f"hypothesis {hypothesis_id} has no strategy to approve")
    previous_status = strategy.status
    if previous_status not in STRATEGY_STATUSES_APPROVABLE:
        raise StatusTransitionError(
            f"strategy {strategy.id} is {previous_status!r}; approval sets it"
            f" {APPROVED_STRATEGY_STATUS!r} only from {sorted(STRATEGY_STATUSES_APPROVABLE)}"
        )
    strategy.status = APPROVED_STRATEGY_STATUS
    record_audit_event(
        session,
        actor="user",
        entity_type="strategy",
        entity_id=strategy.id,
        event_type="strategy_status_changed",
        payload={
            "from": previous_status,
            "to": APPROVED_STRATEGY_STATUS,
            "approved_hypothesis_id": str(hypothesis.id),
        },
    )
    return hypothesis


def research_runs_from_report(
    report: ValidationReport,
    strategy_id: uuid.UUID,
    *,
    artifacts_path: str | None,
    dataset_fingerprint: str,
    engine_versions: Mapping[str, str | None],
) -> list[ResearchRun]:
    """One research_runs row per check that ran; a skipped validation period gets none."""
    return [
        ResearchRun(
            id=uuid.uuid4(),
            strategy_id=strategy_id,
            kind=CHECK_RUN_KINDS[check.name][0],
            data_split=CHECK_RUN_KINDS[check.name][1],
            data_range=_data_range(report, check),
            dataset_fingerprint=dataset_fingerprint,
            random_seed=report.random_seed if check.name in RANDOMIZED_CHECKS else None,
            engine_versions=dict(engine_versions),
            metrics={
                "check": check.name,
                "thresholds_version": report.thresholds.version,
                **_applied_thresholds(check.name, report.thresholds),
                **{name: _json_metric(value) for name, value in check.metrics.items()},
            },
            artifacts_path=artifacts_path,
            passed=check.passed,
        )
        for check in _checks_that_ran(report.checks)
    ]


def record_validation(
    session: Session,
    strategy_id: uuid.UUID,
    report: ValidationReport,
    artifacts_path: str | None,
    *,
    dataset_fingerprint: str,
    engine_versions: Mapping[str, str | None],
) -> list[ResearchRun]:
    strategy = session.get(Strategy, strategy_id)
    if strategy is None:
        raise StrategyMismatchError(f"strategy {strategy_id} does not exist")
    if strategy.spec != report.spec.model_dump(mode="json"):
        raise StrategyMismatchError(
            f"validation report is for a different spec than strategy {strategy_id}"
        )
    runs = research_runs_from_report(
        report,
        strategy_id,
        artifacts_path=artifacts_path,
        dataset_fingerprint=dataset_fingerprint,
        engine_versions=engine_versions,
    )
    session.add_all(runs)
    record_audit_event(
        session,
        actor=ACTOR,
        entity_type="strategy",
        entity_id=strategy_id,
        event_type="validation_recorded",
        payload={
            "passed": report.passed,
            "failed_checks": failed_check_names(report),
            "research_run_ids": [str(run.id) for run in runs],
            "dataset_fingerprint": dataset_fingerprint,
            "artifacts_path": artifacts_path,
        },
    )
    return runs


def record_review(
    session: Session,
    strategy_id: uuid.UUID,
    *,
    verdict: str,
    findings: dict[str, Any],
    ai_model: str,
    ai_cost_usd: Decimal,
) -> Review:
    if verdict not in REVIEW_VERDICTS:
        raise ValueError(f"verdict must be one of {REVIEW_VERDICTS}, got {verdict!r}")
    review = Review(
        id=uuid.uuid4(),
        strategy_id=strategy_id,
        verdict=verdict,
        findings=findings,
        ai_model=ai_model,
        ai_cost_usd=ai_cost_usd,
    )
    session.add(review)
    record_audit_event(
        session,
        actor=ACTOR,
        entity_type="strategy",
        entity_id=strategy_id,
        event_type="review_recorded",
        payload={
            "review_id": str(review.id),
            "verdict": verdict,
            "ai_model": ai_model,
            "ai_cost_usd": str(ai_cost_usd),
        },
    )
    return review


def failed_check_names(report: ValidationReport) -> list[str]:
    return [check.name for check in report.checks if not check.passed]


def funnel_summary(session: Session) -> dict[str, int]:
    """Hypothesis count per status, every status present, in lifecycle order."""
    counts: dict[str, int] = {
        status: count
        for status, count in session.execute(
            select(Hypothesis.status, func.count()).group_by(Hypothesis.status)
        )
    }
    return {status: counts.get(status, 0) for status in HYPOTHESIS_STATUSES}


def tested_hypothesis_count(session: Session) -> int:
    """Hypotheses that went through the validation suite at least once (any verdict)."""
    return (
        session.scalar(
            select(func.count(func.distinct(Strategy.hypothesis_id))).join(
                ResearchRun, ResearchRun.strategy_id == Strategy.id
            )
        )
        or 0
    )


def validation_period_touch_count(session: Session) -> int:
    """Every recorded run on the validation split is one look at the held-out window."""
    return (
        session.scalar(
            select(func.count())
            .select_from(ResearchRun)
            .where(ResearchRun.data_split == "validation")
        )
        or 0
    )


def list_hypotheses(
    session: Session, status: str | None = None, limit: int | None = None
) -> list[Hypothesis]:
    query = select(Hypothesis).order_by(Hypothesis.created_at.desc(), Hypothesis.id)
    if status is not None:
        query = query.where(Hypothesis.status == status)
    if limit is not None:
        query = query.limit(limit)
    return list(session.scalars(query))


def find_hypothesis(session: Session, id_or_prefix: str) -> Hypothesis:
    """By full id or by a unique id prefix (as printed by `engine research status`)."""
    text = id_or_prefix.strip().lower()
    try:
        hypothesis = session.get(Hypothesis, uuid.UUID(text))
    except ValueError:
        matches = list(
            session.scalars(
                select(Hypothesis).where(cast(Hypothesis.id, String).startswith(text)).limit(2)
            )
        )
        if len(matches) > 1:
            raise HypothesisNotFoundError(
                f"id prefix {id_or_prefix!r} matches several hypotheses; use more characters"
            ) from None
        hypothesis = matches[0] if matches else None
    if hypothesis is None:
        raise HypothesisNotFoundError(f"no hypothesis with id {id_or_prefix!r}")
    return hypothesis


def latest_strategy(session: Session, hypothesis_id: uuid.UUID) -> Strategy | None:
    return session.scalars(
        select(Strategy)
        .where(Strategy.hypothesis_id == hypothesis_id)
        .order_by(Strategy.created_at.desc())
        .limit(1)
    ).first()


def research_runs_for_strategy(session: Session, strategy_id: uuid.UUID) -> list[ResearchRun]:
    """In recording order, and within one recorded validation in the suite's check order."""
    check_order = {name: position for position, name in enumerate(CHECK_RUN_KINDS)}
    runs = session.scalars(select(ResearchRun).where(ResearchRun.strategy_id == strategy_id))
    return sorted(
        runs,
        key=lambda run: (run.created_at, check_order.get(run.metrics.get("check", ""), 0)),
    )


def reviews_for_strategy(session: Session, strategy_id: uuid.UUID) -> list[Review]:
    return list(
        session.scalars(
            select(Review).where(Review.strategy_id == strategy_id).order_by(Review.created_at)
        )
    )


def _get_hypothesis_for_update(session: Session, hypothesis_id: uuid.UUID) -> Hypothesis:
    hypothesis = session.get(Hypothesis, hypothesis_id, with_for_update=True)
    if hypothesis is None:
        raise HypothesisNotFoundError(f"no hypothesis with id {hypothesis_id}")
    return hypothesis


def _change_status(
    session: Session, hypothesis: Hypothesis, new_status: str, rejection_reason: str | None
) -> None:
    check_status_transition(hypothesis.status, new_status, rejection_reason)
    previous_status = hypothesis.status
    hypothesis.status = new_status
    if new_status == "rejected":
        hypothesis.rejection_reason = rejection_reason
    record_audit_event(
        session,
        actor="user" if new_status == "approved" else ACTOR,
        entity_type="hypothesis",
        entity_id=hypothesis.id,
        event_type="hypothesis_status_changed",
        payload={"from": previous_status, "to": new_status, "rejection_reason": rejection_reason},
    )


def _checks_that_ran(checks: Sequence[CheckResult]) -> list[CheckResult]:
    unknown = [check.name for check in checks if check.name not in CHECK_RUN_KINDS]
    if unknown:
        raise ValueError(f"no research_runs mapping for checks: {unknown}")
    return [check for check in checks if check.ran]


def _data_range(report: ValidationReport, check: CheckResult) -> dict[str, Any]:
    if check.name == VALIDATION_PERIOD:
        start: datetime | None = report.train_end
        end = report.validation_end
    else:
        start, end = report.train_start, report.train_end
    if check.name == CROSS_ASSET:
        symbols = list(report.universe_symbols)
    elif check.name == REGIME_SPLIT:
        symbols = sorted({*report.spec_symbols, BTC_SYMBOL})
    else:
        symbols = list(report.spec_symbols)
    return {
        "from": None if start is None else start.isoformat(),
        "to": end.isoformat(),
        "symbols": symbols,
        "timeframe": report.spec.timeframe,
    }


def _applied_thresholds(
    check_name: str, thresholds: ValidationThresholds
) -> dict[str, MetricValue]:
    """The train thresholds a hypothesis may tighten, recorded with the check they judged."""
    if check_name != TRAIN_BACKTEST:
        return {}
    return {
        "required_minimum_trade_count": thresholds.train_minimum_trade_count,
        "required_minimum_profit_factor": thresholds.train_minimum_profit_factor,
        "required_maximum_drawdown_fraction": thresholds.train_maximum_drawdown_fraction,
    }


def _json_metric(value: MetricValue) -> MetricValue:
    """jsonb has no Infinity/NaN (a profit factor with no losing trades is inf)."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value
