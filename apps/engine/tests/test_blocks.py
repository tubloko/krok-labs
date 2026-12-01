import math
from typing import Literal

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from engine.strategyspec.blocks import (
    average_range_fraction_signal,
    bar_direction_streak,
    bars_since_high,
    bars_since_high_signal,
    btc_regime_signal,
    candle_position_signal,
    consecutive_bars_signal,
    day_of_week_signal,
    hour_of_day_signal,
    moving_average_signal,
    price_change_signal,
    range_position_signal,
    relative_change_vs_btc_signal,
    rolling_extreme_signal,
    round_level_distance,
    round_level_distance_signal,
    rsi_signal,
    volume_ratio_signal,
    wilder_rsi,
)
from engine.strategyspec.interpreter import entries_from_spec
from engine.strategyspec.spec import (
    AverageRangeFractionCondition,
    BarsSinceHighCondition,
    BtcRegimeCondition,
    CandlePositionCondition,
    ComparisonOperator,
    ConsecutiveBarsCondition,
    DayOfWeekCondition,
    HourOfDayCondition,
    MovingAverageCondition,
    PriceChangeCondition,
    RangePositionCondition,
    RelativeChangeVsBtcCondition,
    RollingExtremeCondition,
    RoundLevelDistanceCondition,
    RsiCondition,
    StrategySpec,
    VolumeRatioCondition,
)


def candles_from(
    close: list[float],
    high: list[float] | None = None,
    low: list[float] | None = None,
    volume: list[float] | None = None,
    open_time: list[int] | None = None,
    open_price: list[float] | None = None,
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_time": open_time if open_time is not None else list(range(len(close))),
            "open": open_price if open_price is not None else close,
            "high": high if high is not None else close,
            "low": low if low is not None else close,
            "close": close,
            "volume": volume if volume is not None else [1.0] * len(close),
        }
    )


def test_price_change_compares_close_to_the_close_lookback_rows_back() -> None:
    candles = candles_from([100.0, 50.0, 125.0, 75.0, 200.0])

    # Changes over 2 rows: -, -, 125/100-1 = 0.25, 75/50-1 = 0.5, 200/125-1 = 0.6.
    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = PriceChangeCondition(
            block="price_change",
            lookback_candles=2,
            operator=operator,
            threshold_fraction=threshold,
        )
        return price_change_signal(candles, condition).tolist()

    assert signal(">=", 0.5) == [False, False, False, True, True]
    assert signal("<=", 0.25) == [False, False, True, False, False]


def test_moving_average_includes_the_current_bar_and_is_strict() -> None:
    candles = candles_from([1.0, 2.0, 3.0, 2.0, 2.0])

    # SMA(3): -, -, 2, 7/3, 7/3.
    def signal(relation: str) -> list[bool]:
        condition = MovingAverageCondition.model_validate(
            {"block": "moving_average", "window_candles": 3, "relation": relation}
        )
        return moving_average_signal(candles, condition).tolist()

    assert signal("close_above") == [False, False, True, False, False]
    assert signal("close_below") == [False, False, False, True, True]


def test_wilder_rsi_seeds_with_a_simple_average_then_smooths_with_one_over_period() -> None:
    close = np.array([10.0, 11.0, 10.0, 12.0, 12.0, 9.0])

    # Period 2. Changes: +1, -1, +2, 0, -3.
    # bar 2: seed gain (1+0)/2 = 0.5, loss (0+1)/2 = 0.5 -> RS 1 -> RSI 50
    # bar 3: gain (0.5*1 + 2)/2 = 1.25, loss (0.5*1 + 0)/2 = 0.25 -> RS 5 -> 100 - 100/6
    # bar 4: gain (1.25 + 0)/2 = 0.625, loss (0.25 + 0)/2 = 0.125 -> RS 5 -> 100 - 100/6
    # bar 5: gain (0.625 + 0)/2 = 0.3125, loss (0.125 + 3)/2 = 1.5625 -> RS 0.2 -> 100 - 100/1.2
    # A simple-average RSI would give 100 on bar 4 (no losses in its window).
    rsi = wilder_rsi(close, period=2)

    assert math.isnan(rsi[0])
    assert math.isnan(rsi[1])
    assert rsi[2:].tolist() == pytest.approx([50.0, 100 - 100 / 6, 100 - 100 / 6, 100 - 100 / 1.2])


def test_rsi_without_losses_is_100_and_flat_prices_are_50() -> None:
    assert wilder_rsi(np.array([1.0, 2.0, 3.0]), period=2)[2] == 100.0
    assert wilder_rsi(np.array([5.0, 5.0, 5.0]), period=2)[2] == 50.0


