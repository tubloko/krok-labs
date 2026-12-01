"""Research repository against a real Postgres: migrations, statuses, runs, audit trail.

Uses a scratch database krok_test on the local compose Postgres, recreated and
migrated from scratch per module (tests/conftest.py); skipped when Postgres is not up.
"""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import AuditEvent, Hypothesis, ResearchRun, Review, Strategy
from engine.db.research import (
    StatusTransitionError,
    add_strategy,
    approve_hypothesis,
    create_hypothesis,
    default_success_criteria,
    funnel_summary,
    latest_strategy,
    record_validation,
    set_hypothesis_status,
)
from engine.db.trading import scanned_strategies
from engine.research.ai.budget import AiBudgetExceededError, monthly_ai_spend_usd
from engine.research.ai.client import UsageCost
from engine.research.ai.generator import render_past_hypotheses
from engine.research.ai.service import generate_and_store, past_hypotheses, review_and_store
from engine.research.validation.checks import (
    CROSS_ASSET,
    TRAIN_BACKTEST,
    CheckResult,
    ValidationThresholds,
    validation_period_not_run,
)
from engine.research.validation.suite import ValidationReport
from engine.settings import MarketConfig
from engine.strategyspec.spec import StrategySpec

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
TRAIN_START = datetime(2017, 8, 17, 4, tzinfo=UTC)
TRAIN_END = datetime(2024, 11, 1, tzinfo=UTC)
VALIDATION_END = datetime(2026, 5, 1, tzinfo=UTC)
FAILED_TRAIN_REPORT = ValidationReport(
    spec=SPEC,
    spec_symbols=("BTCUSDT",),
    universe_symbols=("BTCUSDT", "ETHUSDT"),
    train_start=TRAIN_START,
    train_end=TRAIN_END,
    validation_end=VALIDATION_END,
    checks=(
        CheckResult(TRAIN_BACKTEST, False, "", {"trade_count": 268, "profit_factor": 0.66}),
        CheckResult(CROSS_ASSET, True, "", {"profitable_symbol_fraction": float("inf")}),
        validation_period_not_run([TRAIN_BACKTEST]),
    ),
    thresholds=ValidationThresholds(),
    started_at=VALIDATION_END,
    finished_at=VALIDATION_END,
)


def audit_event_types(session: Session, entity_id: uuid.UUID) -> list[str]:
    return list(
        session.scalars(
            select(AuditEvent.event_type)
            .where(AuditEvent.entity_id == entity_id)
            .order_by(AuditEvent.id)
        )
    )


