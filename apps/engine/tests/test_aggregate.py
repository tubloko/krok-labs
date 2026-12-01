import pandas as pd

from engine.marketdata.aggregate import aggregate_minute_candles
from engine.marketdata.storage import CANDLE_COLUMNS

MIDNIGHT = 1_704_067_200_000  # 2024-01-01 00:00 UTC
MINUTE = 60_000
HOUR = 60 * MINUTE


def candles(rows: list[tuple[int, float, float, float, float, float]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=CANDLE_COLUMNS)
    return frame.astype({"open_time": "int64"} | dict.fromkeys(CANDLE_COLUMNS[1:], "float64"))


# Minutes 02..58 of the first hour and all of hour 02 are absent, as Binance
# omits minutes without trades.
MINUTE_CANDLES = candles(
    [
        (MIDNIGHT + 0 * MINUTE, 10, 12, 9, 11, 1),
        (MIDNIGHT + 1 * MINUTE, 11, 15, 10, 14, 2),
        (MIDNIGHT + 59 * MINUTE, 14, 14, 8, 9, 3),
        (MIDNIGHT + 60 * MINUTE, 9, 10, 9, 10, 4),
        (MIDNIGHT + 239 * MINUTE, 10, 11, 7, 8, 5),
        (MIDNIGHT + 240 * MINUTE, 8, 9, 6, 7, 6),
    ]
)


def test_hourly_buckets_take_first_open_last_close_extremes_and_volume_sum() -> None:
    expected = candles(
        [
            (MIDNIGHT, 10, 15, 8, 9, 6),
            (MIDNIGHT + 1 * HOUR, 9, 10, 9, 10, 4),
            (MIDNIGHT + 3 * HOUR, 10, 11, 7, 8, 5),
            (MIDNIGHT + 4 * HOUR, 8, 9, 6, 7, 6),
        ]
    )

    pd.testing.assert_frame_equal(aggregate_minute_candles(MINUTE_CANDLES, "1h"), expected)


def test_minute_0359_closes_the_midnight_4h_bucket_and_0400_opens_the_next() -> None:
    expected = candles(
        [
            (MIDNIGHT, 10, 15, 7, 8, 15),
            (MIDNIGHT + 4 * HOUR, 8, 9, 6, 7, 6),
        ]
    )

    pd.testing.assert_frame_equal(aggregate_minute_candles(MINUTE_CANDLES, "4h"), expected)


def test_empty_input_gives_empty_frame_with_candle_columns() -> None:
    aggregated = aggregate_minute_candles(MINUTE_CANDLES.iloc[0:0], "1h")

    assert aggregated.empty
    assert list(aggregated.columns) == CANDLE_COLUMNS
