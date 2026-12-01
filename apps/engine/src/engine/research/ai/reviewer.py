"""Opus reviews a validated strategy adversarially, from the rules and the numbers only.

The hypothesis rationale is deliberately withheld (2026-11-07 audit): a persuasive story
must not buy leniency for weak numbers, so the reviewer sees the title only.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from engine.db.models import Hypothesis, ResearchRun
from engine.research.ai.client import REVIEWER_MODEL, StructuredCall, UsageCost
from engine.research.ai.prompts import (
    REVIEWER_SYSTEM_PROMPT,
    REVIEWER_TOOL_DESCRIPTION,
    REVIEWER_TOOL_NAME,
)
from engine.research.validation.checks import (
    NULL_BASELINE,
    PROFIT_CONCENTRATION,
    TRAIN_BACKTEST,
    VALIDATION_PERIOD,
)
from engine.research.validation.suite import STANDARD_FEE_RATE, STANDARD_SLIPPAGE_FRACTION
from engine.strategyspec.spec import StrategySpec

REVIEWER_MAX_TOKENS: Final = 16_000
SEVERITY_ORDER: Final = ("high", "medium", "low")

Severity = Literal["low", "medium", "high"]
Verdict = Literal["pass", "fail"]

TRAIN_SAMPLING_METRICS: Final = (
    "profit_factor",
    "trade_count",
    "skipped_entry_count",
    "pf_ci_low",
    "pf_ci_high",
    "trade_t_stat",
)
PER_SYMBOL_PROFIT_FACTOR: Final = re.compile(r"^per_symbol_profit_factor_(?P<symbol>[A-Z0-9]+)$")
PER_YEAR_PROFIT_FACTOR: Final = re.compile(r"^year_(?P<year>\d{4})_pf$")


@dataclass(frozen=True)
class ProjectTestingScale:
    """How many shots the project has taken: the posterior discount any survivor needs."""

    tested_hypothesis_count: int
    validation_period_touch_count: int


class ReviewResponseError(RuntimeError):
    def __init__(self, message: str, cost: UsageCost) -> None:
        super().__init__(message)
        self.cost = cost


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    issue: str = Field(min_length=1)
    severity: Severity
    evidence: str


class ReviewInput(BaseModel):
    """The reviewer tool's input, as the model must send it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    verdict: Verdict
    summary: str = Field(min_length=1)
    findings: list[ReviewFinding]


@dataclass(frozen=True)
class ReviewResult:
    verdict: Verdict
    summary: str
    findings: Sequence[ReviewFinding]
    ai_model: str
    cost: UsageCost

    @property
    def passed(self) -> bool:
        return self.verdict == "pass"

    def findings_record(self) -> dict[str, Any]:
        """The reviews.findings jsonb payload."""
        return {
            "summary": self.summary,
            "findings": [finding.model_dump() for finding in sorted_findings(self.findings)],
        }

    def rejection_reason(self) -> str:
        reason = f"adversarial review failed: {self.summary}"
        if self.findings:
            reason += "; findings: " + "; ".join(
                f"[{finding.severity}] {finding.issue} ({finding.evidence})"
                for finding in sorted_findings(self.findings)
            )
        return reason


def review_tool_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "summary": {"type": "string", "description": "two or three sentences"},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "issue": {"type": "string"},
                        "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                        "evidence": {
                            "type": "string",
                            "description": "the concrete numbers this finding rests on",
                        },
                    },
                    "required": ["issue", "severity", "evidence"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["verdict", "summary", "findings"],
        "additionalProperties": False,
    }


def review_strategy(
    client_call: StructuredCall,
    hypothesis: Hypothesis,
    spec: StrategySpec,
    research_run_rows: Sequence[ResearchRun],
    testing_scale: ProjectTestingScale,
) -> ReviewResult:
    tool_input, cost = client_call(
        model=REVIEWER_MODEL,
        system=REVIEWER_SYSTEM_PROMPT,
        user_content=render_review_content(hypothesis, spec, research_run_rows, testing_scale),
        tool_name=REVIEWER_TOOL_NAME,
        tool_description=REVIEWER_TOOL_DESCRIPTION,
        tool_input_schema=review_tool_schema(),
        max_tokens=REVIEWER_MAX_TOKENS,
        effort="high",
    )
    try:
        review = ReviewInput.model_validate_json(json.dumps(tool_input))
    except ValidationError as error:
        raise ReviewResponseError(f"reviewer returned an invalid review: {error}", cost) from error
    return ReviewResult(
        verdict=effective_verdict(review),
        summary=review.summary,
        findings=review.findings,
        ai_model=REVIEWER_MODEL,
        cost=cost,
    )


