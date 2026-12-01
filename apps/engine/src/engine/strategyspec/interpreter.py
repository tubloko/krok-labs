"""Evaluates a strategy spec into entry signals."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal, assert_never

import numpy as np
import pandas as pd

from engine.marketdata.timeframes import timeframe_milliseconds
from engine.research.loader import (
    ResearchDataNotFoundError,
    load_research_candles,
    load_research_funding,
    load_research_long_short,
    load_research_open_interest,
)
from engine.strategyspec.blocks import (
    average_range_fraction_signal,
    bars_since_high_signal,
    btc_regime_signal,
    candle_position_signal,
    consecutive_bars_signal,
    day_of_week_signal,
    funding_rate_average_signal,
    funding_rate_level_signal,
    hour_of_day_signal,
    long_short_rows_by_bar_close,
    moving_average_signal,
    open_interest_change_signal,
    open_interest_ratio_signal,
    open_interest_rows_by_bar_close,
    price_change_signal,
    range_position_signal,
    relative_change_vs_btc_signal,
    rolling_extreme_signal,
    round_level_distance_signal,
    rsi_signal,
    settlements_settled_by_bar_close,
    top_trader_ratio_change_signal,
    top_trader_ratio_level_signal,
    volume_ratio_signal,
)
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.spec import (
    AnyOf,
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
from engine.utc import milliseconds_from_datetime

BTC_SYMBOL = "BTCUSDT"

EntryDataSource = Literal["btc_candles", "funding", "open_interest", "long_short"]


class BtcCandlesRequiredError(ValueError):
    pass


class FundingRequiredError(ValueError):
    pass


class OpenInterestRequiredError(ValueError):
    pass


class LongShortRequiredError(ValueError):
    pass


BTC_DATA_CONDITIONS: Final = (BtcRegimeCondition, RelativeChangeVsBtcCondition)
FUNDING_DATA_CONDITIONS: Final = (FundingRateLevelCondition, FundingRateAverageCondition)
OPEN_INTEREST_DATA_CONDITIONS: Final = (OpenInterestChangeCondition, OpenInterestRatioCondition)
LONG_SHORT_DATA_CONDITIONS: Final = (TopTraderRatioLevelCondition, TopTraderRatioChangeCondition)


def uses_btc_data(spec: StrategySpec) -> bool:
    return any(isinstance(condition, BTC_DATA_CONDITIONS) for condition in spec.entry.conditions())


def uses_funding_data(spec: StrategySpec) -> bool:
    return any(
        isinstance(condition, FUNDING_DATA_CONDITIONS) for condition in spec.entry.conditions()
    )


def uses_open_interest_data(spec: StrategySpec) -> bool:
    return any(
        isinstance(condition, OPEN_INTEREST_DATA_CONDITIONS)
        for condition in spec.entry.conditions()
    )


def uses_long_short_data(spec: StrategySpec) -> bool:
    return any(
        isinstance(condition, LONG_SHORT_DATA_CONDITIONS) for condition in spec.entry.conditions()
    )


def entries_from_spec(
    spec: StrategySpec,
    candles: pd.DataFrame,
    btc_candles: pd.DataFrame | None,
    funding: pd.DataFrame | None = None,
    open_interest: pd.DataFrame | None = None,
    long_short: pd.DataFrame | None = None,
) -> "pd.Series[bool]":
    """Raw entry signals on signal bars: AND over `entry.all`, OR inside each AnyOf.

    btc_candles are BTC candles on the spec's timeframe; they are required when
    the spec uses a block that reads BTC (btc_regime, relative_change_vs_btc) and
    are matched to `candles` by open_time. funding holds the settlements of the
    symbol the candles belong to (funding_time, funding_rate), required when the
    spec uses a funding block; the blocks align it to each bar's close, so rows
    settled after the last bar are harmless. open_interest holds the symbol's 5-minute
    open-interest rows (open_interest_time, sum_open_interest, ...), required when the
    spec uses an open-interest block and aligned the same way; long_short its 5-minute
    long/short rows (long_short_time, top_trader_position_ratio, ...), required by the
    long/short blocks and aligned like open interest.
    """
    if btc_candles is None and uses_btc_data(spec):
        raise BtcCandlesRequiredError(
            f"strategy {spec.name!r} uses a BTC-relative block, so btc_candles are required"
        )
    if funding is None and uses_funding_data(spec):
        raise FundingRequiredError(
            f"strategy {spec.name!r} uses a funding block, so the symbol's funding is required"
        )
    if open_interest is None and uses_open_interest_data(spec):
        raise OpenInterestRequiredError(
            f"strategy {spec.name!r} uses an open-interest block, so the symbol's open interest"
            " is required"
        )
    if long_short is None and uses_long_short_data(spec):
        raise LongShortRequiredError(
            f"strategy {spec.name!r} uses a long/short block, so the symbol's long/short ratios"
            " are required"
        )
    inputs = _BlockInputs(spec.timeframe, candles, btc_candles, funding, open_interest, long_short)
    entries = pd.Series(True, index=candles.index, dtype=bool)
    for item in spec.entry.all:
        if isinstance(item, AnyOf):
            any_signal = pd.Series(False, index=candles.index, dtype=bool)
            for condition in item.any:
                any_signal |= _condition_signal(condition, inputs)
            entries &= any_signal
        else:
            entries &= _condition_signal(item, inputs)
    return entries


@dataclass(frozen=True)
class SpecEntrySignals:
    """Raw entry signals of one symbol of a spec on its research candles in [start, end).

    data_ready marks the bars on which every data source the entry cannot do without
    (required_entry_data_sources) has data: a BTC bar at the same open_time, a funding
    settlement by the bar's close, an open-interest or long/short row published by the
    bar's close.
    Where it is False the entry cannot be true for lack of data, not for lack of a setup.
    """

    candles: pd.DataFrame
    raw_entry_signals: "pd.Series[bool]"
    data_ready: "pd.Series[bool]"


def required_entry_data_sources(spec: StrategySpec) -> frozenset[EntryDataSource]:
    """Data beyond the symbol's candles without which the entry is never true.

    A source is required when a condition of entry.all reads it, or when every
    alternative of an AnyOf does; an AnyOf with one alternative that does without it
    can still fire.
    """
    required: set[EntryDataSource] = set()
    for item in spec.entry.all:
        alternatives = item.any if isinstance(item, AnyOf) else [item]
        required |= set.intersection(
            *(_condition_data_sources(condition) for condition in alternatives)
        )
    return frozenset(required)


def spec_entry_signals(
    spec: StrategySpec,
    symbol: str,
    data_dir: Path,
    start: datetime | None,
    end: datetime | None,
) -> SpecEntrySignals:
    """Entry signals of one symbol of the spec on research data.

    With a start, the indicators still see required_history_bars of candles before
    it (fewer where the data begins later), so a window's first bars signal as they
    would in a run over the whole history; the returned candles and signals begin at
    start.
    """
    if symbol not in spec.symbols:
        raise ValueError(f"{symbol} is not among the symbols of strategy {spec.name!r}")
    warm_up_start = None if start is None else warm_up_start_for(spec, start)
    candles = load_research_candles(data_dir, symbol, spec.timeframe, warm_up_start, end)
    btc_candles: pd.DataFrame | None = None
    if uses_btc_data(spec):
        btc_candles = (
            candles
            if symbol == BTC_SYMBOL
            else load_research_candles(data_dir, BTC_SYMBOL, spec.timeframe, warm_up_start, end)
        )
    # The whole research funding history, not just [start, end): averages at the
    # window's first bars need earlier settlements, and later ones never count.
    funding = load_research_funding(data_dir, symbol) if uses_funding_data(spec) else None
    open_interest = (
        load_research_open_interest(data_dir, symbol) if uses_open_interest_data(spec) else None
    )
    long_short = load_research_long_short(data_dir, symbol) if uses_long_short_data(spec) else None
    signals = windowed_entry_signals(
        spec, candles, btc_candles, funding, open_interest, long_short, start
    )
    if signals.candles.empty:
        raise ResearchDataNotFoundError(
            f"no research candles for {symbol} {spec.timeframe} between {start} and {end}"
        )
    return signals


def warm_up_start_for(spec: StrategySpec, start: datetime) -> datetime:
    """Where the candles must begin for the spec's indicators to be exact from start on."""
    return start - required_history_bars(spec) * timedelta(
        milliseconds=timeframe_milliseconds(spec.timeframe)
    )