def test_rsi_signal_is_false_during_warm_up() -> None:
    candles = candles_from([10.0, 11.0, 10.0, 12.0, 12.0, 9.0])
    condition = RsiCondition(block="rsi", period=2, operator=">=", threshold=50)

    assert rsi_signal(candles, condition).tolist() == [False, False, True, True, True, False]


def test_volume_ratio_divides_by_the_average_including_the_current_bar() -> None:
    candles = candles_from([1.0] * 5, volume=[10.0, 30.0, 10.0, 0.0, 0.0])

    # SMA(2) of volume: -, 20, 20, 5, 0 -> ratio: -, 1.5, 0.5, 0, undefined (0/0).
    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = VolumeRatioCondition(
            block="volume_ratio", window_candles=2, operator=operator, threshold_ratio=threshold
        )
        return volume_ratio_signal(candles, condition).tolist()

    assert signal(">=", 1.5) == [False, True, False, False, False]
    assert signal("<=", 0.5) == [False, False, True, True, False]


def test_rolling_extreme_high_measures_close_below_the_highest_high() -> None:
    candles = candles_from(
        close=[9.0, 11.0, 10.0, 8.0, 6.0],
        high=[10.0, 12.0, 11.0, 9.0, 8.0],
        low=[9.0, 11.0, 10.0, 8.0, 6.0],
    )

    # Highest high over 3 rows: -, -, 12, 12, 11 -> distance 1/6, 1/3, 5/11.
    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RollingExtremeCondition(
            block="rolling_extreme",
            window_candles=3,
            kind="high",
            operator=operator,
            distance_fraction=threshold,
        )
        return rolling_extreme_signal(candles, condition).tolist()

    assert signal(">=", 0.25) == [False, False, False, True, True]
    assert signal("<=", 0.2) == [False, False, True, False, False]


def test_rolling_extreme_low_measures_close_above_the_lowest_low() -> None:
    candles = candles_from(
        close=[9.0, 12.0, 5.0, 6.0], high=[9.0, 12.0, 5.0, 6.0], low=[8.0, 10.0, 4.0, 5.0]
    )
    condition = RollingExtremeCondition(
        block="rolling_extreme", window_candles=2, kind="low", operator=">=", distance_fraction=0.5
    )

    # Lowest low over 2 rows: -, 8, 4, 4 -> distance 0.5, 0.25, 0.5.
    assert rolling_extreme_signal(candles, condition).tolist() == [False, True, False, True]


def test_candle_position_is_one_half_when_the_bar_has_no_range() -> None:
    candles = candles_from(
        close=[2.0, 5.0, 10.0, 5.0], high=[10.0, 10.0, 10.0, 5.0], low=[0.0, 0.0, 0.0, 5.0]
    )

    # Positions: 0.2, 0.5, 1.0, and 0.5 for the high == low bar.
    def signal(operator: ComparisonOperator) -> list[bool]:
        condition = CandlePositionCondition(
            block="candle_position", operator=operator, threshold_fraction=0.5
        )
        return candle_position_signal(candles, condition).tolist()

    assert signal(">=") == [False, True, True, True]
    assert signal("<=") == [True, True, False, True]


def test_btc_regime_averages_over_btc_history_before_the_strategy_window() -> None:
    btc_candles = candles_from([100.0] * 10 + [120.0, 80.0])
    # BTC SMA(10): rows 0-8 warm-up, row 9 = 100, row 10 = 102, row 11 = 100.
    candles = candles_from([1.0] * 4, open_time=[8, 9, 10, 11])

    def signal(relation: str) -> list[bool]:
        condition = BtcRegimeCondition.model_validate(
            {"block": "btc_regime", "window_candles": 10, "relation": relation}
        )
        return btc_regime_signal(candles, btc_candles, condition).tolist()

    assert signal("above") == [False, False, True, False]
    assert signal("below") == [False, False, False, True]


def test_average_range_fraction_counts_gaps_from_the_previous_close_as_range() -> None:
    candles = candles_from(
        close=[10.0, 11.0, 12.0, 10.0, 16.0],
        high=[10.5, 11.5, 12.5, 10.5, 17.0],
        low=[9.5, 10.5, 11.0, 9.0, 15.0],
    )

    # True ranges: row 0 has no previous close; 11.5-10 = 1.5; 12.5-11 = 1.5;
    # 12-9 = 3 (previous close 12 above the high 10.5); 17-10 = 7 (previous close
    # 10 below the low 15). Mean over 2 rows / close: -, -, 1.5/12 = 0.125,
    # 2.25/10 = 0.225, 5/16 = 0.3125. High minus low alone would give 1.75/16 on row 4.
    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = AverageRangeFractionCondition(
            block="average_range_fraction",
            window_candles=2,
            operator=operator,
            threshold_fraction=threshold,
        )
        return average_range_fraction_signal(candles, condition).tolist()

    assert signal(">=", 0.225) == [False, False, False, True, True]
    assert signal("<=", 0.125) == [False, False, True, False, False]
    assert signal("<=", 0.5) == [False, False, True, True, True]


