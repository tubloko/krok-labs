import io
import zipfile

import pandas as pd
import pytest

from engine.marketdata.klines import (
    normalize_epoch_to_milliseconds,
    parse_rest_klines,
    parse_vision_zip,
)

JANUARY_FIRST_2024_MILLISECONDS = 1_704_067_200_000
MINUTE = 60_000


def kline_row(open_time: int, close: float) -> list[object]:
    return [
        open_time,
        close,
        close + 1,
        close - 1,
        close,
        10.0,
        open_time + MINUTE - 1,
        0,
        0,
        0,
        0,
        0,
    ]


def zip_with_csv(csv_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-1m-2024-01.csv", csv_text)
    return buffer.getvalue()


def csv_line(row: list[object]) -> str:
    return ",".join(str(value) for value in row)


def test_microsecond_open_times_are_converted_and_millisecond_ones_kept() -> None:
    open_times = pd.Series(
        [JANUARY_FIRST_2024_MILLISECONDS, (JANUARY_FIRST_2024_MILLISECONDS + MINUTE) * 1000]
    )

    normalized = normalize_epoch_to_milliseconds(open_times)

    assert normalized.tolist() == [
        JANUARY_FIRST_2024_MILLISECONDS,
        JANUARY_FIRST_2024_MILLISECONDS + MINUTE,
    ]


@pytest.mark.parametrize("with_header", [True, False])
def test_vision_zip_parses_with_and_without_header(with_header: bool) -> None:
    rows = [
        kline_row(JANUARY_FIRST_2024_MILLISECONDS, 100.0),
        kline_row(JANUARY_FIRST_2024_MILLISECONDS + MINUTE, 101.0),
    ]
    header = "open_time,open,high,low,close,volume,close_time,quote_volume,count,"
    header += "taker_buy_volume,taker_buy_quote_volume,ignore"
    lines = ([header] if with_header else []) + [csv_line(row) for row in rows]

    candles = parse_vision_zip(zip_with_csv("\n".join(lines) + "\n"))

    assert candles["open_time"].tolist() == [
        JANUARY_FIRST_2024_MILLISECONDS,
        JANUARY_FIRST_2024_MILLISECONDS + MINUTE,
    ]
    assert candles["close"].tolist() == [100.0, 101.0]


def test_duplicate_open_time_keeps_the_row_that_came_last_in_input() -> None:
    # Large enough that an unstable sort would reorder equal open_times.
    minute_count = 200
    open_times = [JANUARY_FIRST_2024_MILLISECONDS + i * MINUTE for i in range(minute_count)]
    stale_rows = [kline_row(open_time, 1.0) for open_time in reversed(open_times)]
    fresh_rows = [kline_row(open_time, 2.0) for open_time in open_times]

    candles = parse_rest_klines(stale_rows + fresh_rows)

    assert candles["open_time"].tolist() == open_times
    assert candles["close"].tolist() == [2.0] * minute_count


def test_shifted_grid_open_times_are_floored_onto_the_minute_grid() -> None:
    # Binance restarted its 1m grid at sub-minute offsets after 2017-2018 outages;
    # such candles are floored, and a collision with an aligned candle keeps the
    # row that came last in the input.
    shifted_only = kline_row(JANUARY_FIRST_2024_MILLISECONDS + MINUTE + 20_799, 100.0)
    colliding_aligned = kline_row(JANUARY_FIRST_2024_MILLISECONDS, 101.0)
    colliding_shifted = kline_row(JANUARY_FIRST_2024_MILLISECONDS + 20_799, 102.0)

    candles = parse_rest_klines([colliding_aligned, colliding_shifted, shifted_only])

    assert candles["open_time"].tolist() == [
        JANUARY_FIRST_2024_MILLISECONDS,
        JANUARY_FIRST_2024_MILLISECONDS + MINUTE,
    ]
    assert candles["close"].tolist() == [102.0, 100.0]
