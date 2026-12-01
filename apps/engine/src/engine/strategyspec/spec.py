"""The strategy spec: a strategy described as data from a closed vocabulary of blocks.

This is the contract between the AI generator, the backtest interpreter and the
live scanner. Every range here is deliberate: it bounds what a generated
strategy can express, so out-of-range specs are rejected rather than clamped.
"""

from collections.abc import Iterator
from typing import Annotated, Any, Final, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SPEC_SCHEMA_VERSION: Final = "7"
MAX_ENTRY_CONDITIONS: Final = 5

ComparisonOperator = Literal["<=", ">="]
Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]+$")]
UtcHour = Annotated[int, Field(ge=0, le=23)]
Weekday = Annotated[int, Field(ge=0, le=6)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class PriceChangeCondition(StrictModel):
    """close[t] / close[t - lookback_candles] - 1 compared to threshold_fraction."""

    block: Literal["price_change"]
    lookback_candles: int = Field(ge=1, le=500)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.9, le=0.9)

    @field_validator("threshold_fraction")
    @classmethod
    def threshold_is_not_zero(cls, value: float) -> float:
        if value == 0:
            raise ValueError("threshold_fraction must be non-zero")
        return value


class MovingAverageCondition(StrictModel):
    """Close strictly above or below its simple moving average."""

    block: Literal["moving_average"]
    window_candles: int = Field(ge=2, le=500)
    relation: Literal["close_above", "close_below"]


class RsiCondition(StrictModel):
    block: Literal["rsi"]
    period: int = Field(ge=2, le=100)
    operator: ComparisonOperator
    threshold: float = Field(ge=0, le=100)


class VolumeRatioCondition(StrictModel):
    """Volume divided by its simple moving average, compared to threshold_ratio."""

    block: Literal["volume_ratio"]
    window_candles: int = Field(ge=2, le=500)
    operator: ComparisonOperator
    threshold_ratio: float = Field(ge=0.1, le=20)


class RollingExtremeCondition(StrictModel):
    """Distance of close from the rolling high or low, as a fraction of that extreme."""

    block: Literal["rolling_extreme"]
    window_candles: int = Field(ge=2, le=500)
    kind: Literal["high", "low"]
    operator: ComparisonOperator
    distance_fraction: float = Field(ge=0, le=0.9)


class CandlePositionCondition(StrictModel):
    """Where the close sits in the bar's range: 0 at the low, 1 at the high."""

    block: Literal["candle_position"]
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=0, le=1)


class BtcRegimeCondition(StrictModel):
    """BTC close strictly above or below its own simple moving average."""

    block: Literal["btc_regime"]
    window_candles: int = Field(ge=10, le=500)
    relation: Literal["above", "below"]


class RelativeChangeVsBtcCondition(StrictModel):
    """The symbol's close-to-close change minus BTC's over the same lookback.

    Zero is a legal threshold: comparing to zero asks whether the symbol is
    lagging (<=) or leading (>=) BTC.
    """

    block: Literal["relative_change_vs_btc"]
    lookback_candles: int = Field(ge=1, le=500)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.9, le=0.9)


class AverageRangeFractionCondition(StrictModel):
    """Simple mean of the true range over the window, as a fraction of the current close."""

    block: Literal["average_range_fraction"]
    window_candles: int = Field(ge=2, le=500)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=0.001, le=0.5)


class HourOfDayCondition(StrictModel):
    """The bar's open_time UTC hour inside [start_hour, end_hour), wrapping past midnight.

    start_hour > end_hour wraps: 22 -> 2 holds for hours 22, 23, 0 and 1. Equal
    hours are rejected: the window would be every hour, a condition that is always true.
    """

    block: Literal["hour_of_day"]
    start_hour: UtcHour
    end_hour: UtcHour

    @model_validator(mode="after")
    def window_is_not_the_whole_day(self) -> "HourOfDayCondition":
        if self.start_hour == self.end_hour:
            raise ValueError("start_hour and end_hour must differ")
        return self


