"""Funding blocks: settlement-to-bar alignment, the last-N average, no look-ahead."""

import numpy as np
import pandas as pd
import pytest

from engine.strategyspec.blocks import funding_rate_average_signal, funding_rate_level_signal
from engine.strategyspec.interpreter import (
    FundingRequiredError,
    entries_from_spec,
    uses_funding_data,
)
from engine.strategyspec.spec import (
    ComparisonOperator,
    FundingRateAverageCondition,
    FundingRateLevelCondition,
    StrategySpec,
)

HOUR = 3_600_000
# 2024-01-01 00:00 UTC, a funding settlement boundary.
DAY = 1_704_067_200_000

# 00:00 exactly, 08:00 stamped 5 ms late (as Binance does), 16:00 exactly.
SETTLEMENTS = pd.DataFrame(
    {
        "funding_time": [DAY, DAY + 8 * HOUR + 5, DAY + 16 * HOUR],
        "funding_rate": [0.0001, -0.0002, 0.0003],
    }
)


def bars_opening_at(open_times: list[int]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_time": open_times,
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "volume": 1.0,
        }
    )


def level(operator: ComparisonOperator, threshold: float) -> FundingRateLevelCondition:
    return FundingRateLevelCondition(
        block="funding_rate_level", operator=operator, threshold_fraction=threshold
    )


def average(
    count: int, operator: ComparisonOperator, threshold: float
) -> FundingRateAverageCondition:
    return FundingRateAverageCondition(
        block="funding_rate_average",
        settlement_count=count,
        operator=operator,
        threshold_fraction=threshold,
    )


def test_level_on_4h_bars_takes_the_settlement_at_the_close_boundary() -> None:
    # Closes: -4h (before any data), 00:00, 04:00, 08:00, 12:00, 16:00, 20:00.
    candles = bars_opening_at([DAY + hours * HOUR for hours in (-8, -4, 0, 4, 8, 12, 16)])

    # Latest rate by close: none, +1 (00:00 at its close), +1, -2 (08:00:00.005 belongs to
    # the 04:00-08:00 bar), -2, +3 (16:00 at its close), +3; in units of 0.0001.
    assert funding_rate_level_signal(candles, SETTLEMENTS, "4h", level(">=", 0.0)).tolist() == [
        False,
        True,
        True,
        False,
        False,
        True,
        True,
    ]
    assert funding_rate_level_signal(candles, SETTLEMENTS, "4h", level("<=", 0.0)).tolist() == [
        False,
        False,
        False,
        True,
        True,
        False,
        False,
    ]


def test_level_on_1h_bars_switches_on_the_bar_closing_at_the_settlement() -> None:
    # Closes: -1h, 00:00, 07:00, 08:00, 09:00.
    candles = bars_opening_at([DAY + hours * HOUR for hours in (-2, -1, 6, 7, 8)])

    assert funding_rate_level_signal(candles, SETTLEMENTS, "1h", level(">=", 0.0)).tolist() == [
        False,
        True,
        True,
        False,
        False,
    ]


def test_a_settlement_after_the_close_minute_belongs_to_the_next_bar() -> None:
    late_settlement = pd.DataFrame(
        {"funding_time": [DAY + 8 * HOUR + 60_000], "funding_rate": [0.0005]}
    )
    # Closes 08:00 and 09:00; the settlement at 08:01 is not known at the 08:00 close.
    candles = bars_opening_at([DAY + 7 * HOUR, DAY + 8 * HOUR])

    assert funding_rate_level_signal(
        candles, late_settlement, "1h", level(">=", 0.0001)
    ).tolist() == [False, True]


def test_no_funding_at_all_is_false_everywhere() -> None:
    empty = pd.DataFrame(
        {"funding_time": pd.Series(dtype="int64"), "funding_rate": pd.Series(dtype="float64")}
    )
    candles = bars_opening_at([DAY, DAY + 4 * HOUR])

    assert funding_rate_level_signal(candles, empty, "4h", level("<=", 0.01)).tolist() == [
        False,
        False,
    ]
    assert funding_rate_average_signal(candles, empty, "4h", average(2, "<=", 0.01)).tolist() == [
        False,
        False,
    ]


def test_average_is_the_mean_of_the_last_n_settled_rates_and_false_before_n() -> None:
    funding = pd.DataFrame(
        {
            "funding_time": [DAY + hours * HOUR for hours in (0, 8, 16, 24)],
            "funding_rate": [0.0003, -0.0001, 0.0001, 0.0005],
        }
    )
    # Closes 04:00, 12:00, 20:00, 28:00 see 1, 2, 3 and 4 settlements. Means of the last 3:
    # -, -, (3 - 1 + 1) / 3 = 1.0, (-1 + 1 + 5) / 3 = 1.67; in units of 0.0001.
    candles = bars_opening_at([DAY + hours * HOUR for hours in (0, 8, 16, 24)])

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        return funding_rate_average_signal(
            candles, funding, "4h", average(3, operator, threshold)
        ).tolist()

    assert signal("<=", 0.00012) == [False, False, True, False]
    assert signal(">=", 0.00015) == [False, False, False, True]
    assert signal("<=", 0.01) == [False, False, True, True], "fewer than 3 settlements is False"


