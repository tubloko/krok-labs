"""Open-interest history of the USDT-M perpetuals named like the spot universe.

Open interest is the total size of the perpetual-futures positions still open: it
grows when new leveraged positions are opened and shrinks when they are closed or
liquidated. Binance publishes it on a 5-minute grid, in base-asset units
(sum_open_interest) and in quote units at the time's mark price (sum_open_interest_value).

Source: the daily futures metrics archives (engine.marketdata.metrics_archive, which also
documents the REST time convention and the publication delay), fetched by
engine.marketdata.metrics_update together with the long/short ratios.

Storage mirrors funding: one parquet per symbol per area, rows before the final-test
cutoff under <data_dir>/open_interest, the rest under <data_dir>/final-test/open_interest.
Days the archive does not publish leave holes in the 5-minute grid; coverage records them.
"""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
import numpy as np
import pandas as pd

from engine.marketdata.binance import fetch_open_interest_history
from engine.marketdata.metrics_archive import (
    REST_TIME_COLUMN,
    MetricsCoverage,
    day_start_milliseconds,
    grid_coverage,
    replace_parquet,
)
from engine.utc import milliseconds_from_datetime

OPEN_INTEREST_COLUMNS: Final = [
    "open_interest_time",
    "sum_open_interest",
    "sum_open_interest_value",
]
OPEN_INTEREST_RESEARCH_AREA: Final = "open_interest"
OPEN_INTEREST_FINAL_TEST_AREA: Final = "final-test/open_interest"
# market_data_status rows for open interest use this in place of a candle timeframe.
OPEN_INTEREST_STATUS_TIMEFRAME: Final = "open_interest"

# The live scanner's open-interest window: the widest open-interest block (120 bars of 4h,
# 20 days) plus margin, inside the REST endpoint's ~30-day retention.
RECENT_OPEN_INTEREST_DAYS: Final = 25


def finalize_open_interest(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize and canonically order a raw frame; rows without open interest are dropped.

    A dropped row is a hole in the grid like a missing one, and coverage records it.
    """
    open_interest = frame[OPEN_INTEREST_COLUMNS].copy()
    open_interest["open_interest_time"] = open_interest["open_interest_time"].astype("int64")
    for value_column in ("sum_open_interest", "sum_open_interest_value"):
        open_interest[value_column] = pd.to_numeric(
            open_interest[value_column], errors="coerce"
        ).astype("float64")
    open_interest = open_interest.dropna(subset=["sum_open_interest"])
    open_interest = open_interest.sort_values("open_interest_time", kind="stable").drop_duplicates(
        "open_interest_time", keep="last"
    )
    return open_interest.reset_index(drop=True)


def open_interest_from_archive(archive_rows: pd.DataFrame) -> pd.DataFrame:
    """Stored rows from read_metrics_archive's frame; the archive's order is not kept."""
    return finalize_open_interest(
        pd.DataFrame(
            {
                "open_interest_time": archive_rows[REST_TIME_COLUMN],
                "sum_open_interest": archive_rows["sum_open_interest"],
                "sum_open_interest_value": archive_rows["sum_open_interest_value"],
            }
        )
    )


def parse_rest_open_interest(rows: list[dict[str, object]]) -> pd.DataFrame:
    """REST rows carry the amounts as decimal strings; they become research floats here."""
    frame = pd.DataFrame(
        {
            "open_interest_time": [int(str(row["timestamp"])) for row in rows],
            "sum_open_interest": [float(str(row["sumOpenInterest"])) for row in rows],
            "sum_open_interest_value": [float(str(row["sumOpenInterestValue"])) for row in rows],
        },
        columns=OPEN_INTEREST_COLUMNS,
    )
    return finalize_open_interest(frame)


def open_interest_path(data_dir: Path, symbol: str, area: str) -> Path:
    return data_dir / area / f"{symbol}.parquet"


def read_stored_open_interest(data_dir: Path, symbol: str) -> pd.DataFrame:
    """Both areas together, for maintenance only; research reads via the research loader."""
    frames = [
        pd.read_parquet(path)
        for area in (OPEN_INTEREST_RESEARCH_AREA, OPEN_INTEREST_FINAL_TEST_AREA)
        if (path := open_interest_path(data_dir, symbol, area)).exists()
    ]
    if not frames:
        return empty_open_interest()
    return finalize_open_interest(pd.concat(frames, ignore_index=True))


def write_open_interest(
    frame: pd.DataFrame, data_dir: Path, symbol: str, final_test_cutoff: date
) -> None:
    """Split by the cutoff on open_interest_time and replace both area files."""
    if list(frame.columns) != OPEN_INTEREST_COLUMNS:
        raise ValueError(f"unexpected open interest columns: {list(frame.columns)}")
    cutoff_milliseconds = day_start_milliseconds(final_test_cutoff)
    is_research = frame["open_interest_time"] < cutoff_milliseconds
    for area, rows in (
        (OPEN_INTEREST_RESEARCH_AREA, frame[is_research]),
        (OPEN_INTEREST_FINAL_TEST_AREA, frame[~is_research]),
    ):
        replace_parquet(rows.reset_index(drop=True), open_interest_path(data_dir, symbol, area))


def open_interest_coverage(symbol: str, open_interest: pd.DataFrame) -> MetricsCoverage:
    return grid_coverage(symbol, open_interest["open_interest_time"].to_numpy(dtype=np.int64))


def fetch_recent_open_interest(client: httpx.Client, symbol: str, now: datetime) -> pd.DataFrame:
    """The last RECENT_OPEN_INTEREST_DAYS of 5-minute rows from the exchange, for the scanner."""
    end_milliseconds = milliseconds_from_datetime(now) + 1
    start_milliseconds = milliseconds_from_datetime(now - timedelta(days=RECENT_OPEN_INTEREST_DAYS))
    rows = fetch_open_interest_history(client, symbol, start_milliseconds, end_milliseconds)
    return parse_rest_open_interest(rows) if rows else empty_open_interest()


def empty_open_interest() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_interest_time": pd.Series(dtype="int64"),
            "sum_open_interest": pd.Series(dtype="float64"),
            "sum_open_interest_value": pd.Series(dtype="float64"),
        }
    )