class DayOfWeekCondition(StrictModel):
    """The bar's open_time UTC weekday (Monday = 0 ... Sunday = 6) is one of days.

    All seven days are rejected: that set is always true.
    """

    block: Literal["day_of_week"]
    days: list[Weekday] = Field(min_length=1, max_length=6)

    @field_validator("days")
    @classmethod
    def days_are_unique_and_sorted(cls, days: list[int]) -> list[int]:
        if len(set(days)) != len(days):
            raise ValueError("days must be unique")
        return sorted(days)


class RoundLevelDistanceCondition(StrictModel):
    """Distance of close from the nearest round price level, as a fraction of close.

    The largest possible distance is 0.05 (half a step at the bottom of a decade),
    hence the threshold cap; see blocks.round_level_distance for the step contract.
    """

    block: Literal["round_level_distance"]
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=0.0005, le=0.05)


class FundingRateLevelCondition(StrictModel):
    """The evaluated symbol's perpetual funding rate most recently settled by the bar's close.

    A funding rate is the periodic payment between perpetual-futures longs and
    shorts (Binance USDT-M, every 8h at 00/08/16 UTC); positive means longs pay
    shorts, a crowded-long market. Zero is a legal threshold: the sign is the
    story. Bars before the first settlement are False.
    """

    block: Literal["funding_rate_level"]
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.01, le=0.01)


class FundingRateAverageCondition(StrictModel):
    """Simple mean of the last settlement_count funding rates settled by the bar's close.

    False until settlement_count settlements exist. Zero is a legal threshold.
    """

    block: Literal["funding_rate_average"]
    settlement_count: int = Field(ge=2, le=90)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.01, le=0.01)


class OpenInterestChangeCondition(StrictModel):
    """oi[t] / oi[t - lookback_candles] - 1 on the evaluated symbol's perpetual open interest.

    Open interest is the total size of the perpetual-futures positions still open
    (Binance USDT-M, base-asset units): rising means new leverage is entering, falling
    means positions are being closed or liquidated. oi[t] is the last 5-minute value
    published by bar t's close. Zero is a legal threshold: the direction is the story.
    False until both bars have a value. The lookback stops at 120 bars (20 days on
    4h) so the live scanner's exchange window (about 30 days) always covers it.
    """

    block: Literal["open_interest_change"]
    lookback_candles: int = Field(ge=1, le=120)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.9, le=2)


class OpenInterestRatioCondition(StrictModel):
    """oi[t] divided by the simple mean of oi over the window_candles bars ending at t.

    oi is the evaluated symbol's perpetual open interest as published by each bar's close
    (see open_interest_change). False until every bar of the window has a value; the
    window stops at 120 bars for the same reason as open_interest_change's lookback.
    """

    block: Literal["open_interest_ratio"]
    window_candles: int = Field(ge=2, le=120)
    operator: ComparisonOperator
    threshold_ratio: float = Field(ge=0.2, le=5)


class TopTraderRatioLevelCondition(StrictModel):
    """The evaluated symbol's top-trader long/short position ratio as published by the bar's close.

    The ratio is the long position size of the exchange's top traders (its accounts with
    the largest margin balances, Binance USDT-M) over their short position size: 2.0 means
    they hold twice as much long as short, below 1.0 they lean short. Like open interest it
    is a 5-minute value, aligned to bars the same way (the last one published by the
    close). False before the first value.
    """

    block: Literal["top_trader_ratio_level"]
    operator: ComparisonOperator
    threshold_ratio: float = Field(ge=0.2, le=5)


class TopTraderRatioChangeCondition(StrictModel):
    """ratio[t] / ratio[t - lookback_candles] - 1 on the top-trader long/short position ratio.

    ratio[t] is the value top_trader_ratio_level compares. Zero is a legal threshold: the
    direction is the story. False until both bars have a value; the lookback stops at 120
    bars for the same reason as open_interest_change's.
    """

    block: Literal["top_trader_ratio_change"]
    lookback_candles: int = Field(ge=1, le=120)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=-0.9, le=2)


class ConsecutiveBarsCondition(StrictModel):
    """At least minimum_count same-direction bars in a row, ending at the current bar.

    A bar is up when close > open and down when close < open; a bar with
    close == open (a doji) belongs to neither direction and breaks any streak.
    """

    block: Literal["consecutive_bars"]
    direction: Literal["up", "down"]
    minimum_count: int = Field(ge=2, le=10)


