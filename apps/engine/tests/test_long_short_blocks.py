"""Long/short blocks: row-to-bar alignment by publication, level and change, no look-ahead."""

import numpy as np
import pandas as pd
import pytest

from engine.marketdata.long_short import RECENT_LONG_SHORT_DAYS
from engine.strategyspec.blocks import (
    top_trader_ratio_at_bar_close,
    top_trader_ratio_change_signal,
    top_trader_ratio_level_signal,
)
from engine.strategyspec.interpreter import (
    LongShortRequiredError,
    entries_from_spec,
    uses_long_short_data,
)
from engine.strategyspec.spec import (
    ComparisonOperator,
    StrategySpec,
    TopTraderRatioChangeCondition,
    TopTraderRatioLevelCondition,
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


def long_short_rows(times: list[int], ratios: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "long_short_time": pd.Series(times, dtype="int64"),
            "top_trader_position_ratio": pd.Series(ratios, dtype="float64"),
            "account_ratio": pd.Series([ratio * 1.5 for ratio in ratios], dtype="float64"),
            "taker_volume_ratio": pd.Series([1.0] * len(ratios), dtype="float64"),
        }
    )


def level(operator: ComparisonOperator, threshold: float) -> TopTraderRatioLevelCondition:
    return TopTraderRatioLevelCondition(
        block="top_trader_ratio_level", operator=operator, threshold_ratio=threshold
    )


def change(
    lookback: int, operator: ComparisonOperator, threshold: float
) -> TopTraderRatioChangeCondition:
    return TopTraderRatioChangeCondition(
        block="top_trader_ratio_change",
        lookback_candles=lookback,
        operator=operator,
        threshold_fraction=threshold,
    )


def test_a_bar_sees_the_row_stamped_five_minutes_before_its_close_not_the_one_at_it() -> None:
    # 1h bars closing 08:00 and 09:00. The row stamped 08:00 is published around 08:02,
    # after the scanner has evaluated the 08:00 close at 08:01.
    candles = bars_opening_at([DAY + 7 * HOUR, DAY + 8 * HOUR])
    rows = long_short_rows(
        [DAY + 8 * HOUR - FIVE_MINUTES, DAY + 8 * HOUR, DAY + 9 * HOUR - FIVE_MINUTES],
        [1.5, 3.0, 2.5],
    )

    assert top_trader_ratio_at_bar_close(candles, rows, "1h").tolist() == [1.5, 2.5]
    assert top_trader_ratio_level_signal(candles, rows, "1h", level(">=", 2.0)).tolist() == [
        False,
        True,
    ]


def test_a_row_published_one_second_after_the_close_is_invisible_to_that_bar() -> None:
    candles = bars_opening_at([DAY + 7 * HOUR, DAY + 8 * HOUR])
    published_one_second_late = DAY + 8 * HOUR - FIVE_MINUTES + SECOND
    rows = long_short_rows([published_one_second_late], [2.0])

    assert np.isnan(top_trader_ratio_at_bar_close(candles, rows, "1h").iloc[0])
    assert top_trader_ratio_level_signal(candles, rows, "1h", level("<=", 5.0)).tolist() == [
        False,
        True,
    ]
    assert top_trader_ratio_change_signal(candles, rows, "1h", change(1, ">=", -0.9)).tolist() == [
        False,
        False,
    ]


# 4h bars closing 04:00, 08:00, 12:00, 16:00, 20:00; one row published at each close from
# the second bar on, except the last bar, which still sees the 16:00 one.
FOUR_HOUR_BARS = bars_opening_at([DAY + bar * FOUR_HOURS for bar in range(5)])


def rows_published_at_closes(ratios: list[float]) -> pd.DataFrame:
    return long_short_rows(
        [DAY + (bar + 2) * FOUR_HOURS - FIVE_MINUTES for bar in range(len(ratios))], ratios
    )


def test_level_compares_the_aligned_ratio_inclusively_and_is_false_before_the_first_row() -> None:
    # Aligned per bar: -, 2.0, 0.8, 1.25, 1.25.
    rows = rows_published_at_closes([2.0, 0.8, 1.25])

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        return top_trader_ratio_level_signal(
            FOUR_HOUR_BARS, rows, "4h", level(operator, threshold)
        ).tolist()

    assert signal(">=", 2.0) == [False, True, False, False, False]
    assert signal("<=", 1.0) == [False, False, True, False, False]
    assert signal(">=", 1.25) == [False, True, False, True, True]


def test_change_compares_the_aligned_ratios_lookback_bars_apart() -> None:
    # Aligned per bar: -, 2.0, 2.5, 2.0, 2.0 (the last bar has no newer row).
    rows = rows_published_at_closes([2.0, 2.5, 2.0])

    def signal(lookback: int, operator: ComparisonOperator, threshold: float) -> list[bool]:
        return top_trader_ratio_change_signal(
            FOUR_HOUR_BARS, rows, "4h", change(lookback, operator, threshold)
        ).tolist()

    # Changes over one bar: -, -, +25%, -20%, 0.
    assert signal(1, ">=", 0.2) == [False, False, True, False, False]
    assert signal(1, "<=", -0.15) == [False, False, False, True, False]
    assert signal(1, ">=", 0.0) == [False, False, True, False, True]
    # Over two bars: -, -, -, 0, -20%.
    assert signal(2, "<=", -0.1) == [False, False, False, False, True]


