from typing import Any

import pytest
from pydantic import ValidationError

from engine.strategyspec.spec import StrategySpec, strategy_spec_json_schema

CANDLE_POSITION = {"block": "candle_position", "operator": ">=", "threshold_fraction": 0.5}


def spec_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "dip in uptrend",
        "symbols": ["BTCUSDT", "ETHUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": 6,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                },
                {
                    "any": [
                        {"block": "rsi", "period": 14, "operator": "<=", "threshold": 30},
                        {"block": "btc_regime", "window_candles": 200, "relation": "above"},
                    ]
                },
            ]
        },
        "stop_loss_fraction": 0.03,
        "take_profit_fraction": 0.06,
        "max_hold_candles": 12,
        "equity_fraction": 0.5,
    }
    data.update(overrides)
    return data


def test_valid_spec_round_trips_through_json() -> None:
    spec = StrategySpec.model_validate(spec_data())

    assert StrategySpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"leverage": 2}, id="extra field"),
        pytest.param({"entry": {"all": [CANDLE_POSITION] * 6}}, id="more than 5 conditions"),
        pytest.param(
            {"entry": {"all": [CANDLE_POSITION] * 2 + [{"any": [CANDLE_POSITION] * 4}]}},
            id="more than 5 conditions counting the any group",
        ),
        pytest.param(
            {"entry": {"all": [{"any": [CANDLE_POSITION, {"any": [CANDLE_POSITION] * 2}]}]}},
            id="group nested inside any",
        ),
        pytest.param({"stop_loss_fraction": 0.3}, id="stop out of range"),
        pytest.param({"symbols": []}, id="no symbols"),
    ],
)
def test_invalid_spec_is_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StrategySpec.model_validate(spec_data(**overrides))


def test_json_schema_discriminates_conditions_by_block() -> None:
    schema = strategy_spec_json_schema()

    assert '"propertyName": "block"' in str(schema).replace("'", '"')


@pytest.mark.parametrize("stored_version", ["1", "2", "3", "4", "5", "6"])
def test_spec_stored_under_an_older_schema_version_still_validates(stored_version: str) -> None:
    spec = StrategySpec.model_validate(spec_data(spec_schema_version=stored_version))

    assert spec.spec_schema_version == stored_version
    assert StrategySpec.model_validate(spec_data()).spec_schema_version == "7"


def test_relative_change_vs_btc_accepts_a_zero_threshold() -> None:
    relative_change = {
        "block": "relative_change_vs_btc",
        "lookback_candles": 24,
        "operator": "<=",
        "threshold_fraction": 0.0,
    }

    StrategySpec.model_validate(spec_data(entry={"all": [relative_change]}))


def test_json_schema_lists_the_vocabulary_v2_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'relative_change_vs_btc'" in schema_text
    assert "'average_range_fraction'" in schema_text


def test_json_schema_lists_the_vocabulary_v3_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'hour_of_day'" in schema_text
    assert "'day_of_week'" in schema_text
    assert "'round_level_distance'" in schema_text


def test_json_schema_lists_the_vocabulary_v4_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'funding_rate_level'" in schema_text
    assert "'funding_rate_average'" in schema_text


def test_json_schema_lists_the_vocabulary_v5_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'consecutive_bars'" in schema_text
    assert "'range_position'" in schema_text
    assert "'bars_since_high'" in schema_text


