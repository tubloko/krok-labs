"""Parsing and normalization of raw Binance klines into candle frames."""

import io
import zipfile

import pandas as pd

from engine.marketdata.storage import CANDLE_COLUMNS
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE

RAW_KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "trade_count",
    "taker_buy_base_volume",
    "taker_buy_quote_volume",
    "unused",
]

# Binance Vision files switched open_time from milliseconds to microseconds in 2025.
# Millisecond timestamps are ~1.7e12, microsecond ones ~1.7e15.
MICROSECOND_THRESHOLD = 100_000_000_000_000


def normalize_epoch_to_milliseconds(epoch_time: "pd.Series[int]") -> "pd.Series[int]":
    microsecond_rows = epoch_time >= MICROSECOND_THRESHOLD
    normalized = epoch_time.copy()
    normalized[microsecond_rows] = epoch_time[microsecond_rows] // 1000
    return normalized


def finalize_candles(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize, validate and canonically order a raw candle frame."""
    candles = frame[CANDLE_COLUMNS].copy()
    candles["open_time"] = normalize_epoch_to_milliseconds(candles["open_time"].astype("int64"))
    for price_column in ("open", "high", "low", "close", "volume"):
        candles[price_column] = candles[price_column].astype("float64")

    # After outages in 2017-2018 Binance restarted the 1m grid at sub-minute
    # offsets (e.g. BTCUSDT 2017-12-04 06:00:20.799) for weeks at a time.
    # Those are still one-minute candles, so they are floored onto the minute
    # grid; collisions where the shifted and aligned grids meet are resolved by
    # the keep-last deduplication below.
    candles["open_time"] -= candles["open_time"] % MILLISECONDS_PER_MINUTE

    # A stable sort is what makes keep="last" mean "the row that came last in the input".
    candles = candles.sort_values("open_time", kind="stable").drop_duplicates(
        "open_time", keep="last"
    )
    return candles.reset_index(drop=True)


def parse_rest_klines(rows: list[list[object]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=RAW_KLINE_COLUMNS)
    return finalize_candles(frame)


def parse_vision_zip(zip_bytes: bytes) -> pd.DataFrame:
    """Parse a data.binance.vision monthly klines archive (one CSV inside).

    Some archives carry a header row and some do not; detect by the first cell.
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        csv_name = archive.namelist()[0]
        raw_bytes = archive.read(csv_name)
    first_line = raw_bytes.split(b"\n", 1)[0]
    has_header = first_line.startswith(b"open_time")
    frame = pd.read_csv(
        io.BytesIO(raw_bytes),
        header=0 if has_header else None,
        names=RAW_KLINE_COLUMNS,
    )
    return finalize_candles(frame)
