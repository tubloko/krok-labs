"""Sonnet proposes one hypothesis as structured data; pydantic decides whether it is usable."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from typing import Any, Final, Self

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from engine.research.ai.client import GENERATOR_MODEL, NO_COST, StructuredCall, UsageCost
from engine.research.ai.prompts import (
    GENERATOR_SYSTEM_PROMPT,
    GENERATOR_TOOL_DESCRIPTION,
    GENERATOR_TOOL_NAME,
)
from engine.research.validation.checks import MetricValue, ValidationThresholds
from engine.strategyspec.spec import StrategySpec, strategy_spec_json_schema

# Rejected hypotheses are evidence, so the generator sees the whole history.
# ~40-60 tokens per row keeps even thousands of rows at cents per call; when the
# history outgrows this cap, replace the raw list with per-family summaries
# rather than silently truncating recent evidence.
MAX_PAST_HYPOTHESES: Final = 2000
RATIONALE_SUMMARY_LENGTH: Final = 200
GENERATOR_MAX_TOKENS: Final = 16_000
PRE_REGISTERED_THRESHOLDS: Final = ValidationThresholds()

logger = structlog.get_logger()


class HypothesisGenerationError(RuntimeError):
    def __init__(self, message: str, cost: UsageCost) -> None:
        super().__init__(message)
        self.cost = cost


class SuccessCriteria(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    min_trades: int
    min_profit_factor: float
    max_drawdown: float = Field(gt=0, description="maximum drawdown as a fraction, 0.35 = 35%")

    @model_validator(mode="after")
    def at_least_as_strict_as_pre_registered(self) -> Self:
        thresholds = PRE_REGISTERED_THRESHOLDS
        problems = []
        if self.min_trades < thresholds.train_minimum_trade_count:
            problems.append(f"min_trades must be >= {thresholds.train_minimum_trade_count}")
        if self.min_profit_factor < thresholds.train_minimum_profit_factor:
            problems.append(
                f"min_profit_factor must be >= {thresholds.train_minimum_profit_factor}"
            )
        if self.max_drawdown > thresholds.train_maximum_drawdown_fraction:
            problems.append(f"max_drawdown must be <= {thresholds.train_maximum_drawdown_fraction}")
        if problems:
            raise ValueError("success criteria looser than pre-registered: " + "; ".join(problems))
        return self


class ProposalInput(BaseModel):
    """The generator tool's input, as the model must send it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1)
    success_criteria: SuccessCriteria
    spec: StrategySpec


@dataclass(frozen=True)
class HypothesisProposal:
    title: str
    rationale: str
    success_criteria: SuccessCriteria
    spec: StrategySpec
    ai_model: str
    cost: UsageCost


@dataclass(frozen=True)
class PastHypothesis:
    """What the generator may learn from a past hypothesis.

    Deliberately no rejection reason: it names the gate a hypothesis died at, including
    the validation period, and a generator told which ideas failed the held-out window
    gradually fits that window. Status and train-only numbers are all it gets.
    """

    title: str
    rationale: str
    status: str
    strategy_outline: str | None
    train_metrics: Mapping[str, MetricValue] | None


@dataclass(frozen=True)
class GenerationContext:
    symbols: Sequence[str]
    timeframes: Sequence[str]
    fee_rate: float
    slippage_fraction: float
    thresholds: ValidationThresholds
    past_hypotheses: Sequence[PastHypothesis]


def proposal_tool_schema() -> dict[str, Any]:
    spec_schema = strategy_spec_json_schema()
    # $refs inside the spec point at "#/$defs/...", so the defs move to the tool schema's root.
    definitions = spec_schema.pop("$defs", {})
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "short name of the idea"},
            "rationale": {
                "type": "string",
                "description": "the behavioral or structural reason it should work, first",
            },
            "success_criteria": SuccessCriteria.model_json_schema(),
            "spec": spec_schema,
        },
        "required": ["title", "rationale", "success_criteria", "spec"],
        "additionalProperties": False,
        "$defs": definitions,
    }