def test_relative_change_vs_btc_subtracts_btc_change_matched_by_open_time() -> None:
    candles = candles_from([100.0, 150.0, 120.0, 120.0, 30.0, 60.0])
    btc_candles = candles_from([100.0, 125.0, 100.0, 100.0, 50.0])
    # Symbol changes over 1 row: -, 0.5, -0.2, 0, -0.75, 1.0; BTC: -, 0.25, -0.2, 0, -0.5,
    # and no BTC bar at open_time 5. Relative: -, 0.25 (leading), 0, 0, -0.25 (lagging), -.

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RelativeChangeVsBtcCondition(
            block="relative_change_vs_btc",
            lookback_candles=1,
            operator=operator,
            threshold_fraction=threshold,
        )
        return relative_change_vs_btc_signal(candles, btc_candles, condition).tolist()

    assert signal(">=", 0.0) == [False, True, True, True, False, False]
    assert signal("<=", 0.0) == [False, False, True, True, True, False]
    assert signal(">=", 0.25) == [False, True, False, False, False, False]
    assert signal("<=", -0.25) == [False, False, False, False, True, False]


def test_relative_change_of_btc_against_itself_is_zero_after_warm_up() -> None:
    btc_candles = candles_from([100.0, 103.0, 98.0, 110.0, 90.0, 95.0])

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RelativeChangeVsBtcCondition(
            block="relative_change_vs_btc",
            lookback_candles=2,
            operator=operator,
            threshold_fraction=threshold,
        )
        return relative_change_vs_btc_signal(btc_candles, btc_candles, condition).tolist()

    assert signal(">=", 0.0) == [False, False, True, True, True, True]
    assert signal("<=", 0.0) == [False, False, True, True, True, True]
    assert not any(signal(">=", 0.01))
    assert not any(signal("<=", -0.01))


HOUR_MILLISECONDS = 3_600_000
# 2024-01-01T00:00:00Z, a Monday.
MONDAY_2024_01_01 = 1_704_067_200_000


def test_hour_of_day_is_a_half_open_utc_window() -> None:
    # Hours 0, 1, ..., 5 of 2024-01-01, then 23:00 and the next day's 01:00.
    hours = [0, 1, 2, 3, 4, 5, 23, 25]
    candles = candles_from(
        [1.0] * len(hours), open_time=[MONDAY_2024_01_01 + h * HOUR_MILLISECONDS for h in hours]
    )

    def signal(start_hour: int, end_hour: int) -> list[bool]:
        condition = HourOfDayCondition(
            block="hour_of_day", start_hour=start_hour, end_hour=end_hour
        )
        return hour_of_day_signal(candles, condition).tolist()

    assert signal(2, 4) == [False, False, True, True, False, False, False, False]
    # Wraps across midnight: 23, 0 and 1 hold; the end hour 2 does not.
    assert signal(23, 2) == [True, True, False, False, False, False, True, True]


def test_hour_of_day_window_of_the_whole_day_is_rejected() -> None:
    with pytest.raises(ValidationError):
        HourOfDayCondition(block="hour_of_day", start_hour=5, end_hour=5)


def test_day_of_week_reads_the_utc_weekday_with_monday_zero() -> None:
    # 4h bars at 20:00 UTC from Monday 2024-01-01 to Sunday 2024-01-07, then the
    # next Monday at 00:00: the 20:00 bar's day is its open day, not its close day.
    open_times = [MONDAY_2024_01_01 + (day * 24 + 20) * HOUR_MILLISECONDS for day in range(7)] + [
        MONDAY_2024_01_01 + 7 * 24 * HOUR_MILLISECONDS
    ]
    candles = candles_from([1.0] * len(open_times), open_time=open_times)
    condition = DayOfWeekCondition(block="day_of_week", days=[6, 0, 4])

    assert condition.days == [0, 4, 6]
    assert day_of_week_signal(candles, condition).tolist() == [
        True,
        False,
        False,
        False,
        True,
        False,
        True,
        True,
    ]


