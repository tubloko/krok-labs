"""Open-interest blocks: row-to-bar alignment by publication, change and ratio, no look-ahead."""

import numpy as np
import pandas as pd
import pytest

from engine.marketdata.open_interest import RECENT_OPEN_INTEREST_DAYS
from engine.strategyspec.blocks import (
    open_interest_at_bar_close,
    open_interest_change_signal,
    open_interest_ratio_signal,
)
from engine.strategyspec.interpreter import (
    OpenInterestRequiredError,
    entries_from_spec,
    uses_open_interest_data,
)
from engine.strategyspec.spec import (
    ComparisonOperator,
    OpenInterestChangeCondition,
    OpenInterestRatioCondition,
    StrategySpec,
)

SECOND = 1_000
MINUTE = 60_000
FIVE_MINUTES = 5 * MINUTE
HOUR = 3_600_000
FOUR_HOURS = 4 * HOUR
# 2024-01-01 00:00 UTC.
DAY = 1_704_067_200_000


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


def open_interest_rows(times: list[int], values: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_interest_time": pd.Series(times, dtype="int64"),
            "sum_open_interest": pd.Series(values, dtype="float64"),
            "sum_open_interest_value": pd.Series([value * 50 for value in values], dtype="float64"),
        }
    )


def change(
    lookback: int, operator: ComparisonOperator, threshold: float
) -> OpenInterestChangeCondition:
    return OpenInterestChangeCondition(
        block="open_interest_change",
        lookback_candles=lookback,
        operator=operator,
        threshold_fraction=threshold,
    )


def ratio(
    window: int, operator: ComparisonOperator, threshold: float
) -> OpenInterestRatioCondition:
    return OpenInterestRatioCondition(
        block="open_interest_ratio",
        window_candles=window,
        operator=operator,
        threshold_ratio=threshold,
    )


def test_a_bar_sees_the_row_stamped_five_minutes_before_its_close_not_the_one_at_it() -> None:
    # 1h bars closing 08:00 and 09:00. The row stamped 08:00 is published around 08:02,
    # after the scanner has evaluated the 08:00 close at 08:01.
    candles = bars_opening_at([DAY + 7 * HOUR, DAY + 8 * HOUR])
    rows = open_interest_rows(
        [DAY + 8 * HOUR - FIVE_MINUTES, DAY + 8 * HOUR, DAY + 9 * HOUR - FIVE_MINUTES],
        [100.0, 200.0, 300.0],
    )

    assert open_interest_at_bar_close(candles, rows, "1h").tolist() == [100.0, 300.0]


def test_a_row_published_one_second_after_the_close_is_invisible_to_that_bar() -> None:
    candles = bars_opening_at([DAY + 7 * HOUR, DAY + 8 * HOUR])
    published_one_second_late = DAY + 8 * HOUR - FIVE_MINUTES + SECOND
    rows = open_interest_rows([published_one_second_late], [100.0])

    aligned = open_interest_at_bar_close(candles, rows, "1h")

    assert np.isnan(aligned.iloc[0])
    assert aligned.iloc[1] == 100.0
    assert open_interest_change_signal(candles, rows, "1h", change(1, ">=", -0.9)).tolist() == [
        False,
        False,
    ]


# 4h bars closing 04:00, 08:00, 12:00, 16:00, 20:00; one row published at each close from
# the second bar on, except the last bar, which still sees the 16:00 one.
FOUR_HOUR_BARS = bars_opening_at([DAY + bar * FOUR_HOURS for bar in range(5)])


def rows_published_at_closes(values: list[float]) -> pd.DataFrame:
    return open_interest_rows(
        [DAY + (bar + 2) * FOUR_HOURS - FIVE_MINUTES for bar in range(len(values))], values
    )


def test_change_compares_the_aligned_values_lookback_bars_apart() -> None:
    # Aligned per bar: -, 100, 110, 99, 99 (the last bar has no newer row).
    rows = rows_published_at_closes([100.0, 110.0, 99.0])

    def signal(lookback: int, operator: ComparisonOperator, threshold: float) -> list[bool]:
        return open_interest_change_signal(
            FOUR_HOUR_BARS, rows, "4h", change(lookback, operator, threshold)
        ).tolist()

    # Changes over one bar: -, -, +10%, -10%, 0.
    assert signal(1, ">=", 0.05) == [False, False, True, False, False]
    assert signal(1, "<=", -0.05) == [False, False, False, True, False]
    assert signal(1, ">=", 0.0) == [False, False, True, False, True]
    # Over two bars: -, -, -, -1%, -10%.
    assert signal(2, "<=", -0.05) == [False, False, False, False, True]


def test_ratio_is_the_value_over_the_mean_of_its_window_and_false_until_the_window_is_full() -> (
    None
):
    # Aligned per bar: -, 100, 100, 130, 70. Windows of 3 complete from bar 3: mean 110 (ratio
    # 130 / 110 = 1.18) and mean 100 (ratio 0.7); bar 2's window reaches before the first row.
    rows = rows_published_at_closes([100.0, 100.0, 130.0, 70.0])

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        return open_interest_ratio_signal(
            FOUR_HOUR_BARS, rows, "4h", ratio(3, operator, threshold)
        ).tolist()

    assert signal(">=", 1.1) == [False, False, False, True, False]
    assert signal("<=", 0.8) == [False, False, False, False, True]
    assert signal("<=", 5.0) == [False, False, False, True, True]