def test_hypothesis_lifecycle_with_recorded_validation(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session,
            source="human",
            title="fake",
            rationale="panic overshoots",
            success_criteria=default_success_criteria(),
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        hypothesis_id, strategy_id = hypothesis.id, strategy.id
        assert hypothesis.status == "specced"

    with session_factory.begin() as session:
        set_hypothesis_status(session, hypothesis_id, "testing")
        record_validation(
            session,
            strategy_id,
            FAILED_TRAIN_REPORT,
            "artifacts/validation/fake.md",
            dataset_fingerprint="0123456789abcdef",
            engine_versions={"python": "3.12"},
        )
        set_hypothesis_status(
            session, hypothesis_id, "rejected", "failed validation checks: train_backtest"
        )

    with session_factory.begin() as session:
        stored = session.get(Hypothesis, hypothesis_id)
        assert stored is not None
        assert stored.status == "rejected"
        assert stored.rejection_reason == "failed validation checks: train_backtest"
        runs = list(
            session.scalars(select(ResearchRun).where(ResearchRun.strategy_id == strategy_id))
        )
        assert sorted((run.kind, run.data_split, run.passed) for run in runs) == [
            ("backtest", "train", False),
            ("robustness", "train", True),
        ]
        robustness = next(run for run in runs if run.kind == "robustness")
        assert robustness.metrics["profitable_symbol_fraction"] == "inf"
        assert robustness.data_range["symbols"] == ["BTCUSDT", "ETHUSDT"]
        assert audit_event_types(session, hypothesis_id) == [
            "hypothesis_created",
            "hypothesis_status_changed",
            "hypothesis_status_changed",
            "hypothesis_status_changed",
        ]
        assert audit_event_types(session, strategy_id) == [
            "strategy_created",
            "validation_recorded",
        ]
        assert funnel_summary(session)["rejected"] >= 1
        (generator_line,) = [
            line
            for line in render_past_hypotheses(past_hypotheses(session)).splitlines()
            if "panic overshoots" in line
        ]
        # The generator learns the outcome and the train numbers, never the gate that
        # rejected the idea (it could be the held-out validation period).
        assert generator_line.startswith("- [rejected] fake — panic overshoots")
        assert '"trade_count":268' in generator_line
        assert "failed validation checks" not in generator_line
        assert TRAIN_BACKTEST not in generator_line

    with session_factory() as session, pytest.raises(StatusTransitionError):
        set_hypothesis_status(session, hypothesis_id, "approved")


def test_an_approved_strategy_keeps_being_scanned(
    session_factory: sessionmaker[Session],
) -> None:
    """Regression (third independent audit, 2026-11-10): approval once moved the strategy to
    'approved', which the scanner does not scan, and its paper record silently froze."""
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session,
            source="human",
            title="approved and scanned",
            rationale="base breakout",
            success_criteria=default_success_criteria(),
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        hypothesis_id, strategy_id = hypothesis.id, strategy.id
    with session_factory.begin() as session:
        for status in ("testing", "validated", "reviewed"):
            set_hypothesis_status(session, hypothesis_id, status)

    with session_factory.begin() as session:
        approve_hypothesis(session, hypothesis_id)

    with session_factory.begin() as session:
        assert session.get_one(Hypothesis, hypothesis_id).status == "approved"
        assert session.get_one(Strategy, strategy_id).status == "live"
        assert strategy_id in {strategy.id for strategy in scanned_strategies(session)}
        approval = session.scalars(
            select(AuditEvent.payload).where(
                AuditEvent.entity_id == strategy_id,
                AuditEvent.event_type == "strategy_status_changed",
            )
        ).one()
        assert approval == {
            "from": "candidate",
            "to": "live",
            "approved_hypothesis_id": str(hypothesis_id),
        }


def test_failed_status_change_leaves_no_audit_event(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session,
            source="human",
            title="fake",
            rationale="r",
            success_criteria=default_success_criteria(),
        )
        hypothesis_id = hypothesis.id

    with session_factory.begin() as session:
        with pytest.raises(StatusTransitionError):
            set_hypothesis_status(session, hypothesis_id, "validated")
        assert audit_event_types(session, hypothesis_id) == ["hypothesis_created"]


def test_database_refuses_a_rejected_hypothesis_without_reason(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        session.add(
            Hypothesis(
                source="human",
                title="bypass",
                rationale="r",
                success_criteria={},
                status="rejected",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        assert (
            session.scalar(
                select(func.count()).select_from(Hypothesis).where(Hypothesis.title == "bypass")
            )
            == 0
        )


class CannedCall:
    def __init__(self, tool_input: dict[str, Any], usd: str) -> None:
        self.tool_input = tool_input
        self.usd = Decimal(usd)
        self.models_called: list[str] = []

    def __call__(self, **request: Any) -> tuple[dict[str, Any], UsageCost]:
        self.models_called.append(request["model"])
        return self.tool_input, UsageCost(1_000, 500, self.usd)


def validated_hypothesis(session: Session, title: str) -> uuid.UUID:
    hypothesis = create_hypothesis(
        session,
        source="ai",
        title=title,
        rationale="r",
        success_criteria=default_success_criteria(),
    )
    strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
    set_hypothesis_status(session, hypothesis.id, "testing")
    record_validation(
        session,
        strategy.id,
        FAILED_TRAIN_REPORT,
        None,
        dataset_fingerprint="0123456789abcdef",
        engine_versions={"python": "3.12"},
    )
    set_hypothesis_status(session, hypothesis.id, "validated")
    return hypothesis.id


def test_ai_generation_review_and_monthly_spend(session_factory: sessionmaker[Session]) -> None:
    # A month no other test writes costs into, so the sum is exactly what this test adds.
    march = datetime(2031, 3, 15, tzinfo=UTC)

    def clock() -> datetime:
        return march

    market_config = MarketConfig(
        symbols=["BTCUSDT", "ETHUSDT"],
        aggregated_timeframes=["1h", "4h"],
        final_test_cutoff=datetime(2026, 5, 1, tzinfo=UTC).date(),
        train_end=datetime(2024, 11, 1, tzinfo=UTC).date(),
    )
    proposal = {
        "title": "Capitulation bounce",
        "rationale": "Forced sellers overshoot after sharp drops.",
        "success_criteria": {"min_trades": 80, "min_profit_factor": 1.4, "max_drawdown": 0.3},
        "spec": json.loads(SPEC_FILE.read_text()),
    }
    with session_factory.begin() as session:
        stored = generate_and_store(
            session, CannedCall(proposal, "0.25"), market_config, Decimal("30"), clock
        )
        generated = session.get(Hypothesis, stored.hypothesis_id)
        assert generated is not None
        assert (generated.source, generated.status, generated.ai_cost_usd) == (
            "ai",
            "specced",
            Decimal("0.25"),
        )
        assert generated.success_criteria["train_minimum_trade_count"] == 80
        generated.created_at = datetime(2031, 3, 2, tzinfo=UTC)
        backdated = create_hypothesis(
            session,
            source="ai",
            title="last month",
            rationale="r",
            success_criteria=default_success_criteria(),
            ai_cost_usd=Decimal("7"),
        )
        backdated.created_at = datetime(2031, 2, 28, 23, 59, tzinfo=UTC)
        passing_id = validated_hypothesis(session, "passes review")
        failing_id = validated_hypothesis(session, "fails review")

    with session_factory.begin() as session:
        strategy = latest_strategy(session, passing_id)
        assert strategy is not None
        passed = review_and_store(
            session,
            strategy,
            CannedCall({"verdict": "pass", "summary": "Holds up.", "findings": []}, "0.5"),
            Decimal("30"),
            clock,
        )
        strategy = latest_strategy(session, failing_id)
        assert strategy is not None
        failed = review_and_store(
            session,
            strategy,
            CannedCall(
                {
                    "verdict": "fail",
                    "summary": "Too thin.",
                    "findings": [
                        {"issue": "too few trades", "severity": "high", "evidence": "61 trades"}
                    ],
                },
                "0.5",
            ),
            Decimal("30"),
            clock,
        )
        for review in session.scalars(
            select(Review).where(Review.id.in_([passed.review_id, failed.review_id]))
        ):
            review.created_at = datetime(2031, 3, 20, tzinfo=UTC)

    with session_factory.begin() as session:
        assert (passed.status, failed.status) == ("reviewed", "rejected")
        rejected = session.get(Hypothesis, failing_id)
        assert rejected is not None
        assert rejected.rejection_reason == (
            "adversarial review failed: Too thin.; findings: [high] too few trades (61 trades)"
        )
        failed_review = session.get(Review, failed.review_id)
        assert failed_review is not None
        assert failed_review.verdict == "fail"
        assert failed_review.findings["findings"][0]["issue"] == "too few trades"
        assert audit_event_types(session, failed_review.strategy_id)[-1] == "review_recorded"
        assert monthly_ai_spend_usd(session, march) == Decimal("1.25")

    over_budget = CannedCall(proposal, "0.25")
    with session_factory.begin() as session, pytest.raises(AiBudgetExceededError):
        generate_and_store(session, over_budget, market_config, Decimal("1.25"), clock)
    assert over_budget.models_called == []
