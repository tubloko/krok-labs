"""Block implementations: one pure function per spec block, returning a boolean signal.

These functions are the single implementation shared by the backtest
interpreter and the live scanner, so their conventions are a contract:

- A signal on bar t uses data up to and including bar t's close, never later
  rows. Rolling windows end at the current bar (inclusive).
- Bars without enough history for the indicator (warm-up) are False, never NaN.
- Windows and lookbacks count rows, so across a data gap they span more
  wall-clock time.
- Operators "<=" and ">=" are inclusive; relations "above"/"below" are strict.
- Calendar blocks read the bar's open_time (epoch ms) in UTC only.
- Funding blocks read the evaluated symbol's funding settlements (funding_time
  epoch ms, funding_rate) and see a settlement from the bar whose close
  (open_time + timeframe) is at or after the settlement's minute.
- Open-interest blocks read the evaluated symbol's 5-minute open-interest rows
  (open_interest_time epoch ms, sum_open_interest) and give each bar the last row
  published at or before its close (open_interest_time + the publication delay),
  exactly: one millisecond later belongs to the next bar.
- Long/short blocks read the evaluated symbol's 5-minute long/short rows
  (long_short_time epoch ms, top_trader_position_ratio), aligned exactly like
  open interest.
"""

import math
from typing import Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from engine.marketdata.metrics_archive import METRICS_PUBLICATION_DELAY_MILLISECONDS
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE, timeframe_milliseconds
from engine.strategyspec.spec import (
    AverageRangeFractionCondition,
    BarsSinceHighCondition,
    BtcRegimeCondition,
    CandlePositionCondition,
    ComparisonOperator,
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
    TopTraderRatioChangeCondition,
    TopTraderRatioLevelCondition,
    VolumeRatioCondition,
)

MILLISECONDS_PER_HOUR: Final = 3_600_000
MILLISECONDS_PER_DAY: Final = 86_400_000
# 1970-01-01, epoch day 0, was a Thursday: weekday 3 with Monday = 0.
EPOCH_DAY_WEEKDAY: Final = 3


def price_change_signal(
    candles: pd.DataFrame, condition: PriceChangeCondition
) -> "pd.Series[bool]":
    close = candles["close"]
    change = close / close.shift(condition.lookback_candles) - 1
    return _compare(change, condition.operator, condition.threshold_fraction)


def moving_average_signal(
    candles: pd.DataFrame, condition: MovingAverageCondition
) -> "pd.Series[bool]":
    close = candles["close"]
    average = close.rolling(condition.window_candles).mean()
    signal = close > average if condition.relation == "close_above" else close < average
    return _false_where_undefined(signal, average)


def rsi_signal(candles: pd.DataFrame, condition: RsiCondition) -> "pd.Series[bool]":
    rsi = pd.Series(wilder_rsi(candles["close"].to_numpy(np.float64), condition.period))
    rsi.index = candles.index
    return _compare(rsi, condition.operator, condition.threshold)


def wilder_rsi(close: npt.NDArray[np.float64], period: int) -> npt.NDArray[np.float64]:
    """Wilder's RSI; NaN for the first `period` bars.

    With change[t] = close[t] - close[t-1], gain = max(change, 0) and
    loss = max(-change, 0):

    - average_gain[period] = mean(gain[1..period]), likewise for loss
      (the simple average of the first `period` changes);
    - average_gain[t] = (average_gain[t-1] * (period - 1) + gain[t]) / period
      for t > period (exponential smoothing with alpha = 1/period);
    - rsi[t] = 100 - 100 / (1 + average_gain[t] / average_loss[t]),
      100 when average_loss is 0, and 50 when both averages are 0 (flat prices).

    The live scanner must reproduce exactly this, including the seed: Wilder's
    smoothing never forgets its starting point completely, so a scanner seeding
    from a different first bar would drift from the backtest.
    """
    rsi = np.full(len(close), np.nan)
    if len(close) <= period:
        return rsi
    change = np.diff(close)
    gain = np.maximum(change, 0.0)
    loss = np.maximum(-change, 0.0)
    average_gain = float(gain[:period].mean())
    average_loss = float(loss[:period].mean())
    rsi[period] = _rsi_from_averages(average_gain, average_loss)
    for bar in range(period + 1, len(close)):
        average_gain = (average_gain * (period - 1) + gain[bar - 1]) / period
        average_loss = (average_loss * (period - 1) + loss[bar - 1]) / period
        rsi[bar] = _rsi_from_averages(average_gain, average_loss)
    return rsi