def test_average_does_not_depend_on_history_outside_its_window() -> None:
    """The scanner fetches only the newest 100 settlements; the backtest holds years."""
    generator = np.random.default_rng(seed=5)
    # Many rates sit exactly on the 0.0001 base rate, as in real data, to expose rounding.
    rates = np.where(
        generator.uniform(size=600) < 0.5, 0.0001, np.round(generator.normal(1e-4, 2e-4, 600), 8)
    )
    funding = pd.DataFrame(
        {"funding_time": [DAY + index * 8 * HOUR for index in range(600)], "funding_rate": rates}
    )
    last_bars = bars_opening_at([DAY + 599 * 8 * HOUR + hours * HOUR for hours in range(0, 40, 4)])
    condition = average(90, ">=", 0.0001)

    full_history = funding_rate_average_signal(last_bars, funding, "4h", condition)
    scanner_window = funding_rate_average_signal(last_bars, funding.iloc[-100:], "4h", condition)

    assert full_history.tolist() == scanner_window.tolist()


@pytest.mark.parametrize(
    "condition",
    [
        {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": 0.0001},
        {
            "block": "funding_rate_average",
            "settlement_count": 9,
            "operator": "<=",
            "threshold_fraction": 0.0001,
        },
    ],
    ids=["level", "average"],
)
@pytest.mark.parametrize("timeframe", ["1h", "4h"])
def test_past_signals_do_not_change_when_later_settlements_and_bars_arrive(
    condition: dict[str, object], timeframe: str
) -> None:
    generator = np.random.default_rng(seed=17)
    bar_hours = 1 if timeframe == "1h" else 4
    candles = bars_opening_at([DAY + bar * bar_hours * HOUR for bar in range(240)])
    funding = pd.DataFrame(
        {
            # 3 ms late on odd settlements, like the exchange's stamps.
            "funding_time": [DAY + index * 8 * HOUR + 3 * (index % 2) for index in range(130)],
            "funding_rate": np.round(generator.normal(1e-4, 1.5e-4, 130), 6),
        }
    )
    spec = StrategySpec.model_validate(
        {
            "name": "funding look-ahead probe",
            "symbols": ["ETHUSDT"],
            "timeframe": timeframe,
            "entry": {"all": [condition]},
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )
    cutoff = 150
    cutoff_close = DAY + cutoff * bar_hours * HOUR
    # What the scanner could fetch when it evaluates the last kept bar, a minute after its close.
    known_at_cutoff = funding[funding["funding_time"] < cutoff_close + 60_000]

    full_history = entries_from_spec(spec, candles, None, funding)
    truncated = entries_from_spec(spec, candles.iloc[:cutoff], None, known_at_cutoff)

    assert full_history.iloc[:cutoff].any() and not full_history.iloc[:cutoff].all()
    assert full_history.iloc[:cutoff].tolist() == truncated.tolist()


def test_funding_block_without_a_funding_frame_raises() -> None:
    spec = StrategySpec.model_validate(
        {
            "name": "crowded longs",
            "symbols": ["ETHUSDT"],
            "timeframe": "4h",
            "entry": {
                "all": [
                    {"block": "candle_position", "operator": ">=", "threshold_fraction": 0.5},
                    {
                        "any": [
                            {"block": "hour_of_day", "start_hour": 0, "end_hour": 8},
                            {
                                "block": "funding_rate_level",
                                "operator": ">=",
                                "threshold_fraction": 0.0,
                            },
                        ]
                    },
                ]
            },
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )

    assert uses_funding_data(spec), "a funding block nested in an AnyOf still counts"
    with pytest.raises(FundingRequiredError):
        entries_from_spec(spec, bars_opening_at([DAY]), None)


def test_spec_without_funding_blocks_needs_no_funding() -> None:
    spec = StrategySpec.model_validate(
        {
            "name": "plain",
            "symbols": ["ETHUSDT"],
            "timeframe": "4h",
            "entry": {
                "all": [{"block": "candle_position", "operator": ">=", "threshold_fraction": 0.5}]
            },
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )

    assert not uses_funding_data(spec)
    assert entries_from_spec(spec, bars_opening_at([DAY]), None).tolist() == [True]