def propose_hypothesis(
    client_call: StructuredCall, context: GenerationContext
) -> HypothesisProposal:
    """One retry with the validation errors appended; a second invalid answer raises."""
    user_content = render_generation_context(context)
    total_cost = NO_COST
    for attempt in (1, 2):
        tool_input, cost = client_call(
            model=GENERATOR_MODEL,
            system=GENERATOR_SYSTEM_PROMPT,
            user_content=user_content,
            tool_name=GENERATOR_TOOL_NAME,
            tool_description=GENERATOR_TOOL_DESCRIPTION,
            tool_input_schema=proposal_tool_schema(),
            max_tokens=GENERATOR_MAX_TOKENS,
            effort="high",
        )
        total_cost += cost
        try:
            # Through JSON so the strict spec model judges exactly what the model sent.
            proposal = ProposalInput.model_validate_json(json.dumps(tool_input))
        except ValidationError as error:
            errors = validation_error_lines(error)
            logger.warning("hypothesis_proposal_invalid", attempt=attempt, errors=errors)
            if attempt == 2:
                raise HypothesisGenerationError(
                    "generator returned an invalid proposal twice: " + "; ".join(errors),
                    total_cost,
                ) from error
            user_content = retry_content(user_content, tool_input, errors)
            continue
        return HypothesisProposal(
            title=proposal.title,
            rationale=proposal.rationale,
            success_criteria=proposal.success_criteria,
            spec=proposal.spec,
            ai_model=GENERATOR_MODEL,
            cost=total_cost,
        )
    raise AssertionError("unreachable: the loop returns or raises")


def retry_content(
    original_content: str, rejected_input: dict[str, Any], errors: Sequence[str]
) -> str:
    return "\n\n".join(
        [
            original_content,
            "## Your previous proposal was rejected by validation",
            "```json\n" + json.dumps(rejected_input, sort_keys=True) + "\n```",
            "Errors:\n" + "\n".join(f"- {line}" for line in errors),
            "Fix these errors and submit the corrected proposal with the tool.",
        ]
    )


def validation_error_lines(error: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(part) for part in detail['loc']) or '<root>'}: {detail['msg']}"
        for detail in error.errors()
    ]


def render_generation_context(context: GenerationContext) -> str:
    round_trip_cost = 2 * (context.fee_rate + context.slippage_fraction)
    sections = [
        "## Universe\n"
        f"Symbols: {', '.join(context.symbols)}. Timeframes: {', '.join(context.timeframes)}."
        " Spot, long only, one position per symbol at a time; entries fill at the next"
        " candle's open after the signal candle closes.",
        "## Costs\n"
        f"Fee {context.fee_rate:.2%} per side plus slippage {context.slippage_fraction:.2%}"
        f" per fill: an edge must clear about {round_trip_cost:.1%} per round trip before"
        " it earns anything.",
        "## Pre-registered thresholds "
        f"({context.thresholds.version}, after costs)\n"
        + "\n".join(
            f"- {field.name}: {getattr(context.thresholds, field.name)}"
            for field in fields(context.thresholds)
            if field.name != "version"
        )
        + "\nYour success_criteria must be at least as strict as the train thresholds:"
        f" min_trades >= {context.thresholds.train_minimum_trade_count},"
        f" min_profit_factor >= {context.thresholds.train_minimum_profit_factor},"
        f" max_drawdown <= {context.thresholds.train_maximum_drawdown_fraction}.",
        render_past_hypotheses(context.past_hypotheses),
        "## Task\n"
        "Propose one new hypothesis that is NOT equivalent to any hypothesis above and is"
        " not a parameter variation of a rejected one. Vary the blocks, timeframes and"
        " symbols explored so far. Submit it with the submit_hypothesis tool.",
    ]
    return "\n\n".join(sections)


def render_past_hypotheses(past_hypotheses: Sequence[PastHypothesis]) -> str:
    shown = past_hypotheses[:MAX_PAST_HYPOTHESES]
    if not shown:
        return "## Already tested\nNothing yet: this is the first hypothesis."
    lines = [f"## Already tested ({len(shown)} most recent, newest first)"]
    for past in shown:
        line = f"- [{past.status}] {past.title} — {one_line(past.rationale)}"
        if past.strategy_outline:
            line += f" | spec: {past.strategy_outline}"
        if past.train_metrics:
            line += f" | train: {json.dumps(dict(past.train_metrics), separators=(',', ':'))}"
        lines.append(line)
    return "\n".join(lines)


def strategy_outline(spec: StrategySpec) -> str:
    blocks = sorted({condition.block for condition in spec.entry.conditions()})
    return f"{spec.timeframe} {','.join(spec.symbols)} blocks={','.join(blocks)}"


def one_line(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= RATIONALE_SUMMARY_LENGTH:
        return collapsed
    return collapsed[: RATIONALE_SUMMARY_LENGTH - 1] + "…"
