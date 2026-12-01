"""Aggregation of 1m candles into strategy timeframes.

Buckets align to UTC epoch boundaries (1h at :00, 4h at 00/04/08/12/16/20), so
hourly and 4-hourly buckets never cross a month boundary and monthly partitions
aggregate independently. Minutes with no trades are legitimately absent from
Binance data; a bucket is built from the minutes that exist.
"""

import pandas as pd

from engine.marketdata.storage import CANDLE_COLUMNS
from engine.marketdata.timeframes import timeframe_milliseconds


def aggregate_minute_candles(minute_candles: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    bucket_milliseconds = timeframe_milliseconds(timeframe)
    if minute_candles.empty:
        return minute_candles[CANDLE_COLUMNS].copy()
    if not minute_candles["open_time"].is_monotonic_increasing:
        raise ValueError("minute candles must be sorted by open_time")

    bucket_open_time = (minute_candles["open_time"] // bucket_milliseconds) * bucket_milliseconds
    grouped = minute_candles.groupby(bucket_open_time)
    aggregated = pd.DataFrame(
        {
            "open": grouped["open"].first(),
            "high": grouped["high"].max(),
            "low": grouped["low"].min(),
            "close": grouped["close"].last(),
            "volume": grouped["volume"].sum(),
        }
    )
    aggregated.index.name = "open_time"
    return aggregated.reset_index()[CANDLE_COLUMNS]
