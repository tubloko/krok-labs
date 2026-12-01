"""Thin wrapper over the Anthropic SDK: one structured call in, one tool input and its cost out.

Claude Sonnet 5.5 and Claude Opus 5.5 reject forced tool use (tool_choice "any"
or "tool" is a 400), so the call offers exactly one tool with tool_choice "auto"
and parallel tool use disabled, the prompt tells the model to call it, and a
response without that tool call is an error. The returned input is NOT trusted:
callers validate it with pydantic.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, Protocol

import anthropic
from anthropic.types import Message, ToolUseBlock
from pydantic import SecretStr

GENERATOR_MODEL: Final = "claude-sonnet-5-5"
REVIEWER_MODEL: Final = "claude-opus-5-5"
TOKENS_PER_MILLION: Final = Decimal(1_000_000)

Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ModelPrice:
    input_usd_per_million_tokens: Decimal
    output_usd_per_million_tokens: Decimal


# First-party API list prices (Anthropic list prices as of 2026-10).
# Thinking tokens are billed as output and are already inside usage.output_tokens.
MODEL_PRICES: Final[Mapping[str, ModelPrice]] = {
    GENERATOR_MODEL: ModelPrice(Decimal("2.00"), Decimal("10.00")),
    REVIEWER_MODEL: ModelPrice(Decimal("4.00"), Decimal("20.00")),
}


@dataclass(frozen=True)
class UsageCost:
    input_tokens: int
    output_tokens: int
    usd: Decimal

    def __add__(self, other: "UsageCost") -> "UsageCost":
        return UsageCost(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.usd + other.usd,
        )


NO_COST: Final = UsageCost(0, 0, Decimal("0"))


class AiConfigurationError(RuntimeError):
    pass


class AiResponseError(RuntimeError):
    """The model answered but not with a usable tool call; the call was still billed."""

    def __init__(self, message: str, cost: UsageCost) -> None:
        super().__init__(message)
        self.cost = cost


class StructuredCall(Protocol):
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
    ) -> tuple[dict[str, Any], UsageCost]: ...


def usage_cost(model: str, input_tokens: int, output_tokens: int) -> UsageCost:
    price = model_price(model)
    usd = (
        Decimal(input_tokens) * price.input_usd_per_million_tokens
        + Decimal(output_tokens) * price.output_usd_per_million_tokens
    ) / TOKENS_PER_MILLION
    return UsageCost(input_tokens, output_tokens, usd)


def model_price(model: str) -> ModelPrice:
    try:
        return MODEL_PRICES[model]
    except KeyError:
        raise AiConfigurationError(
            f"no price for model {model!r}; add it to MODEL_PRICES before calling it"
        ) from None


def cost_of_message(model: str, message: Message) -> UsageCost:
    usage = message.usage
    # No prompt caching is requested; should the API still report cache tokens,
    # they are charged at the full input rate so spend is never under-counted.
    input_tokens = (
        usage.input_tokens
        + (usage.cache_creation_input_tokens or 0)
        + (usage.cache_read_input_tokens or 0)
    )
    return usage_cost(model, input_tokens, usage.output_tokens)


def tool_input_from_message(message: Message, tool_name: str, cost: UsageCost) -> dict[str, Any]:
    if message.stop_reason == "refusal":
        category = message.stop_details.category if message.stop_details else None
        raise AiResponseError(f"the model declined the request (category: {category})", cost)
    if message.stop_reason == "max_tokens":
        raise AiResponseError("the response hit max_tokens before the tool call finished", cost)
    tool_calls = [
        block
        for block in message.content
        if isinstance(block, ToolUseBlock) and block.name == tool_name
    ]
    if len(tool_calls) != 1:
        raise AiResponseError(
            f"expected exactly one {tool_name!r} tool call, got {len(tool_calls)}"
            f" (stop_reason {message.stop_reason!r})",
            cost,
        )
    return dict(tool_calls[0].input)


class AnthropicStructuredCall:
    """The production StructuredCall. The API key is resolved per call, not at construction."""

    def __init__(self, api_key: SecretStr | None) -> None:
        self._api_key = api_key
        self._client: anthropic.Anthropic | None = None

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
        model_price(model)
        message = self._sdk_client().messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user_content}],
            tools=[
                {
                    "name": tool_name,
                    "description": tool_description,
                    "input_schema": tool_input_schema,
                }
            ],
            tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            output_config={"effort": effort},
        )
        cost = cost_of_message(model, message)
        return tool_input_from_message(message, tool_name, cost), cost

    def ensure_configured(self) -> None:
        """Lets a command fail before any database or model work when no key is set."""
        self._sdk_client()

    def _sdk_client(self) -> anthropic.Anthropic:
        if self._client is None:
            api_key = resolve_api_key(self._api_key, os.environ)
            self._client = anthropic.Anthropic(api_key=api_key)
        return self._client


def resolve_api_key(configured: SecretStr | None, environment: Mapping[str, str]) -> str:
    if configured is not None and configured.get_secret_value().strip():
        return configured.get_secret_value()
    from_sdk_default = environment.get("ANTHROPIC_API_KEY", "").strip()
    if from_sdk_default:
        return from_sdk_default
    raise AiConfigurationError(
        "no Anthropic API key: set KROK_ANTHROPIC_API_KEY (or ANTHROPIC_API_KEY) in the"
        " environment or in .env"
    )
