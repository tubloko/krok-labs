"""AI generator, reviewer, budget guard and cost accounting, with fake model calls (no network)."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message
from pydantic import SecretStr

from engine.db.models import Hypothesis, ResearchRun
from engine.research.ai.budget import AiBudgetExceededError, ensure_budget_available, month_bounds
from engine.research.ai.client import (
    GENERATOR_MODEL,
    REVIEWER_MODEL,
    AiConfigurationError,
    AiResponseError,
    Effort,
    UsageCost,
    cost_of_message,
    resolve_api_key,
    tool_input_from_message,
    usage_cost,
)
from engine.research.ai.generator import (
    MAX_PAST_HYPOTHESES,
    PRE_REGISTERED_THRESHOLDS,
    GenerationContext,
    HypothesisGenerationError,
    PastHypothesis,
    proposal_tool_schema,
    propose_hypothesis,
    render_generation_context,
)
from engine.research.ai.reviewer import ProjectTestingScale, review_strategy
from engine.strategyspec.spec import StrategySpec

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC_JSON = json.loads(SPEC_FILE.read_text())
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
CALL_COST = UsageCost(1_000, 500, Decimal("0.007"))
VALID_PROPOSAL: dict[str, Any] = {
    "title": "Capitulation bounce",
    "rationale": "Forced sellers overshoot after sharp drops; liquidity providers revert it.",
    "success_criteria": {"min_trades": 80, "min_profit_factor": 1.4, "max_drawdown": 0.3},
    "spec": SPEC_JSON,
}


@dataclass
class FakeCall:
    """Returns the canned tool inputs in order and records what each call was given."""

    responses: list[dict[str, Any]]
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
        self,
        *,
        model: str,
        system: str,
        user_content: str,
        tool_name: str,
        tool_description: str,
        tool_input_schema: dict[str, Any],
        max_tokens: int,
        effort: Effort,
    ) -> tuple[dict[str, Any], UsageCost]:
        self.calls.append({"model": model, "user_content": user_content, "tool_name": tool_name})
        return self.responses[len(self.calls) - 1], CALL_COST


def context(past: list[PastHypothesis] | None = None) -> GenerationContext:
    return GenerationContext(
        symbols=["BTCUSDT", "ETHUSDT"],
        timeframes=["1h", "4h"],
        fee_rate=0.001,
        slippage_fraction=0.0005,
        thresholds=PRE_REGISTERED_THRESHOLDS,
        past_hypotheses=past or [],
    )


def test_valid_proposal_round_trips_in_one_call() -> None:
    fake = FakeCall([VALID_PROPOSAL])
    proposal = propose_hypothesis(fake, context())
    assert len(fake.calls) == 1
    assert fake.calls[0]["model"] == GENERATOR_MODEL
    assert proposal.spec == SPEC
    assert proposal.title == "Capitulation bounce"
    assert proposal.success_criteria.min_trades == 80
    assert proposal.cost == CALL_COST


@pytest.mark.parametrize(
    ("invalid_proposal", "error_location"),
    [
        (
            {**VALID_PROPOSAL, "spec": {**SPEC_JSON, "stop_loss_fraction": 0.9}},
            "stop_loss_fraction",
        ),
        (
            {
                **VALID_PROPOSAL,
                "success_criteria": {**VALID_PROPOSAL["success_criteria"], "min_trades": 30},
            },
            "min_trades must be >= 40",
        ),
    ],
)
def test_invalid_proposal_is_retried_once_with_the_errors(
    invalid_proposal: dict[str, Any], error_location: str
) -> None:
    fake = FakeCall([invalid_proposal, VALID_PROPOSAL])
    proposal = propose_hypothesis(fake, context())
    assert len(fake.calls) == 2
    assert error_location not in fake.calls[0]["user_content"]
    assert error_location in fake.calls[1]["user_content"]
    assert proposal.spec == SPEC
    assert proposal.cost == CALL_COST + CALL_COST


def test_two_invalid_proposals_raise_with_the_spend() -> None:
    invalid = {**VALID_PROPOSAL, "spec": {**SPEC_JSON, "timeframe": "15m"}}
    fake = FakeCall([invalid, invalid, VALID_PROPOSAL])
    with pytest.raises(HypothesisGenerationError) as raised:
        propose_hypothesis(fake, context())
    assert len(fake.calls) == 2
    assert raised.value.cost.usd == Decimal("0.014")


def test_tool_schema_references_resolve_from_its_root() -> None:
    schema = proposal_tool_schema()

    def references(node: Any) -> list[str]:
        if isinstance(node, dict):
            found = [node["$ref"]] if "$ref" in node else []
            return found + [ref for value in node.values() for ref in references(value)]
        if isinstance(node, list):
            return [ref for item in node for ref in references(item)]
        return []

    refs = references(schema)
    assert refs
    for ref in refs:
        assert ref.startswith("#/$defs/")
        assert ref.removeprefix("#/$defs/") in schema["$defs"]


def test_context_lists_status_and_train_numbers_of_at_most_the_cap_past_hypotheses() -> None:
    past = [
        PastHypothesis(
            title=f"idea {number}",
            rationale="first line\nsecond line",
            status="rejected",
            strategy_outline="4h BTCUSDT blocks=rsi",
            train_metrics={"trade_count": 12, "profit_factor": 0.8},
        )
        for number in range(MAX_PAST_HYPOTHESES + 10)
    ]
    rendered = render_generation_context(context(past))
    assert rendered.count("[rejected]") == MAX_PAST_HYPOTHESES
    assert "- [rejected] idea 0 — first line second line | spec: 4h BTCUSDT blocks=rsi" in rendered
    assert f"idea {MAX_PAST_HYPOTHESES - 1} " in rendered
    assert f"idea {MAX_PAST_HYPOTHESES} " not in rendered
    assert '"profit_factor":0.8' in rendered


def hypothesis_row() -> Hypothesis:
    return Hypothesis(
        source="ai",
        title="Capitulation bounce",
        rationale="Forced sellers overshoot.",
        success_criteria={"train_minimum_trade_count": 80},
        status="validated",
    )


def research_run_rows() -> list[ResearchRun]:
    return [
        ResearchRun(
            kind="backtest",
            data_split="train",
            passed=True,
            data_range={"symbols": ["BTCUSDT"], "timeframe": "4h"},
            metrics={
                "check": "train_backtest",
                "trade_count": 61,
                "profit_factor": 1.31,
                "per_symbol_trade_count_ETHUSDT": 40,
                "per_symbol_profit_factor_ETHUSDT": 1.2,
                "skipped_entry_count": 3,
                "skipped_entries_by_symbol": {"ETHUSDT": 3},
            },
        )
    ]


TESTING_SCALE = ProjectTestingScale(tested_hypothesis_count=523, validation_period_touch_count=31)


def test_reviewer_sees_numbers_and_testing_scale_but_never_the_rationale() -> None:
    rows = [
        *research_run_rows(),
        ResearchRun(
            kind="robustness",
            data_split="train",
            passed=True,
            data_range={"symbols": ["BTCUSDT", "ETHUSDT"], "timeframe": "4h"},
            metrics={
                "check": "profit_concentration",
                "top_trades_share_of_gross_profit": 0.41,
                "year_2021_trade_count": 30,
                "year_2021_pf": 1.8,
                "year_2022_trade_count": 31,
                "year_2022_pf": 0.7,
            },
        ),
        ResearchRun(
            kind="backtest",
            data_split="validation",
            passed=True,
            data_range={"symbols": ["BTCUSDT", "ETHUSDT"], "timeframe": "4h"},
            metrics={
                "check": "validation_period",
                "per_symbol_trade_count_ETHUSDT": 12,
                "per_symbol_profit_factor_ETHUSDT": 0.95,
            },
        ),
    ]
    call = FakeCall([{"verdict": "pass", "summary": "Holds up.", "findings": []}])

    review_strategy(call, hypothesis_row(), SPEC, rows, TESTING_SCALE)

    content = call.calls[0]["user_content"]
    assert "Forced sellers overshoot." not in content
    assert "Capitulation bounce" in content
    assert "hypotheses tested by this project so far: 523" in content
    assert "validation-period touches so far" in content and ": 31" in content
    assert "| ETHUSDT | 40 | 1.20 | 3 | 12 | 0.95 |" in content
    assert '"skipped_entry_count":3' in content
    assert "| 2022 | 31 | 0.70 |" in content
    assert '"top_trades_share_of_gross_profit":0.41' in content


def test_review_pass_and_fail_map_to_results() -> None:
    passing = FakeCall([{"verdict": "pass", "summary": "Holds up.", "findings": []}])
    result = review_strategy(passing, hypothesis_row(), SPEC, research_run_rows(), TESTING_SCALE)
    assert passing.calls[0]["model"] == REVIEWER_MODEL
    assert '"profit_factor":1.31' in passing.calls[0]["user_content"]
    assert result.passed

    failing = FakeCall(
        [
            {
                "verdict": "fail",
                "summary": "Too thin.",
                "findings": [
                    {"issue": "fee sensitivity", "severity": "medium", "evidence": "PF 1.31"},
                    {"issue": "too few trades", "severity": "high", "evidence": "61 trades"},
                ],
            }
        ]
    )
    result = review_strategy(failing, hypothesis_row(), SPEC, research_run_rows(), TESTING_SCALE)
    assert not result.passed
    assert result.rejection_reason() == (
        "adversarial review failed: Too thin.; findings:"
        " [high] too few trades (61 trades); [medium] fee sensitivity (PF 1.31)"
    )
    assert [finding["severity"] for finding in result.findings_record()["findings"]] == [
        "high",
        "medium",
    ]


def test_review_pass_with_a_high_severity_finding_fails() -> None:
    contradictory = FakeCall(
        [
            {
                "verdict": "pass",
                "summary": "Fine.",
                "findings": [{"issue": "overfitting", "severity": "high", "evidence": "x"}],
            }
        ]
    )
    assert not review_strategy(
        contradictory, hypothesis_row(), SPEC, research_run_rows(), TESTING_SCALE
    ).passed


@pytest.mark.parametrize(
    ("spent", "raises"),
    [(Decimal("29.99"), False), (Decimal("30"), True), (Decimal("30.01"), True)],
)
def test_budget_guard(spent: Decimal, raises: bool) -> None:
    if raises:
        with pytest.raises(AiBudgetExceededError):
            ensure_budget_available(spent, Decimal("30"))
    else:
        ensure_budget_available(spent, Decimal("30"))


def test_month_bounds_roll_over_the_year() -> None:
    assert month_bounds(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )


def test_cost_from_usage_and_price_table() -> None:
    # 12_345 x $2 + 6_789 x $10 per million; 12_345 x $4 + 6_789 x $20 per million.
    assert usage_cost(GENERATOR_MODEL, 12_345, 6_789).usd == Decimal("0.09258")
    assert usage_cost(REVIEWER_MODEL, 12_345, 6_789).usd == Decimal("0.18516")


def message(content: list[dict[str, Any]], stop_reason: str) -> Message:
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": GENERATOR_MODEL,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 12_000,
                "output_tokens": 6_789,
                "cache_read_input_tokens": 345,
            },
        }
    )


def test_message_cost_counts_cache_tokens_as_input_and_extracts_the_tool_input() -> None:
    response = message(
        [{"type": "tool_use", "id": "toolu_1", "name": "submit_hypothesis", "input": {"a": 1}}],
        "tool_use",
    )
    cost = cost_of_message(GENERATOR_MODEL, response)
    assert (cost.input_tokens, cost.usd) == (12_345, Decimal("0.09258"))
    assert tool_input_from_message(response, "submit_hypothesis", cost) == {"a": 1}


def test_answer_without_the_tool_call_is_an_error_that_keeps_the_cost() -> None:
    response = message([{"type": "text", "text": "Here is my idea..."}], "end_turn")
    cost = cost_of_message(GENERATOR_MODEL, response)
    with pytest.raises(AiResponseError) as raised:
        tool_input_from_message(response, "submit_hypothesis", cost)
    assert raised.value.cost == cost


def test_missing_api_key_fails_with_a_clear_message() -> None:
    assert resolve_api_key(None, {"ANTHROPIC_API_KEY": "from-sdk-env"}) == "from-sdk-env"
    assert resolve_api_key(SecretStr("from-settings"), {}) == "from-settings"
    with pytest.raises(AiConfigurationError, match="KROK_ANTHROPIC_API_KEY"):
        resolve_api_key(SecretStr(""), {})