def windowed_entry_signals(
    spec: StrategySpec,
    candles: pd.DataFrame,
    btc_candles: pd.DataFrame | None,
    funding: pd.DataFrame | None,
    open_interest: pd.DataFrame | None,
    long_short: pd.DataFrame | None,
    start: datetime | None,
) -> SpecEntrySignals:
    """Signals computed over every bar given (warm-up included), then cut to the bars from start.

    The frames come from whichever data area the caller may read; the result is empty
    when no candle opens at or after start.
    """
    entries = entries_from_spec(spec, candles, btc_candles, funding, open_interest, long_short)
    data_ready = _data_ready(spec, candles, btc_candles, funding, open_interest, long_short)
    if start is not None:
        in_window = (candles["open_time"] >= milliseconds_from_datetime(start)).to_numpy()
        candles = candles[in_window].reset_index(drop=True)
        entries = entries[in_window].reset_index(drop=True)
        data_ready = data_ready[in_window].reset_index(drop=True)
    return SpecEntrySignals(candles=candles, raw_entry_signals=entries, data_ready=data_ready)


def _data_ready(
    spec: StrategySpec,
    candles: pd.DataFrame,
    btc_candles: pd.DataFrame | None,
    funding: pd.DataFrame | None,
    open_interest: pd.DataFrame | None,
    long_short: pd.DataFrame | None,
) -> "pd.Series[bool]":
    ready = np.ones(len(candles), dtype=bool)
    required = required_entry_data_sources(spec)
    if "btc_candles" in required and btc_candles is not None:
        ready &= candles["open_time"].isin(btc_candles["open_time"]).to_numpy(dtype=bool)
    if "funding" in required and funding is not None:
        ready &= settlements_settled_by_bar_close(candles, funding, spec.timeframe) > 0
    if "open_interest" in required and open_interest is not None:
        ready &= open_interest_rows_by_bar_close(candles, open_interest, spec.timeframe) > 0
    if "long_short" in required and long_short is not None:
        ready &= long_short_rows_by_bar_close(candles, long_short, spec.timeframe) > 0
    return pd.Series(ready, index=candles.index, dtype=bool)