def effective_verdict(review: ReviewInput) -> Verdict:
    """A 'pass' that carries a high-severity finding contradicts the checklist: it fails."""
    if any(finding.severity == "high" for finding in review.findings):
        return "fail"
    return review.verdict


def render_review_content(
    hypothesis: Hypothesis,
    spec: StrategySpec,
    research_run_rows: Sequence[ResearchRun],
    testing_scale: ProjectTestingScale,
) -> str:
    runs = [
        {
            "kind": run.kind,
            "split": run.data_split,
            "passed": run.passed,
            "range": run.data_range,
            "metrics": run.metrics,
        }
        for run in research_run_rows
    ]
    metrics_by_check = latest_metrics_by_check(research_run_rows)
    train = metrics_by_check.get(TRAIN_BACKTEST, {})
    return "\n\n".join(
        [
            f"## Hypothesis\nTitle: {hypothesis.title} (the rationale is withheld on purpose:"
            " judge the numbers, not the story)",
            "## Project multiple-testing scale\n"
            f"- hypotheses tested by this project so far: {testing_scale.tested_hypothesis_count}\n"
            "- validation-period touches so far (each spends some of the held-out window's"
            f" independence): {testing_scale.validation_period_touch_count}",
            "## Pre-registered success criteria\n" + compact_json(hypothesis.success_criteria),
            "## Strategy spec\n" + compact_json(spec.model_dump(mode="json")),
            "## Random-entry baseline (same symbols, entry counts, exits and costs)\n"
            + compact_json(metrics_by_check.get(NULL_BASELINE, {})),
            "## Profit concentration (train)\n"
            + compact_json(
                {
                    name: value
                    for name, value in metrics_by_check.get(PROFIT_CONCENTRATION, {}).items()
                    if not name.startswith("year_")
                }
            ),
            "## Train sampling uncertainty (reported, not gated: bootstrap 95% interval of"
            " the profit factor, mean-trade t-statistic)\n"
            + compact_json({name: train.get(name) for name in TRAIN_SAMPLING_METRICS}),
            "## Profit factor per symbol\n"
            + per_symbol_table(train, metrics_by_check.get(VALIDATION_PERIOD, {})),
            "## Profit factor per year of entry (train)\n"
            + per_year_table(metrics_by_check.get(PROFIT_CONCENTRATION, {})),
            f"## Research runs (after costs: {STANDARD_FEE_RATE:.2%} fee per side,"
            f" {STANDARD_SLIPPAGE_FRACTION:.2%} slippage per fill)\n" + compact_json(runs),
            "Review it against the checklist and submit the verdict with the submit_review tool.",
        ]
    )


def latest_metrics_by_check(research_run_rows: Sequence[ResearchRun]) -> dict[str, dict[str, Any]]:
    """Rows arrive in recording order, so a later run of the same check wins."""
    return {
        str(run.metrics["check"]): dict(run.metrics)
        for run in research_run_rows
        if "check" in run.metrics
    }


def per_symbol_table(train: Mapping[str, Any], validation: Mapping[str, Any]) -> str:
    symbols = [
        match.group("symbol")
        for name in train
        if (match := PER_SYMBOL_PROFIT_FACTOR.match(name)) is not None
    ]
    if not symbols:
        return "not recorded"
    train_skipped = train.get("skipped_entries_by_symbol") or {}
    lines = [
        "| symbol | train trades | train PF | train entries skipped for cash"
        " | validation trades | validation PF |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for symbol in symbols:
        lines.append(
            f"| {symbol} | {_cell(train.get(f'per_symbol_trade_count_{symbol}'))}"
            f" | {_cell(train.get(f'per_symbol_profit_factor_{symbol}'))}"
            f" | {_cell(train_skipped.get(symbol))}"
            f" | {_cell(validation.get(f'per_symbol_trade_count_{symbol}'))}"
            f" | {_cell(validation.get(f'per_symbol_profit_factor_{symbol}'))} |"
        )
    return "\n".join(lines)


def per_year_table(concentration: Mapping[str, Any]) -> str:
    years = sorted(
        match.group("year")
        for name in concentration
        if (match := PER_YEAR_PROFIT_FACTOR.match(name)) is not None
    )
    if not years:
        return "not recorded"
    lines = ["| year | trades | PF |", "|---|---:|---:|"]
    lines += [
        f"| {year} | {_cell(concentration.get(f'year_{year}_trade_count'))}"
        f" | {_cell(concentration.get(f'year_{year}_pf'))} |"
        for year in years
    ]
    return "\n".join(lines)


def _cell(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def sorted_findings(findings: Sequence[ReviewFinding]) -> list[ReviewFinding]:
    return sorted(findings, key=lambda finding: SEVERITY_ORDER.index(finding.severity))