@pytest.mark.parametrize(
    "days",
    [pytest.param([1, 1], id="duplicate day"), pytest.param(list(range(7)), id="all seven days")],
)
def test_day_of_week_rejects_duplicate_days_and_the_whole_week(days: list[int]) -> None:
    with pytest.raises(ValidationError):
        DayOfWeekCondition(block="day_of_week", days=days)


def test_round_level_step_is_a_tenth_of_the_close_decade() -> None:
    distance = round_level_distance(pd.Series([76_432.0, 0.1234, 76_000.0, 0.12, 10.5, 2.35]))

    # 76,432: step 1,000, level 76,000 -> 432 / 76,432. 0.1234: step 0.01, level
    # 0.12 -> 0.0034 / 0.1234. Prices on a level are 0. 10.5: step 1, halfway
    # between levels 10 and 11 -> 0.5 / 10.5. 2.35: step 0.1, level 2.3 or 2.4 -> 0.05 / 2.35.
    assert distance.tolist() == pytest.approx(
        [432 / 76_432, 0.0034 / 0.1234, 0.0, 0.0, 0.5 / 10.5, 0.05 / 2.35]
    )


def test_round_level_distance_signal_compares_inclusively() -> None:
    candles = candles_from([76_432.0, 76_000.0, 0.1234])

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RoundLevelDistanceCondition(
            block="round_level_distance", operator=operator, threshold_fraction=threshold
        )
        return round_level_distance_signal(candles, condition).tolist()

    # Distances: 0.005652..., 0, 0.027552...
    assert signal("<=", 0.0057) == [True, True, False]
    assert signal("<=", 0.0056) == [False, True, False]
    assert signal(">=", 0.0056) == [True, False, True]
    assert signal(">=", 0.0276) == [False, False, False]


def test_consecutive_bars_counts_same_direction_runs_and_a_doji_breaks_them() -> None:
    # up, up, up, doji, up, down, down, up
    candles = candles_from(
        close=[2.0, 3.0, 4.0, 4.0, 5.0, 4.0, 3.0, 4.0],
        open_price=[1.0, 2.0, 3.0, 4.0, 4.0, 5.0, 4.0, 3.0],
    )

    def signal(direction: Literal["up", "down"], minimum_count: int) -> list[bool]:
        condition = ConsecutiveBarsCondition(
            block="consecutive_bars", direction=direction, minimum_count=minimum_count
        )
        return consecutive_bars_signal(candles, condition).tolist()

    # The first run starts at the first bar; the up bar after the doji restarts at 1, not 4.
    assert bar_direction_streak(candles).tolist() == [1, 2, 3, 0, 1, 1, 2, 1]
    assert signal("up", 2) == [False, True, True, False, False, False, False, False]
    assert signal("up", 3) == [False, False, True, False, False, False, False, False]
    assert signal("down", 2) == [False, False, False, False, False, False, True, False]
    assert signal("down", 3) == [False] * 8


def test_range_position_locates_the_close_between_the_window_extremes() -> None:
    high = [20.0] + [15.0] * 12
    low = [12.0] * 9 + [10.0] + [12.0] * 3
    close = [14.0] * 9 + [10.0, 15.0, 11.0, 14.0]
    candles = candles_from(close=close, high=high, low=low)

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RangePositionCondition(
            block="range_position",
            window_candles=10,
            operator=operator,
            threshold_fraction=threshold,
        )
        return range_position_signal(candles, condition).tolist()

    # Bar 9: band 10..20 (the 20 is bar 0), close on the low -> 0.0. Bars 10-12: band
    # 10..15 once bar 0 leaves -> close on the high 1.0, then 0.2 and 0.8.
    warm_up = [False] * 9
    assert signal("<=", 0.0) == [*warm_up, True, False, False, False]
    assert signal(">=", 1.0) == [*warm_up, False, True, False, False]
    assert signal("<=", 0.2) == [*warm_up, True, False, True, False]
    assert signal(">=", 0.8) == [*warm_up, False, True, False, True]
    assert signal("<=", 1.0) == [*warm_up, True, True, True, True]


def test_range_position_of_a_flat_window_is_one_half() -> None:
    candles = candles_from(close=[5.0] * 10)

    def signal(operator: ComparisonOperator, threshold: float) -> list[bool]:
        condition = RangePositionCondition(
            block="range_position",
            window_candles=10,
            operator=operator,
            threshold_fraction=threshold,
        )
        return range_position_signal(candles, condition).tolist()

    assert signal(">=", 0.5) == [False] * 9 + [True]
    assert signal("<=", 0.5) == [False] * 9 + [True]
    assert signal("<=", 0.4) == [False] * 10