def volume_ratio_signal(
    candles: pd.DataFrame, condition: VolumeRatioCondition
) -> "pd.Series[bool]":
    volume = candles["volume"]
    average_volume = volume.rolling(condition.window_candles).mean()
    # A window of zero volume has no meaningful ratio (0/0); NaN makes it False.
    ratio = volume / average_volume.where(average_volume > 0)
    return _compare(ratio, condition.operator, condition.threshold_ratio)


def rolling_extreme_signal(
    candles: pd.DataFrame, condition: RollingExtremeCondition
) -> "pd.Series[bool]":
    """Distance of close from the window's highest high or lowest low.

    The extreme uses bar highs/lows (not closes), over the window ending at the
    current bar, so the distance is never negative.
    """
    close = candles["close"]
    if condition.kind == "high":
        extreme = candles["high"].rolling(condition.window_candles).max()
        distance = (extreme - close) / extreme
    else:
        extreme = candles["low"].rolling(condition.window_candles).min()
        distance = (close - extreme) / extreme
    return _compare(distance, condition.operator, condition.distance_fraction)


def candle_position_signal(
    candles: pd.DataFrame, condition: CandlePositionCondition
) -> "pd.Series[bool]":
    bar_range = candles["high"] - candles["low"]
    position = ((candles["close"] - candles["low"]) / bar_range.where(bar_range > 0)).fillna(0.5)
    return _compare(position, condition.operator, condition.threshold_fraction)


def btc_regime_signal(
    candles: pd.DataFrame, btc_candles: pd.DataFrame, condition: BtcRegimeCondition
) -> "pd.Series[bool]":
    """BTC close versus its SMA, computed on BTC's own rows, then matched by open_time.

    The average runs over BTC's own history, so gaps in the strategy symbol's
    data do not distort it. Strategy bars with no BTC bar at the same open_time,
    or whose BTC bar is still in warm-up, are False.
    """
    btc_close = btc_candles["close"]
    average = btc_close.rolling(condition.window_candles).mean()
    regime = btc_close > average if condition.relation == "above" else btc_close < average
    regime_by_open_time = pd.Series(
        _false_where_undefined(regime, average).to_numpy(dtype=bool),
        index=btc_candles["open_time"].to_numpy(),
    )
    aligned = regime_by_open_time.reindex(candles["open_time"].to_numpy(), fill_value=False)
    return pd.Series(aligned.to_numpy(dtype=bool), index=candles.index, dtype=bool)


def relative_change_vs_btc_signal(
    candles: pd.DataFrame, btc_candles: pd.DataFrame, condition: RelativeChangeVsBtcCondition
) -> "pd.Series[bool]":
    """(close[t] / close[t-N] - 1) - (btc_close[t] / btc_close[t-N] - 1), N = lookback_candles.

    Like btc_regime, BTC's change is computed on BTC's own rows and then matched
    to the strategy bars by open_time; bars with no BTC bar at the same
    open_time, or in either series' warm-up, are False. On BTCUSDT itself the
    value is identically 0, so there the block only discriminates against a
    non-zero threshold (">= 0" and "<= 0" are simply True after warm-up).
    """
    lookback = condition.lookback_candles
    close = candles["close"]
    change = close / close.shift(lookback) - 1
    btc_close = btc_candles["close"]
    btc_change_by_open_time = pd.Series(
        (btc_close / btc_close.shift(lookback) - 1).to_numpy(np.float64),
        index=btc_candles["open_time"].to_numpy(),
    )
    aligned_btc_change = btc_change_by_open_time.reindex(candles["open_time"].to_numpy())
    relative_change = change - pd.Series(aligned_btc_change.to_numpy(), index=candles.index)
    return _compare(relative_change, condition.operator, condition.threshold_fraction)


