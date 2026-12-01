"""Parameter-neighborhood variants: each numeric parameter nudged by ±20%, one at a time.

A strategy whose edge exists only at its exact parameters is curve-fitted; its
neighbors are the cheapest test of that. Variants are built from the spec's
dumped dict and re-validated, so a variant is always a legal spec.
"""

import math
from dataclasses import dataclass
from typing import Any, Final, get_args

from pydantic import BaseModel, ValidationError

from engine.strategyspec.spec import Condition, StrategySpec

PERTURBATION_FRACTION: Final = 0.2
# Rounds away float noise such as -0.05 * 1.2 = -0.06000000000000001.
FLOAT_DECIMALS: Final = 10
# equity_fraction is deliberately absent: position size scales returns and
# drawdown but cannot turn a losing rule set into a winning one.
PERTURBED_SPEC_FIELDS: Final = ("stop_loss_fraction", "take_profit_fraction", "max_hold_candles")

CONDITION_MODELS: Final[dict[str, type[BaseModel]]] = {
    get_args(model.model_fields["block"].annotation)[0]: model
    for model in get_args(get_args(Condition)[0])
}

PathKey = str | int


@dataclass(frozen=True)
class ParameterVariant:
    name: str
    path: str
    original_value: float
    perturbed_value: float
    spec: StrategySpec


def parameter_variants(
    spec: StrategySpec, perturbation_fraction: float = PERTURBATION_FRACTION
) -> list[ParameterVariant]:
    """Variants in spec order: entry conditions first, then exits; minus before plus.

    Integer parameters are rounded half up. A nudge that leaves the field's
    validated range is dropped — the neighbor does not exist at that scale
    edge, and substituting the boundary value can create degenerate rules.
    A variant equal to the original after rounding is dropped too (it would
    only repeat the train backtest), as is one breaking a rule that ties
    fields together (an hour_of_day start nudged onto its end).
    Non-numeric parameters (operators, relations, day_of_week days) are never perturbed.
    """
    dumped = spec.model_dump()
    variants: list[ParameterVariant] = []
    for path, model, field_name in _numeric_parameter_paths(dumped):
        original = _value_at(dumped, path)
        for direction in (-1, 1):
            factor = 1 + direction * perturbation_fraction
            perturbed = _perturbed_value(model, field_name, original, factor)
            if perturbed == original:
                continue
            mutated = spec.model_dump()
            _set_value_at(mutated, path, perturbed)
            try:
                variant_spec = StrategySpec.model_validate(mutated)
            except ValidationError:
                continue
            path_text = _path_text(path)
            variants.append(
                ParameterVariant(
                    name=f"{path_text} x{factor:g}",
                    path=path_text,
                    original_value=original,
                    perturbed_value=perturbed,
                    spec=variant_spec,
                )
            )
    return variants


def _numeric_parameter_paths(
    dumped: dict[str, Any],
) -> list[tuple[tuple[PathKey, ...], type[BaseModel], str]]:
    paths: list[tuple[tuple[PathKey, ...], type[BaseModel], str]] = []
    for item_index, item in enumerate(dumped["entry"]["all"]):
        if "any" in item:
            for condition_index, condition in enumerate(item["any"]):
                prefix: tuple[PathKey, ...] = ("entry", "all", item_index, "any", condition_index)
                paths += _condition_paths(prefix, condition)
        else:
            paths += _condition_paths(("entry", "all", item_index), item)
    for field_name in PERTURBED_SPEC_FIELDS:
        if dumped[field_name] is not None:
            paths.append(((field_name,), StrategySpec, field_name))
    return paths


def _condition_paths(
    prefix: tuple[PathKey, ...], condition: dict[str, Any]
) -> list[tuple[tuple[PathKey, ...], type[BaseModel], str]]:
    model = CONDITION_MODELS[condition["block"]]
    return [
        ((*prefix, field_name), model, field_name)
        for field_name, value in condition.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    ]


def _perturbed_value(
    model: type[BaseModel], field_name: str, original: float, factor: float
) -> float:
    """The nudged value, or the original when the nudge leaves the field's range.

    Returning the original makes the caller drop the variant. Clamping instead
    would silently test a smaller nudge — and at a bounded scale's edge it
    produces degenerate rules (a range_position threshold of 0.85 x1.2 clamped
    to 1.0 demands close == high exactly, zero trades), which once killed a
    four-gate strategy as "parameter fragility". The neighborhood check only
    tests neighbors that exist.
    """
    minimum, maximum = _field_bounds(model, field_name)
    if isinstance(original, int):
        perturbed_integer = math.floor(original * factor + 0.5)
        if perturbed_integer < minimum or perturbed_integer > maximum:
            return original
        return int(perturbed_integer)
    perturbed = round(original * factor, FLOAT_DECIMALS)
    if perturbed < minimum or perturbed > maximum:
        return original
    return perturbed


def _field_bounds(model: type[BaseModel], field_name: str) -> tuple[float, float]:
    """Inclusive bounds from the field's ge/le constraints.

    Strict gt/lt bounds have no nearest legal value to clamp to, so a field
    using them cannot be perturbed by this module.
    """
    minimum, maximum = -math.inf, math.inf
    for constraint in model.model_fields[field_name].metadata:
        if hasattr(constraint, "gt") or hasattr(constraint, "lt"):
            raise ValueError(f"{model.__name__}.{field_name} has a strict bound; cannot clamp")
        if hasattr(constraint, "ge"):
            minimum = float(constraint.ge)
        if hasattr(constraint, "le"):
            maximum = float(constraint.le)
    return minimum, maximum


def _value_at(container: Any, path: tuple[PathKey, ...]) -> float:
    for key in path:
        container = container[key]
    value: float = container
    return value


def _set_value_at(container: Any, path: tuple[PathKey, ...], value: float) -> None:
    for key in path[:-1]:
        container = container[key]
    container[path[-1]] = value


def _path_text(path: tuple[PathKey, ...]) -> str:
    text = ""
    for key in path:
        text += f"[{key}]" if isinstance(key, int) else (f".{key}" if text else key)
    return text