def _condition_data_sources(condition: Condition) -> set[EntryDataSource]:
    if isinstance(condition, BTC_DATA_CONDITIONS):
        return {"btc_candles"}
    if isinstance(condition, FUNDING_DATA_CONDITIONS):
        return {"funding"}
    if isinstance(condition, OPEN_INTEREST_DATA_CONDITIONS):
        return {"open_interest"}
    if isinstance(condition, LONG_SHORT_DATA_CONDITIONS):
        return {"long_short"}
    return set()


@dataclass(frozen=True)
class _BlockInputs:
    timeframe: str
    candles: pd.DataFrame
    btc_candles: pd.DataFrame | None
    funding: pd.DataFrame | None
    open_interest: pd.DataFrame | None
    long_short: pd.DataFrame | None


def _condition_signal(condition: Condition, inputs: _BlockInputs) -> "pd.Series[bool]":
    candles = inputs.candles
    btc_candles = inputs.btc_candles
    match condition:
        case PriceChangeCondition():
            return price_change_signal(candles, condition)
        case MovingAverageCondition():
            return moving_average_signal(candles, condition)
        case RsiCondition():
            return rsi_signal(candles, condition)
        case VolumeRatioCondition():
            return volume_ratio_signal(candles, condition)
        case RollingExtremeCondition():
            return rolling_extreme_signal(candles, condition)
        case CandlePositionCondition():
            return candle_position_signal(candles, condition)
        case BtcRegimeCondition():
            if btc_candles is None:
                raise BtcCandlesRequiredError("btc_regime needs btc_candles")
            return btc_regime_signal(candles, btc_candles, condition)
        case RelativeChangeVsBtcCondition():
            if btc_candles is None:
                raise BtcCandlesRequiredError("relative_change_vs_btc needs btc_candles")
            return relative_change_vs_btc_signal(candles, btc_candles, condition)
        case AverageRangeFractionCondition():
            return average_range_fraction_signal(candles, condition)
        case HourOfDayCondition():
            return hour_of_day_signal(candles, condition)
        case DayOfWeekCondition():
            return day_of_week_signal(candles, condition)
        case RoundLevelDistanceCondition():
            return round_level_distance_signal(candles, condition)
        case FundingRateLevelCondition():
            if inputs.funding is None:
                raise FundingRequiredError("funding_rate_level needs funding")
            return funding_rate_level_signal(candles, inputs.funding, inputs.timeframe, condition)
        case FundingRateAverageCondition():
            if inputs.funding is None:
                raise FundingRequiredError("funding_rate_average needs funding")
            return funding_rate_average_signal(candles, inputs.funding, inputs.timeframe, condition)
        case OpenInterestChangeCondition():
            if inputs.open_interest is None:
                raise OpenInterestRequiredError("open_interest_change needs open interest")
            return open_interest_change_signal(
                candles, inputs.open_interest, inputs.timeframe, condition
            )
        case OpenInterestRatioCondition():
            if inputs.open_interest is None:
                raise OpenInterestRequiredError("open_interest_ratio needs open interest")
            return open_interest_ratio_signal(
                candles, inputs.open_interest, inputs.timeframe, condition
            )
        case TopTraderRatioLevelCondition():
            if inputs.long_short is None:
                raise LongShortRequiredError("top_trader_ratio_level needs long/short ratios")
            return top_trader_ratio_level_signal(
                candles, inputs.long_short, inputs.timeframe, condition
            )
        case TopTraderRatioChangeCondition():
            if inputs.long_short is None:
                raise LongShortRequiredError("top_trader_ratio_change needs long/short ratios")
            return top_trader_ratio_change_signal(
                candles, inputs.long_short, inputs.timeframe, condition
            )
        case ConsecutiveBarsCondition():
            return consecutive_bars_signal(candles, condition)
        case RangePositionCondition():
            return range_position_signal(candles, condition)
        case BarsSinceHighCondition():
            return bars_since_high_signal(candles, condition)
        case _:
            assert_never(condition)
