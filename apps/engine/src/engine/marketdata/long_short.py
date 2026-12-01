"""Long/short ratios of the USDT-M perpetuals named like the spot universe.

Where open interest says how much leverage is open, these say which way it leans,
on the same 5-minute grid:

- top_trader_position_ratio: long over short position size of the exchange's top
  traders (the accounts with the largest margin balances); 2.0 means they hold twice
  as much long as short. Archive column sum_toptrader_long_short_ratio, the REST
  endpoint topLongShortPositionRatio.
- account_ratio: accounts net long over accounts net short, all accounts
  (count_long_short_ratio, REST globalLongShortAccountRatio).
- taker_volume_ratio: taker buy volume over taker sell volume in the 5 minutes
  (sum_taker_long_short_vol_ratio, REST takerlongshortRatio).

Source, time convention and publication delay are open interest's
(engine.marketdata.metrics_archive): the same daily archive, fetched once for both
stores by engine.marketdata.metrics_update. Storage mirrors open interest: one parquet
per symbol per area, <data_dir>/long_short and <data_dir>/final-test/long_short.

A row is kept when it has a top-trader position ratio, the value the blocks read; the
other two columns may be NaN in it (the scanner's REST frame carries only the first).
"""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
import numpy as np
import pandas as pd

from engine.marketdata.binance import fetch_top_trader_position_ratio_history
from engine.marketdata.metrics_archive import (
    REST_TIME_COLUMN,
    MetricsCoverage,
    day_start_milliseconds,
    grid_coverage,
    replace_parquet,
)
from engine.utc import milliseconds_from_datetime

LONG_SHORT_COLUMNS: Final = [
    "long_short_time",
    "top_trader_position_ratio",
    "account_ratio",
    "taker_volume_ratio",
]
LONG_SHORT_RATIO_COLUMNS: Final = LONG_SHORT_COLUMNS[1:]
LONG_SHORT_RESEARCH_AREA: Final = "long_short"
LONG_SHORT_FINAL_TEST_AREA: Final = "final-test/long_short"
# market_data_status rows for the long/short ratios use this in place of a candle timeframe.
LONG_SHORT_STATUS_TIMEFRAME: Final = "long_short"

# Archive column of each stored ratio.
ARCHIVE_RATIO_COLUMNS: Final = {
    "top_trader_position_ratio": "sum_toptrader_long_short_ratio",
    "account_ratio": "count_long_short_ratio",
    "taker_volume_ratio": "sum_taker_long_short_vol_ratio",
}

# The live scanner's window: the widest long/short block (120 bars of 4h, 20 days) plus
# margin, inside the REST endpoint's ~30-day retention.
RECENT_LONG_SHORT_DAYS: Final = 25


def finalize_long_short(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize and canonically order a raw frame; rows without a top-trader ratio are dropped.

    A dropped row is a hole in the grid like a missing one, and coverage records it.
    """
    long_short = frame[LONG_SHORT_COLUMNS].copy()
    long_short["long_short_time"] = long_short["long_short_time"].astype("int64")
    for ratio_column in LONG_SHORT_RATIO_COLUMNS:
        # The live REST endpoints serve 4 decimals while the archive carries 6-8; the
        # backtest must not see a sharper value than the scanner can fetch (the same
        # rule as the metrics publication delay), so every stored ratio is rounded to
        # the REST precision.
        long_short[ratio_column] = (
            pd.to_numeric(long_short[ratio_column], errors="coerce").astype("float64").round(4)
        )
    long_short = long_short.dropna(subset=["top_trader_position_ratio"])
    long_short = long_short.sort_values("long_short_time", kind="stable").drop_duplicates(
        "long_short_time", keep="last"
    )
    return long_short.reset_index(drop=True)


def long_short_from_archive(archive_rows: pd.DataFrame) -> pd.DataFrame:
    """Stored rows from read_metrics_archive's frame; the archive's order is not kept."""
    return finalize_long_short(
        pd.DataFrame(
            {
                "long_short_time": archive_rows[REST_TIME_COLUMN],
                **{
                    stored: archive_rows[archive_column]
                    for stored, archive_column in ARCHIVE_RATIO_COLUMNS.items()
                },
            }
        )
    )


def parse_rest_top_trader_position_ratio(rows: list[dict[str, object]]) -> pd.DataFrame:
    """topLongShortPositionRatio rows (ratios as decimal strings) as stored rows.

    The endpoint serves the top-trader ratio only; the other two columns are NaN.
    """
    frame = pd.DataFrame(
        {
            "long_short_time": [int(str(row["timestamp"])) for row in rows],
            "top_trader_position_ratio": [float(str(row["longShortRatio"])) for row in rows],
            "account_ratio": np.nan,
            "taker_volume_ratio": np.nan,
        },
        columns=LONG_SHORT_COLUMNS,
    )
    return finalize_long_short(frame)


def long_short_path(data_dir: Path, symbol: str, area: str) -> Path:
    return data_dir / area / f"{symbol}.parquet"


def read_stored_long_short(data_dir: Path, symbol: str) -> pd.DataFrame:
    """Both areas together, for maintenance only; research reads via the research loader."""
    frames = [
        pd.read_parquet(path)
        for area in (LONG_SHORT_RESEARCH_AREA, LONG_SHORT_FINAL_TEST_AREA)
        if (path := long_short_path(data_dir, symbol, area)).exists()
    ]
    if not frames:
        return empty_long_short()
    return finalize_long_short(pd.concat(frames, ignore_index=True))


def write_long_short(
    frame: pd.DataFrame, data_dir: Path, symbol: str, final_test_cutoff: date
) -> None:
    """Split by the cutoff on long_short_time and replace both area files."""
    if list(frame.columns) != LONG_SHORT_COLUMNS:
        raise ValueError(f"unexpected long/short columns: {list(frame.columns)}")
    cutoff_milliseconds = day_start_milliseconds(final_test_cutoff)
    is_research = frame["long_short_time"] < cutoff_milliseconds
    for area, rows in (
        (LONG_SHORT_RESEARCH_AREA, frame[is_research]),
        (LONG_SHORT_FINAL_TEST_AREA, frame[~is_research]),
    ):
        replace_parquet(rows.reset_index(drop=True), long_short_path(data_dir, symbol, area))


def long_short_coverage(symbol: str, long_short: pd.DataFrame) -> MetricsCoverage:
    return grid_coverage(symbol, long_short["long_short_time"].to_numpy(dtype=np.int64))


def fetch_recent_long_short(client: httpx.Client, symbol: str, now: datetime) -> pd.DataFrame:
    """The last RECENT_LONG_SHORT_DAYS of 5-minute top-trader ratios, for the scanner."""
    end_milliseconds = milliseconds_from_datetime(now) + 1
    start_milliseconds = milliseconds_from_datetime(now - timedelta(days=RECENT_LONG_SHORT_DAYS))
    rows = fetch_top_trader_position_ratio_history(
        client, symbol, start_milliseconds, end_milliseconds
    )
    return parse_rest_top_trader_position_ratio(rows) if rows else empty_long_short()


def empty_long_short() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "long_short_time": pd.Series(dtype="int64"),
            **{column: pd.Series(dtype="float64") for column in LONG_SHORT_RATIO_COLUMNS},
        }
    )