def test_bars_since_high_resets_when_the_high_is_retouched() -> None:
    high = [10.0, 11.0, 15.0, 12.0, 13.0, 12.0, 11.0, 12.0, 13.0, 14.0, 15.0, 14.0, 13.0, 12.0]
    candles = candles_from(close=high, high=high)

    def signal(operator: ComparisonOperator, threshold: int) -> list[bool]:
        condition = BarsSinceHighCondition(
            block="bars_since_high",
            window_candles=10,
            operator=operator,
            threshold_bars=threshold,
        )
        return bars_since_high_signal(candles, condition).tolist()

    # Bar 9: the 15 of bar 2 is 7 bars old. Bar 10 equals it: the most recent holder
    # wins, so the age is 0 (taking the oldest would give 8, 9, ...), then grows by one.
    ages = bars_since_high(candles["high"], 10).tolist()
    assert all(math.isnan(age) for age in ages[:9])
    assert ages[9:] == [7.0, 0.0, 1.0, 2.0, 3.0]
    warm_up = [False] * 9
    assert signal("<=", 1) == [*warm_up, False, True, True, False, False]
    assert signal(">=", 7) == [*warm_up, True, False, False, False, False]


@pytest.mark.parametrize("threshold_bars", [20, 21])
def test_bars_since_high_threshold_must_be_inside_the_window(threshold_bars: int) -> None:
    with pytest.raises(ValidationError):
        BarsSinceHighCondition(
            block="bars_since_high",
            window_candles=20,
            operator=">=",
            threshold_bars=threshold_bars,
        )

    BarsSinceHighCondition(
        block="bars_since_high", window_candles=20, operator=">=", threshold_bars=19
    )


@pytest.mark.parametrize(
    "condition",
    [
        {
            "block": "price_change",
            "lookback_candles": 3,
            "operator": "<=",
            "threshold_fraction": -0.02,
        },
        {"block": "moving_average", "window_candles": 5, "relation": "close_above"},
        {"block": "rsi", "period": 5, "operator": ">=", "threshold": 55},
        {"block": "volume_ratio", "window_candles": 5, "operator": ">=", "threshold_ratio": 1.2},
        {
            "block": "rolling_extreme",
            "window_candles": 5,
            "kind": "high",
            "operator": "<=",
            "distance_fraction": 0.02,
        },
        {"block": "candle_position", "operator": ">=", "threshold_fraction": 0.6},
        {"block": "btc_regime", "window_candles": 10, "relation": "above"},
        {
            "block": "relative_change_vs_btc",
            "lookback_candles": 5,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
        {
            "block": "average_range_fraction",
            "window_candles": 5,
            "operator": ">=",
            "threshold_fraction": 0.035,
        },
        {"block": "hour_of_day", "start_hour": 22, "end_hour": 3},
        {"block": "day_of_week", "days": [1, 5]},
        {"block": "round_level_distance", "operator": "<=", "threshold_fraction": 0.02},
        {"block": "consecutive_bars", "direction": "up", "minimum_count": 3},
        {
            "block": "range_position",
            "window_candles": 20,
            "operator": ">=",
            "threshold_fraction": 0.8,
        },
        {
            "block": "bars_since_high",
            "window_candles": 20,
            "operator": "<=",
            "threshold_bars": 2,
        },
    ],
    ids=lambda condition: str(condition["block"]),
)
def test_signals_on_past_bars_do_not_change_when_later_bars_arrive(
    condition: dict[str, object],
) -> None:
    generator = np.random.default_rng(seed=11)
    close = 100.0 * np.exp(np.cumsum(generator.normal(0.0, 0.02, size=120)))
    candles = candles_from(
        close=close.tolist(),
        high=(close * 1.01).tolist(),
        low=(close * 0.98).tolist(),
        volume=generator.uniform(1.0, 3.0, size=120).tolist(),
        open_time=[MONDAY_2024_01_01 + bar * HOUR_MILLISECONDS for bar in range(120)],
        open_price=[close[0], *close[:-1].tolist()],
    )
    btc_candles = candles_from(
        (100.0 * np.exp(np.cumsum(generator.normal(0.0, 0.02, size=120)))).tolist(),
        open_time=candles["open_time"].tolist(),
    )
    cutoff = 80
    spec = StrategySpec.model_validate(
        {
            "name": "look-ahead probe",
            "symbols": ["ETHUSDT"],
            "timeframe": "1h",
            "entry": {"all": [condition]},
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )

    full_history = entries_from_spec(spec, candles, btc_candles)
    truncated_history = entries_from_spec(spec, candles.iloc[:cutoff], btc_candles.iloc[:cutoff])

    assert full_history.any()
    assert full_history.iloc[:cutoff].tolist() == truncated_history.tolist()