def test_no_open_interest_at_all_is_false_everywhere() -> None:
    empty = open_interest_rows([], [])

    assert (
        open_interest_change_signal(FOUR_HOUR_BARS, empty, "4h", change(1, "<=", 2.0)).tolist()
        == [False] * 5
    )
    assert (
        open_interest_ratio_signal(FOUR_HOUR_BARS, empty, "4h", ratio(2, "<=", 5.0)).tolist()
        == [False] * 5
    )


def random_open_interest(days: int, seed: int) -> pd.DataFrame:
    """5-minute rows swinging over a four-day cycle with noise, and a few holes like the
    archive's missing rows."""
    generator = np.random.default_rng(seed=seed)
    times = DAY + FIVE_MINUTES * np.arange(days * 288, dtype=np.int64)
    cycle = np.sin(2 * np.pi * np.arange(times.size) / (4 * 288))
    values = 50_000 * np.exp(0.05 * cycle + generator.normal(0, 0.002, times.size))
    kept = generator.uniform(size=times.size) > 0.02
    return open_interest_rows(times[kept].tolist(), np.round(values[kept], 3).tolist())


@pytest.mark.parametrize(
    "condition",
    [
        {
            "block": "open_interest_change",
            "lookback_candles": 120,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
        {
            "block": "open_interest_ratio",
            "window_candles": 120,
            "operator": ">=",
            "threshold_ratio": 1.0,
        },
    ],
    ids=["change", "ratio"],
)
def test_the_scanners_recent_window_gives_the_full_historys_signals(
    condition: dict[str, object],
) -> None:
    """The scanner fetches RECENT_OPEN_INTEREST_DAYS of rows; the backtest holds years.

    At the widest legal lookback and window (120 bars of 4h), the newest bars must still
    signal exactly as in the full history.
    """
    open_interest = random_open_interest(days=200, seed=3)
    candles = bars_opening_at([DAY + bar * FOUR_HOURS for bar in range(200 * 6)])
    spec = spec_with_entry(condition)
    last_bars = 30
    last_close = int(candles["open_time"].iloc[-1]) + FOUR_HOURS
    scanner_rows = open_interest[
        open_interest["open_interest_time"] >= last_close - RECENT_OPEN_INTEREST_DAYS * 24 * HOUR
    ].reset_index(drop=True)
    scanner_candles = candles.iloc[-400:].reset_index(drop=True)

    full_history = entries_from_spec(spec, candles, None, None, open_interest)
    scanner_window = entries_from_spec(spec, scanner_candles, None, None, scanner_rows)

    assert full_history.iloc[-last_bars:].any() and not full_history.iloc[-last_bars:].all()
    assert full_history.iloc[-last_bars:].tolist() == scanner_window.iloc[-last_bars:].tolist()


@pytest.mark.parametrize(
    "condition",
    [
        {
            "block": "open_interest_change",
            "lookback_candles": 6,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
        {
            "block": "open_interest_ratio",
            "window_candles": 12,
            "operator": "<=",
            "threshold_ratio": 1.0,
        },
    ],
    ids=["change", "ratio"],
)
@pytest.mark.parametrize("timeframe", ["1h", "4h"])
def test_past_signals_do_not_change_when_later_rows_and_bars_arrive(
    condition: dict[str, object], timeframe: str
) -> None:
    open_interest = random_open_interest(days=30, seed=11)
    bar_milliseconds = HOUR if timeframe == "1h" else FOUR_HOURS
    candles = bars_opening_at([DAY + bar * bar_milliseconds for bar in range(150)])
    spec = spec_with_entry(condition, timeframe=timeframe)
    cutoff = 100
    cutoff_close = DAY + cutoff * bar_milliseconds
    # Even rows stamped up to a minute after the last kept close: none of them may count.
    known_at_cutoff = open_interest[open_interest["open_interest_time"] < cutoff_close + MINUTE]

    full_history = entries_from_spec(spec, candles, None, None, open_interest)
    truncated = entries_from_spec(spec, candles.iloc[:cutoff], None, None, known_at_cutoff)

    assert full_history.iloc[:cutoff].any() and not full_history.iloc[:cutoff].all()
    assert full_history.iloc[:cutoff].tolist() == truncated.tolist()


def spec_with_entry(*items: dict[str, object], timeframe: str = "4h") -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "name": "open interest probe",
            "symbols": ["ETHUSDT"],
            "timeframe": timeframe,
            "entry": {"all": list(items)},
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )


def test_open_interest_block_without_open_interest_raises() -> None:
    spec = spec_with_entry(
        {
            "any": [
                {"block": "hour_of_day", "start_hour": 0, "end_hour": 8},
                {
                    "block": "open_interest_ratio",
                    "window_candles": 6,
                    "operator": ">=",
                    "threshold_ratio": 1.2,
                },
            ]
        }
    )

    assert uses_open_interest_data(spec), "an open-interest block nested in an AnyOf still counts"
    with pytest.raises(OpenInterestRequiredError):
        entries_from_spec(spec, bars_opening_at([DAY]), None)
