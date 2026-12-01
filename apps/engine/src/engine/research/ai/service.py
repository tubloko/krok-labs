"""Glue between the AI agents and the research repository; the caller owns the transaction.

The budget is checked before every call; spend is recorded on the row the call
produced (generation on the hypothesis, review on the review), so the monthly
sum in budget.py sees it as soon as the transaction commits.
"""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy.orm import Session

from engine.db.models import Hypothesis, Strategy
from engine.db.research import (
    StatusTransitionError,
    StrategyMismatchError,
    add_strategy,
    create_hypothesis,
    default_success_criteria,
    latest_strategy,
    list_hypotheses,
    record_review,
    research_runs_for_strategy,
    set_hypothesis_status,
    tested_hypothesis_count,
    validation_period_touch_count,
)
from engine.research.ai.budget import ensure_budget_available, monthly_ai_spend_usd
from engine.research.ai.client import StructuredCall, UsageCost
from engine.research.ai.generator import (
    MAX_PAST_HYPOTHESES,
    PRE_REGISTERED_THRESHOLDS,
    GenerationContext,
    PastHypothesis,
    SuccessCriteria,
    propose_hypothesis,
    strategy_outline,
)
from engine.research.ai.reviewer import ProjectTestingScale, review_strategy
from engine.research.validation.checks import TRAIN_BACKTEST
from engine.research.validation.suite import STANDARD_FEE_RATE, STANDARD_SLIPPAGE_FRACTION
from engine.settings import MarketConfig
from engine.strategyspec.spec import StrategySpec

TRAIN_METRIC_NAMES: Final[tuple[str, ...]] = (
    "trade_count",
    "profit_factor",
    "max_drawdown_fraction",
    "total_return_fraction",
)

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class StoredProposal:
    hypothesis_id: uuid.UUID
    strategy_id: uuid.UUID
    title: str
    cost: UsageCost
    month_to_date_spend_usd: Decimal


@dataclass(frozen=True)
class StoredReview:
    hypothesis_id: uuid.UUID
    review_id: uuid.UUID
    verdict: str
    status: str
    finding_count: int
    cost: UsageCost
    month_to_date_spend_usd: Decimal


def utc_now() -> datetime:
    return datetime.now(UTC)


def generate_and_store(
    session: Session,
    client_call: StructuredCall,
    market_config: MarketConfig,
    monthly_budget_usd: Decimal,
    clock: Clock = utc_now,
) -> StoredProposal:
    spent = monthly_ai_spend_usd(session, clock())
    ensure_budget_available(spent, monthly_budget_usd)
    context = GenerationContext(
        symbols=market_config.symbols,
        timeframes=market_config.aggregated_timeframes,
        fee_rate=STANDARD_FEE_RATE,
        slippage_fraction=STANDARD_SLIPPAGE_FRACTION,
        thresholds=PRE_REGISTERED_THRESHOLDS,
        past_hypotheses=past_hypotheses(session),
    )
    proposal = propose_hypothesis(client_call, context)
    hypothesis = create_hypothesis(
        session,
        source="ai",
        title=proposal.title,
        rationale=proposal.rationale,
        success_criteria=success_criteria_record(proposal.success_criteria),
        ai_model=proposal.ai_model,
        ai_cost_usd=proposal.cost.usd,
    )
    strategy = add_strategy(session, hypothesis.id, proposal.spec.name, proposal.spec)
    return StoredProposal(
        hypothesis_id=hypothesis.id,
        strategy_id=strategy.id,
        title=proposal.title,
        cost=proposal.cost,
        month_to_date_spend_usd=spent + proposal.cost.usd,
    )


def review_and_store(
    session: Session,
    strategy: Strategy,
    client_call: StructuredCall,
    monthly_budget_usd: Decimal,
    clock: Clock = utc_now,
) -> StoredReview:
    hypothesis = session.get(Hypothesis, strategy.hypothesis_id)
    if hypothesis is None:
        raise StrategyMismatchError(f"strategy {strategy.id} has no hypothesis")
    # Checked before paying for a review whose verdict could not be recorded.
    if hypothesis.status != "validated":
        raise StatusTransitionError(
            f"only 'validated' hypotheses are reviewed; {hypothesis.id} is {hypothesis.status!r}"
        )
    spent = monthly_ai_spend_usd(session, clock())
    ensure_budget_available(spent, monthly_budget_usd)
    # Through JSON so the strict spec model accepts what jsonb returns.
    spec = StrategySpec.model_validate_json(json.dumps(strategy.spec))
    review = review_strategy(
        client_call,
        hypothesis,
        spec,
        research_runs_for_strategy(session, strategy.id),
        ProjectTestingScale(
            tested_hypothesis_count=tested_hypothesis_count(session),
            validation_period_touch_count=validation_period_touch_count(session),
        ),
    )
    review_row = record_review(
        session,
        strategy.id,
        verdict=review.verdict,
        findings=review.findings_record(),
        ai_model=review.ai_model,
        ai_cost_usd=review.cost.usd,
    )
    updated = set_hypothesis_status(
        session,
        hypothesis.id,
        "reviewed" if review.passed else "rejected",
        None if review.passed else review.rejection_reason(),
    )
    return StoredReview(
        hypothesis_id=hypothesis.id,
        review_id=review_row.id,
        verdict=review.verdict,
        status=updated.status,
        finding_count=len(review.findings),
        cost=review.cost,
        month_to_date_spend_usd=spent + review.cost.usd,
    )


def success_criteria_record(criteria: SuccessCriteria) -> dict[str, Any]:
    """The default thresholds with the generator's (at least as strict) train criteria applied."""
    return {
        **default_success_criteria(),
        "train_minimum_trade_count": criteria.min_trades,
        "train_minimum_profit_factor": criteria.min_profit_factor,
        "train_maximum_drawdown_fraction": criteria.max_drawdown,
    }


def past_hypotheses(session: Session, limit: int = MAX_PAST_HYPOTHESES) -> list[PastHypothesis]:
    """Newest first, with each one's latest strategy outline and train backtest numbers."""
    summaries = []
    for hypothesis in list_hypotheses(session, limit=limit):
        strategy = latest_strategy(session, hypothesis.id)
        outline = None
        train_metrics = None
        if strategy is not None:
            outline = strategy_outline(StrategySpec.model_validate_json(json.dumps(strategy.spec)))
            train_runs = [
                run
                for run in research_runs_for_strategy(session, strategy.id)
                if run.metrics.get("check") == TRAIN_BACKTEST
            ]
            if train_runs:
                metrics = train_runs[-1].metrics
                train_metrics = {
                    name: metrics[name] for name in TRAIN_METRIC_NAMES if name in metrics
                }
        summaries.append(
            PastHypothesis(
                title=hypothesis.title,
                rationale=hypothesis.rationale,
                status=hypothesis.status,
                strategy_outline=outline,
                train_metrics=train_metrics,
            )
        )
    return summaries
