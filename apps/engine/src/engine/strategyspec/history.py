"""How many candle bars a spec's entry conditions need before their values are exact.

Shared by the scanner (how much hot-window history to feed the interpreter) and the
backtests (how much warm-up to load before a sliced window's start).
"""

from typing import Final, assert_never

from engine.strategyspec.spec import (
    AverageRangeFractionCondition,
    BarsSinceHighCondition,
    BtcRegimeCondition,
    CandlePositionCondition,
    Condition,
    ConsecutiveBarsCondition,
    DayOfWeekCondition,
    FundingRateAverageCondition,
    FundingRateLevelCondition,
    HourOfDayCondition,
    MovingAverageCondition,
    OpenInterestChangeCondition,
    OpenInterestRatioCondition,
    PriceChangeCondition,
    RangePositionCondition,
    RelativeChangeVsBtcCondition,
    RollingExtremeCondition,
    RoundLevelDistanceCondition,
    RsiCondition,
    StrategySpec,
    TopTraderRatioChangeCondition,
    TopTraderRatioLevelCondition,
    VolumeRatioCondition,
)

# Wilder's RSI smoothing never fully forgets its seed: after n smoothing steps the seed
# still weighs ((period - 1) / period) ** n. The live frame seeds at its first bar, the
# backtest years earlier; with 10 periods of history (9 periods of steps) the leftover
# weight is about e ** -9 ~ 1e-4 for any period, and the 300-bar floor makes it far
# smaller for the common short periods (period 14: (13/14) ** 286 ~ 6e-10). The live RSI
# is then numerically indistinguishable from the full-history value; a flip would need the
# backtest RSI to sit within that distance of the threshold. Every other block is a
# finite window, exact once full; the factor 2 is margin (average_range_fraction needs
# window + 1 bars because its true range reads the previous close; 2 * window covers it).
RSI_HISTORY_FACTOR: Final = 10
WINDOW_HISTORY_FACTOR: Final = 2
MINIMUM_HISTORY_BARS: Final = 300
# Unreachable with the v7 vocabulary ranges (longest need is 1000 bars); a guard should the
# ranges widen beyond what the hot window holds.
MAXIMUM_HISTORY_BARS: Final = 2000


def required_history_bars(spec: StrategySpec) -> int:
    """Candle bars of history the spec's warm-up needs (the hot window must hold them).

    Funding blocks consume no candle history; their own warm-up (enough
    settlements) is handled inside the block, which is False until it has them.
    Open-interest blocks and top_trader_ratio_change do: they compare values aligned to
    earlier candle bars, so their lookback and window count like the candle blocks'.
    top_trader_ratio_level reads the current bar's value only.
    """
    longest = max(_history_bars(condition) for condition in spec.entry.conditions())
    return min(max(longest, MINIMUM_HISTORY_BARS), MAXIMUM_HISTORY_BARS)


def _history_bars(condition: Condition) -> int:
    match condition:
        case RsiCondition():
            return condition.period * RSI_HISTORY_FACTOR
        case (
            PriceChangeCondition()
            | RelativeChangeVsBtcCondition()
            | OpenInterestChangeCondition()
            | TopTraderRatioChangeCondition()
        ):
            return condition.lookback_candles * WINDOW_HISTORY_FACTOR
        case (
            MovingAverageCondition()
            | VolumeRatioCondition()
            | RollingExtremeCondition()
            | BtcRegimeCondition()
            | AverageRangeFractionCondition()
            | RangePositionCondition()
            | BarsSinceHighCondition()
            | OpenInterestRatioCondition()
        ):
            return condition.window_candles * WINDOW_HISTORY_FACTOR
        case ConsecutiveBarsCondition():
            return condition.minimum_count * WINDOW_HISTORY_FACTOR
        case (
            CandlePositionCondition()
            | HourOfDayCondition()
            | DayOfWeekCondition()
            | RoundLevelDistanceCondition()
            | FundingRateLevelCondition()
            | FundingRateAverageCondition()
            | TopTraderRatioLevelCondition()
        ):
            return 1
        case _:
            assert_never(condition)