def test_no_long_short_rows_at_all_is_false_everywhere() -> None:
    empty = long_short_rows([], [])

    assert (
        top_trader_ratio_level_signal(FOUR_HOUR_BARS, empty, "4h", level("<=", 5.0)).tolist()
        == [False] * 5
    )
    assert (
        top_trader_ratio_change_signal(FOUR_HOUR_BARS, empty, "4h", change(1, "<=", 2.0)).tolist()
        == [False] * 5
    )


def random_long_short(days: int, seed: int) -> pd.DataFrame:
    """5-minute top-trader ratios swinging around 1.6 over a four-day cycle with noise, and
    a few holes like the archive's missing rows."""
    generator = np.random.default_rng(seed=seed)
    times = DAY + FIVE_MINUTES * np.arange(days * 288, dtype=np.int64)
    cycle = np.sin(2 * np.pi * np.arange(times.size) / (4 * 288))
    ratios = 1.6 * np.exp(0.1 * cycle + generator.normal(0, 0.004, times.size))
    kept = generator.uniform(size=times.size) > 0.02
    return long_short_rows(times[kept].tolist(), np.round(ratios[kept], 4).tolist())


@pytest.mark.parametrize(
    "condition",
    [
        {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 1.6},
        {
            "block": "top_trader_ratio_change",
            "lookback_candles": 120,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
    ],
    ids=["level", "change"],
)
def test_the_scanners_recent_window_gives_the_full_historys_signals(
    condition: dict[str, object],
) -> None:
    """The scanner fetches RECENT_LONG_SHORT_DAYS of rows; the backtest holds years.

    At the widest legal lookback (120 bars of 4h), the newest bars must still signal
    exactly as in the full history.
    """
    long_short = random_long_short(days=200, seed=5)
    candles = bars_opening_at([DAY + bar * FOUR_HOURS for bar in range(200 * 6)])
    spec = spec_with_entry(condition)
    last_bars = 30
    last_close = int(candles["open_time"].iloc[-1]) + FOUR_HOURS
    scanner_rows = long_short[
        long_short["long_short_time"] >= last_close - RECENT_LONG_SHORT_DAYS * 24 * HOUR
    ].reset_index(drop=True)
    scanner_candles = candles.iloc[-400:].reset_index(drop=True)

    full_history = entries_from_spec(spec, candles, None, None, None, long_short)
    scanner_window = entries_from_spec(spec, scanner_candles, None, None, None, scanner_rows)

    assert full_history.iloc[-last_bars:].any() and not full_history.iloc[-last_bars:].all()
    assert full_history.iloc[-last_bars:].tolist() == scanner_window.iloc[-last_bars:].tolist()


@pytest.mark.parametrize(
    "condition",
    [
        {"block": "top_trader_ratio_level", "operator": "<=", "threshold_ratio": 1.6},
        {
            "block": "top_trader_ratio_change",
            "lookback_candles": 6,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
    ],
    ids=["level", "change"],
)
@pytest.mark.parametrize("timeframe", ["1h", "4h"])
def test_past_signals_do_not_change_when_later_rows_and_bars_arrive(
    condition: dict[str, object], timeframe: str
) -> None:
    long_short = random_long_short(days=30, seed=13)
    bar_milliseconds = HOUR if timeframe == "1h" else FOUR_HOURS
    candles = bars_opening_at([DAY + bar * bar_milliseconds for bar in range(150)])
    spec = spec_with_entry(condition, timeframe=timeframe)
    cutoff = 100
    cutoff_close = DAY + cutoff * bar_milliseconds
    # Even rows stamped up to a minute after the last kept close: none of them may count.
    known_at_cutoff = long_short[long_short["long_short_time"] < cutoff_close + MINUTE]

    full_history = entries_from_spec(spec, candles, None, None, None, long_short)
    truncated = entries_from_spec(spec, candles.iloc[:cutoff], None, None, None, known_at_cutoff)

    assert full_history.iloc[:cutoff].any() and not full_history.iloc[:cutoff].all()
    assert full_history.iloc[:cutoff].tolist() == truncated.tolist()


def spec_with_entry(*items: dict[str, object], timeframe: str = "4h") -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "name": "long/short probe",
            "symbols": ["ETHUSDT"],
            "timeframe": timeframe,
            "entry": {"all": list(items)},
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )


def test_long_short_block_without_long_short_rows_raises() -> None:
    spec = spec_with_entry(
        {
            "any": [
                {"block": "hour_of_day", "start_hour": 0, "end_hour": 8},
                {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 2.0},
            ]
        }
    )

    assert uses_long_short_data(spec), "a long/short block nested in an AnyOf still counts"
    with pytest.raises(LongShortRequiredError):
        entries_from_spec(spec, bars_opening_at([DAY]), None)