def average_range_fraction_signal(
    candles: pd.DataFrame, condition: AverageRangeFractionCondition
) -> "pd.Series[bool]":
    """mean(true_range[t-W+1..t]) / close[t], W = window_candles.

    true_range[i] = max(high[i], close[i-1]) - min(low[i], close[i-1]), so a gap
    from the previous close counts as range. The first bar of the frame has no
    previous close and therefore no true range, which makes the first W rows
    warm-up (False): a value needs W + 1 bars. The mean is deliberately simple,
    not Wilder's smoothing: a finite window has no seed to drift from, so the
    live scanner reproduces it exactly and tests can compute it by hand.
    """
    previous_close = candles["close"].shift(1)
    true_high = pd.concat([candles["high"], previous_close], axis=1).max(axis=1, skipna=False)
    true_low = pd.concat([candles["low"], previous_close], axis=1).min(axis=1, skipna=False)
    true_range = true_high - true_low
    average_range = true_range.rolling(condition.window_candles).mean()
    return _compare(
        average_range / candles["close"], condition.operator, condition.threshold_fraction
    )


def hour_of_day_signal(candles: pd.DataFrame, condition: HourOfDayCondition) -> "pd.Series[bool]":
    """UTC hour h = (open_time // 3_600_000) % 24 in a half-open window, no warm-up.

    start_hour < end_hour: start_hour <= h < end_hour. start_hour > end_hour wraps
    across midnight: h >= start_hour or h < end_hour. The hour is the bar's open
    hour, so on 4h bars a window only matches bars that open inside it.
    """
    hour = (candles["open_time"] // MILLISECONDS_PER_HOUR) % 24
    if condition.start_hour < condition.end_hour:
        signal = (hour >= condition.start_hour) & (hour < condition.end_hour)
    else:
        signal = (hour >= condition.start_hour) | (hour < condition.end_hour)
    return signal.astype(bool)


def day_of_week_signal(candles: pd.DataFrame, condition: DayOfWeekCondition) -> "pd.Series[bool]":
    """UTC weekday (open_time // 86_400_000 + 3) % 7, Monday = 0, in condition.days; no warm-up."""
    weekday = (candles["open_time"] // MILLISECONDS_PER_DAY + EPOCH_DAY_WEEKDAY) % 7
    return weekday.isin(condition.days).astype(bool)


def round_level_distance(close: "pd.Series[float]") -> "pd.Series[float]":
    """|close - nearest round level| / close; NaN where close is not positive.

    The step definition is the contract, and the live scanner reproduces it only
    by sharing this function: round levels are the multiples of
    step = 10 ** (floor(log10(close)) - 1), one tenth of the close's decade
    (close 76,432 -> step 1,000 -> nearest level 76,000; close 0.1234 -> step
    0.01 -> nearest level 0.12). Since close is in [10 * step, 100 * step), the
    distance never exceeds 0.5 * step / (10 * step) = 0.05. Plain float log10,
    so a close within float noise of a power of ten may land in either decade;
    both put a round level at the power itself.
    """
    values = close.to_numpy(np.float64)
    positive = values > 0
    safe_values = np.where(positive, values, 1.0)
    exponent = np.floor(np.log10(safe_values)) - 1
    # Dividing or multiplying by an exact power of ten keeps prices on a level exact.
    scaled = np.where(
        exponent >= 0,
        safe_values / np.power(10.0, np.maximum(exponent, 0)),
        safe_values * np.power(10.0, np.maximum(-exponent, 0)),
    )
    distance = np.abs(scaled - np.rint(scaled)) / scaled
    return pd.Series(np.where(positive, distance, np.nan), index=close.index)


def round_level_distance_signal(
    candles: pd.DataFrame, condition: RoundLevelDistanceCondition
) -> "pd.Series[bool]":
    return _compare(
        round_level_distance(candles["close"]), condition.operator, condition.threshold_fraction
    )


def funding_rate_level_signal(
    candles: pd.DataFrame,
    funding: pd.DataFrame,
    timeframe: str,
    condition: FundingRateLevelCondition,
) -> "pd.Series[bool]":
    """The latest settled funding rate as of each bar's close; False before the first one."""
    settled_counts = settlements_settled_by_bar_close(candles, funding, timeframe)
    rates = funding["funding_rate"].to_numpy(np.float64)
    level = np.full(len(candles), np.nan)
    has_settlement = settled_counts > 0
    level[has_settlement] = rates[settled_counts[has_settlement] - 1]
    return _compare(
        pd.Series(level, index=candles.index), condition.operator, condition.threshold_fraction
    )


def funding_rate_average_signal(
    candles: pd.DataFrame,
    funding: pd.DataFrame,
    timeframe: str,
    condition: FundingRateAverageCondition,
) -> "pd.Series[bool]":
    """Mean of the last N = settlement_count settled rates as of each bar's close.

    Each mean is an exact sum (math.fsum) of its own N rates, so it does not depend
    on how much earlier history the frame holds: the live scanner, which fetches
    only the newest settlements, gets bit-identical values. A rolling or cumulative
    sum would carry rounding from rows outside the window, and funding rates sit on
    round thresholds (0.0001 is the common base rate) often enough to flip on it.
    Fewer than N settlements by the bar's close is False.
    """
    count = condition.settlement_count
    settled_counts = settlements_settled_by_bar_close(candles, funding, timeframe)
    rates = funding["funding_rate"].to_numpy(np.float64)
    window_means = {
        settled: math.fsum(rates[settled - count : settled]) / count
        for settled in np.unique(settled_counts[settled_counts >= count]).tolist()
    }
    average = np.array(
        [window_means.get(settled, np.nan) for settled in settled_counts.tolist()],
        dtype=np.float64,
    )
    return _compare(
        pd.Series(average, index=candles.index), condition.operator, condition.threshold_fraction
    )


def settlements_settled_by_bar_close(
    candles: pd.DataFrame, funding: pd.DataFrame, timeframe: str
) -> npt.NDArray[np.int64]:
    """How many funding rows have settled by each bar's close.

    A settlement counts once its minute is at or before the close: Binance stamps
    settlements a few milliseconds past the boundary (08:00:00.005), and that rate
    is published by the time the bar closing at 08:00 is evaluated (the scanner
    runs a minute later), so 08:00:00.005 belongs to the 04:00-08:00 bar on 4h,
    the 07:00-08:00 bar on 1h. Settlements later than the close never count.
    """
    funding_time = funding["funding_time"].to_numpy(np.int64)
    if funding_time.size > 1 and not bool(np.all(np.diff(funding_time) > 0)):
        raise ValueError("funding_time must be strictly increasing")
    settlement_minute = funding_time - funding_time % MILLISECONDS_PER_MINUTE
    bar_close = candles["open_time"].to_numpy(np.int64) + timeframe_milliseconds(timeframe)
    counts: npt.NDArray[np.int64] = np.searchsorted(
        settlement_minute, bar_close, side="right"
    ).astype(np.int64)
    return counts


def open_interest_change_signal(
    candles: pd.DataFrame,
    open_interest: pd.DataFrame,
    timeframe: str,
    condition: OpenInterestChangeCondition,
) -> "pd.Series[bool]":
    """oi[t] / oi[t - N] - 1, N = lookback_candles, on the per-bar aligned open interest.

    N counts candle rows, like price_change. False where either value is missing
    (before the first row) or the older one is not positive.
    """
    aligned = open_interest_at_bar_close(candles, open_interest, timeframe)
    previous = aligned.shift(condition.lookback_candles)
    change = aligned / previous.where(previous > 0) - 1
    return _compare(change, condition.operator, condition.threshold_fraction)


def open_interest_ratio_signal(
    candles: pd.DataFrame,
    open_interest: pd.DataFrame,
    timeframe: str,
    condition: OpenInterestRatioCondition,
) -> "pd.Series[bool]":
    """oi[t] / mean(oi[t-W+1..t]), W = window_candles, on the per-bar aligned open interest.

    Each mean is computed from its own W values only (a sliding window, not a running
    sum), so the live scanner's short frame gives bit-identical values. A window with a
    bar before the first row is False.
    """
    window = condition.window_candles
    aligned = open_interest_at_bar_close(candles, open_interest, timeframe)
    values = aligned.to_numpy(np.float64)
    average = np.full(len(values), np.nan)
    if len(values) >= window:
        average[window - 1 :] = np.lib.stride_tricks.sliding_window_view(values, window).mean(
            axis=1
        )
    average_series = pd.Series(average, index=candles.index)
    ratio = aligned / average_series.where(average_series > 0)
    return _compare(ratio, condition.operator, condition.threshold_ratio)


def open_interest_at_bar_close(
    candles: pd.DataFrame, open_interest: pd.DataFrame, timeframe: str
) -> "pd.Series[float]":
    """sum_open_interest of the last row published by each bar's close; NaN before the first."""
    return _metrics_value_at_bar_close(
        candles, open_interest, "open_interest_time", "sum_open_interest", timeframe
    )


def open_interest_rows_by_bar_close(
    candles: pd.DataFrame, open_interest: pd.DataFrame, timeframe: str
) -> npt.NDArray[np.int64]:
    """How many open-interest rows are published at or before each bar's close."""
    return metrics_rows_by_bar_close(candles, open_interest, "open_interest_time", timeframe)


def top_trader_ratio_level_signal(
    candles: pd.DataFrame,
    long_short: pd.DataFrame,
    timeframe: str,
    condition: TopTraderRatioLevelCondition,
) -> "pd.Series[bool]":
    """The aligned top-trader position ratio against threshold_ratio; False before the first."""
    return _compare(
        top_trader_ratio_at_bar_close(candles, long_short, timeframe),
        condition.operator,
        condition.threshold_ratio,
    )


def top_trader_ratio_change_signal(
    candles: pd.DataFrame,
    long_short: pd.DataFrame,
    timeframe: str,
    condition: TopTraderRatioChangeCondition,
) -> "pd.Series[bool]":
    """ratio[t] / ratio[t - N] - 1, N = lookback_candles, on the aligned top-trader ratio.

    N counts candle rows, like price_change. False where either value is missing
    (before the first row) or the older one is not positive.
    """
    aligned = top_trader_ratio_at_bar_close(candles, long_short, timeframe)
    previous = aligned.shift(condition.lookback_candles)
    change = aligned / previous.where(previous > 0) - 1
    return _compare(change, condition.operator, condition.threshold_fraction)


def top_trader_ratio_at_bar_close(
    candles: pd.DataFrame, long_short: pd.DataFrame, timeframe: str
) -> "pd.Series[float]":
    """top_trader_position_ratio of the last row published by each bar's close; NaN before."""
    return _metrics_value_at_bar_close(
        candles, long_short, "long_short_time", "top_trader_position_ratio", timeframe
    )


def long_short_rows_by_bar_close(
    candles: pd.DataFrame, long_short: pd.DataFrame, timeframe: str
) -> npt.NDArray[np.int64]:
    """How many long/short rows are published at or before each bar's close."""
    return metrics_rows_by_bar_close(candles, long_short, "long_short_time", timeframe)


def metrics_rows_by_bar_close(
    candles: pd.DataFrame, rows: pd.DataFrame, time_column: str, timeframe: str
) -> npt.NDArray[np.int64]:
    """How many 5-minute metrics rows (open interest, long/short) are published by each close.

    A row stamped T (the exchange's observation time) is published at
    T + METRICS_PUBLICATION_DELAY_MILLISECONDS; on 4h the bar closing at 08:00 sees the
    row stamped 07:55, the one the scanner can fetch at 08:01, and not the 08:00 row the
    exchange publishes around 08:02. Unlike funding settlements nothing is
    minute-floored: rows sit exactly on the 5-minute grid, so a row published after the
    close, by however little, belongs to a later bar.
    """
    times = rows[time_column].to_numpy(np.int64)
    if times.size > 1 and not bool(np.all(np.diff(times) > 0)):
        raise ValueError(f"{time_column} must be strictly increasing")
    published = times + METRICS_PUBLICATION_DELAY_MILLISECONDS
    bar_close = candles["open_time"].to_numpy(np.int64) + timeframe_milliseconds(timeframe)
    counts: npt.NDArray[np.int64] = np.searchsorted(published, bar_close, side="right").astype(
        np.int64
    )
    return counts


def _metrics_value_at_bar_close(
    candles: pd.DataFrame,
    rows: pd.DataFrame,
    time_column: str,
    value_column: str,
    timeframe: str,
) -> "pd.Series[float]":
    counts = metrics_rows_by_bar_close(candles, rows, time_column, timeframe)
    values = rows[value_column].to_numpy(np.float64)
    aligned = np.full(len(candles), np.nan)
    has_row = counts > 0
    aligned[has_row] = values[counts[has_row] - 1]
    return pd.Series(aligned, index=candles.index)


def bar_direction_streak(candles: pd.DataFrame) -> "pd.Series[int]":
    """Length of the run of same-direction bars ending at each bar, inclusive.

    Up is close > open, down is close < open. A doji (close == open) has no
    direction: its streak is 0 and the next directional bar starts again at 1.
    The first bar of the frame starts a streak of 1, so there is no warm-up; a
    run that began before the frame is undercounted, which cannot change a
    signal once the frame holds minimum_count bars.
    """
    direction = _bar_direction(candles)
    run_id = (direction != direction.shift()).cumsum()
    streak = direction.groupby(run_id).cumcount() + 1
    return streak.where(direction != 0, 0).astype(np.int64)


def consecutive_bars_signal(
    candles: pd.DataFrame, condition: ConsecutiveBarsCondition
) -> "pd.Series[bool]":
    wanted_direction = 1 if condition.direction == "up" else -1
    signal = (_bar_direction(candles) == wanted_direction) & (
        bar_direction_streak(candles) >= condition.minimum_count
    )
    return signal.astype(bool)


def _bar_direction(candles: pd.DataFrame) -> "pd.Series[float]":
    """1 for close > open, -1 for close < open, 0 for a doji."""
    body = (candles["close"] - candles["open"]).to_numpy(np.float64)
    return pd.Series(np.sign(body), index=candles.index)


def range_position_signal(
    candles: pd.DataFrame, condition: RangePositionCondition
) -> "pd.Series[bool]":
    """(close - lowest_low) / (highest_high - lowest_low) over the window ending at the bar.

    The extremes are bar highs/lows, so the value lies in [0, 1]: 0 on the
    window's low, 1 on its high. A flat window (highest == lowest) is 0.5, the
    same convention as candle_position. Unlike rolling_extreme, which gives the
    distance to one extreme as a fraction of it, this is the normalized location
    between both.
    """
    highest = candles["high"].rolling(condition.window_candles).max()
    lowest = candles["low"].rolling(condition.window_candles).min()
    band = highest - lowest
    position = ((candles["close"] - lowest) / band.where(band > 0)).where(
        band.isna() | (band > 0), 0.5
    )
    return _compare(position, condition.operator, condition.threshold_fraction)


def bars_since_high(high: "pd.Series[float]", window_candles: int) -> "pd.Series[float]":
    """Bars since the highest high of the window ending at each bar; NaN during warm-up.

    0 when the current bar holds the high. Ties go to the most recent bar holding
    the maximum, so the high's age resets on a retouch: an equal high later in
    the window counts as a fresh high.
    """
    values = high.to_numpy(np.float64)
    age = np.full(len(values), np.nan)
    if len(values) >= window_candles:
        windows = np.lib.stride_tricks.sliding_window_view(values, window_candles)
        # argmax returns the first maximum, so on the reversed window it is the most recent one.
        newest_first_argmax = np.argmax(windows[:, ::-1], axis=1).astype(np.float64)
        complete = ~np.isnan(windows).any(axis=1)
        age[window_candles - 1 :] = np.where(complete, newest_first_argmax, np.nan)
    return pd.Series(age, index=high.index)


def bars_since_high_signal(
    candles: pd.DataFrame, condition: BarsSinceHighCondition
) -> "pd.Series[bool]":
    age = bars_since_high(candles["high"], condition.window_candles)
    return _compare(age, condition.operator, condition.threshold_bars)


def _compare(
    values: "pd.Series[float]", operator: ComparisonOperator, threshold: float
) -> "pd.Series[bool]":
    signal = values <= threshold if operator == "<=" else values >= threshold
    return _false_where_undefined(signal, values)


def _false_where_undefined(
    signal: "pd.Series[bool]", indicator: "pd.Series[float]"
) -> "pd.Series[bool]":
    return (signal & indicator.notna()).astype(bool)


def _rsi_from_averages(average_gain: float, average_loss: float) -> float:
    if average_loss == 0:
        return 50.0 if average_gain == 0 else 100.0
    return 100.0 - 100.0 / (1.0 + average_gain / average_loss)