class RangePositionCondition(StrictModel):
    """Where the close sits in the window's band: 0 at the lowest low, 1 at the highest high.

    The normalized location between both extremes, unlike rolling_extreme, which
    measures the distance to one extreme as a fraction of that extreme.
    """

    block: Literal["range_position"]
    window_candles: int = Field(ge=10, le=500)
    operator: ComparisonOperator
    threshold_fraction: float = Field(ge=0, le=1)


class BarsSinceHighCondition(StrictModel):
    """Bars since the window's highest high: 0 when the current bar set it.

    The time dimension of a drawdown, how old the high is. threshold_bars must
    stay below window_candles: the age never exceeds window_candles - 1.
    """

    block: Literal["bars_since_high"]
    window_candles: int = Field(ge=10, le=500)
    operator: ComparisonOperator
    threshold_bars: int = Field(ge=1, le=499)

    @model_validator(mode="after")
    def threshold_is_inside_the_window(self) -> "BarsSinceHighCondition":
        if self.threshold_bars >= self.window_candles:
            raise ValueError("threshold_bars must be less than window_candles")
        return self


Condition = Annotated[
    PriceChangeCondition
    | MovingAverageCondition
    | RsiCondition
    | VolumeRatioCondition
    | RollingExtremeCondition
    | CandlePositionCondition
    | BtcRegimeCondition
    | RelativeChangeVsBtcCondition
    | AverageRangeFractionCondition
    | HourOfDayCondition
    | DayOfWeekCondition
    | RoundLevelDistanceCondition
    | FundingRateLevelCondition
    | FundingRateAverageCondition
    | OpenInterestChangeCondition
    | OpenInterestRatioCondition
    | TopTraderRatioLevelCondition
    | TopTraderRatioChangeCondition
    | ConsecutiveBarsCondition
    | RangePositionCondition
    | BarsSinceHighCondition,
    Field(discriminator="block"),
]


class AnyOf(StrictModel):
    """True when at least one of its conditions is true."""

    any: list[Condition] = Field(min_length=2, max_length=4)


class ConditionGroup(StrictModel):
    """True when every item is true; an item is a condition or an AnyOf group."""

    all: list[Condition | AnyOf] = Field(min_length=1)

    @field_validator("all")
    @classmethod
    def condition_count_is_capped(cls, items: list[Condition | AnyOf]) -> list[Condition | AnyOf]:
        condition_count = sum(len(item.any) if isinstance(item, AnyOf) else 1 for item in items)
        if condition_count > MAX_ENTRY_CONDITIONS:
            raise ValueError(
                f"at most {MAX_ENTRY_CONDITIONS} conditions in total, got {condition_count}"
            )
        return items

    def conditions(self) -> Iterator[Condition]:
        for item in self.all:
            if isinstance(item, AnyOf):
                yield from item.any
            else:
                yield item


class StrategySpec(StrictModel):
    """A long-only strategy: enter on the next bar's open after the entry group is true.

    Exits: the stop loss always, the take profit when set, and a time exit after
    max_hold_candles. Fractions are plain ratios (0.01 = 1%).
    """

    # Older versions stay accepted so specs stored under earlier vocabularies still load.
    spec_schema_version: Literal["1", "2", "3", "4", "5", "6", "7"] = SPEC_SCHEMA_VERSION
    name: str = Field(min_length=1, max_length=80)
    symbols: list[Symbol] = Field(min_length=1)
    timeframe: Literal["1h", "4h"]
    entry: ConditionGroup
    stop_loss_fraction: float = Field(ge=0.005, le=0.25)
    take_profit_fraction: float | None = Field(default=None, ge=0.005, le=0.5)
    max_hold_candles: int = Field(ge=1, le=200)
    equity_fraction: float = Field(gt=0, le=1)

    @field_validator("symbols")
    @classmethod
    def symbols_are_unique(cls, symbols: list[str]) -> list[str]:
        if len(set(symbols)) != len(symbols):
            raise ValueError("symbols must be unique")
        return symbols


def strategy_spec_json_schema() -> dict[str, Any]:
    return StrategySpec.model_json_schema()