@pytest.mark.parametrize(
    "condition",
    [
        {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": 0.0},
        {
            "block": "funding_rate_average",
            "settlement_count": 21,
            "operator": "<=",
            "threshold_fraction": 0.0,
        },
    ],
    ids=["level", "average"],
)
def test_funding_blocks_accept_a_zero_threshold(condition: dict[str, Any]) -> None:
    StrategySpec.model_validate(spec_data(entry={"all": [condition]}))


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(
            {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": 0.02},
            id="level threshold beyond 1%",
        ),
        pytest.param(
            {
                "block": "funding_rate_average",
                "settlement_count": 1,
                "operator": "<=",
                "threshold_fraction": 0.0,
            },
            id="average of one settlement",
        ),
        pytest.param(
            {
                "block": "funding_rate_average",
                "settlement_count": 91,
                "operator": "<=",
                "threshold_fraction": 0.0,
            },
            id="average beyond the scanner's funding window",
        ),
    ],
)
def test_out_of_range_funding_block_is_rejected(condition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StrategySpec.model_validate(spec_data(entry={"all": [condition]}))


OPEN_INTEREST_CHANGE = {
    "block": "open_interest_change",
    "lookback_candles": 6,
    "operator": ">=",
    "threshold_fraction": 0.0,
}
OPEN_INTEREST_RATIO = {
    "block": "open_interest_ratio",
    "window_candles": 30,
    "operator": ">=",
    "threshold_ratio": 1.1,
}


def test_json_schema_lists_the_vocabulary_v6_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'open_interest_change'" in schema_text
    assert "'open_interest_ratio'" in schema_text


@pytest.mark.parametrize(
    "condition", [OPEN_INTEREST_CHANGE, OPEN_INTEREST_RATIO], ids=["change", "ratio"]
)
def test_open_interest_blocks_round_trip_in_a_v6_spec(condition: dict[str, Any]) -> None:
    spec = StrategySpec.model_validate(
        spec_data(spec_schema_version="6", entry={"all": [condition, CANDLE_POSITION]})
    )

    assert spec.spec_schema_version == "6"
    assert StrategySpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(
            {**OPEN_INTEREST_CHANGE, "lookback_candles": 121},
            id="change lookback beyond the scanner's open-interest window",
        ),
        pytest.param({**OPEN_INTEREST_CHANGE, "threshold_fraction": -1.0}, id="change of -100%"),
        pytest.param({**OPEN_INTEREST_RATIO, "window_candles": 1}, id="ratio window of one bar"),
        pytest.param(
            {**OPEN_INTEREST_RATIO, "window_candles": 121},
            id="ratio window beyond the scanner's open-interest window",
        ),
        pytest.param({**OPEN_INTEREST_RATIO, "threshold_ratio": 0.0}, id="ratio threshold 0"),
    ],
)
def test_out_of_range_open_interest_block_is_rejected(condition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StrategySpec.model_validate(spec_data(entry={"all": [condition]}))


TOP_TRADER_RATIO_LEVEL = {
    "block": "top_trader_ratio_level",
    "operator": ">=",
    "threshold_ratio": 2.0,
}
TOP_TRADER_RATIO_CHANGE = {
    "block": "top_trader_ratio_change",
    "lookback_candles": 6,
    "operator": "<=",
    "threshold_fraction": 0.0,
}


def test_json_schema_lists_the_vocabulary_v7_blocks() -> None:
    schema_text = str(strategy_spec_json_schema())

    assert "'top_trader_ratio_level'" in schema_text
    assert "'top_trader_ratio_change'" in schema_text


@pytest.mark.parametrize(
    "condition", [TOP_TRADER_RATIO_LEVEL, TOP_TRADER_RATIO_CHANGE], ids=["level", "change"]
)
def test_long_short_blocks_round_trip_in_a_v7_spec(condition: dict[str, Any]) -> None:
    spec = StrategySpec.model_validate(
        spec_data(entry={"all": [condition, OPEN_INTEREST_CHANGE, CANDLE_POSITION]})
    )

    assert spec.spec_schema_version == "7"
    assert StrategySpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param({**TOP_TRADER_RATIO_LEVEL, "threshold_ratio": 0.1}, id="level below 0.2"),
        pytest.param({**TOP_TRADER_RATIO_LEVEL, "threshold_ratio": 5.5}, id="level above 5"),
        pytest.param({**TOP_TRADER_RATIO_CHANGE, "lookback_candles": 0}, id="change lookback 0"),
        pytest.param(
            {**TOP_TRADER_RATIO_CHANGE, "lookback_candles": 121},
            id="change lookback beyond the scanner's long/short window",
        ),
        pytest.param({**TOP_TRADER_RATIO_CHANGE, "threshold_fraction": -1.0}, id="change of -100%"),
        pytest.param({**TOP_TRADER_RATIO_CHANGE, "threshold_fraction": 2.5}, id="change of +250%"),
    ],
)
def test_out_of_range_long_short_block_is_rejected(condition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StrategySpec.model_validate(spec_data(entry={"all": [condition]}))
