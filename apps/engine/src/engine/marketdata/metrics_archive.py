"""The Binance Vision daily futures "metrics" archive and its 5-minute grid.

One CSV per USDT-M perpetual and day (history from about 2021-12), rows not in time
order, columns create_time, symbol, sum_open_interest, sum_open_interest_value,
count_toptrader_long_short_ratio, sum_toptrader_long_short_ratio, count_long_short_ratio,
sum_taker_long_short_vol_ratio. Two stores are cut from it: open interest
(engine.marketdata.open_interest) and the long/short ratios (engine.marketdata.long_short);
engine.marketdata.metrics_update fetches each day once for both.

Two timing facts, both checked against the exchange (BTCUSDT; open interest on
2026-11-08, the top-trader position and global account ratios on 2026-11-09):

- The archive's create_time labels each row five minutes EARLIER than the REST
  statistics endpoints label the same value (archive 2026-11-06 00:00:00 carries what
  REST stamps 00:05:00, row after row). The REST stamp is the observation time: an
  archive row holds a value observed up to five minutes after its own label. Stored
  times use the REST convention, create_time + 5 minutes.
- REST publishes the row stamped T two to three minutes after T, while the scanner
  evaluates a bar one minute after its close. A row therefore counts for a bar only
  once T + METRICS_PUBLICATION_DELAY_MILLISECONDS is at or before the bar's close
  (see blocks.metrics_rows_by_bar_close): the backtest then sees exactly what the live
  scanner can fetch, and never a value published after the bar closed.
"""

import io
import os
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from engine.marketdata.klines import normalize_epoch_to_milliseconds
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

METRICS_INTERVAL_MILLISECONDS: Final = 5 * MILLISECONDS_PER_MINUTE
ARCHIVE_TO_REST_TIME_SHIFT_MILLISECONDS: Final = METRICS_INTERVAL_MILLISECONDS
# One grid step: the observed 2-3 minute publication lag stays inside it, and on the
# 5-minute grid any delay between 1 and 5 minutes selects the same row.
METRICS_PUBLICATION_DELAY_MILLISECONDS: Final = METRICS_INTERVAL_MILLISECONDS
GRID_TOLERANCE_MILLISECONDS: Final = MILLISECONDS_PER_MINUTE
# Where the metrics archive's history begins (about 2021-12); no earlier day is requested.
METRICS_ARCHIVE_FIRST_DAY: Final = date(2021, 12, 1)
UNIX_EPOCH: Final = pd.Timestamp(0, tz="UTC")

# The column read_metrics_archive puts in place of create_time: the REST-convention stamp.
REST_TIME_COLUMN: Final = "rest_time"
ARCHIVE_HEADER_FIRST_CELL: Final = b"create_time"
# Header-less archives, should any vintage lack the header, follow the headed layout.
HEADERLESS_ARCHIVE_COLUMNS: Final = [
    "create_time",
    "symbol",
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
]


@dataclass(frozen=True)
class MetricsGap:
    """5-minute rows missing between two stored ones; end is the next stored row."""

    start_milliseconds: int
    end_milliseconds: int
    missing_rows: int


@dataclass(frozen=True)
class MetricsCoverage:
    symbol: str
    first_milliseconds: int | None
    last_milliseconds: int | None
    row_count: int
    gaps: list[MetricsGap]


def read_metrics_archive(zip_bytes: bytes) -> pd.DataFrame:
    """The archive's raw columns, create_time replaced by REST_TIME_COLUMN (epoch ms).

    Rows keep the archive's order and values; each store selects, cleans and sorts its own.
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        raw_bytes = archive.read(archive.namelist()[0])
    has_header = raw_bytes.lstrip().startswith(ARCHIVE_HEADER_FIRST_CELL)
    raw = pd.read_csv(
        io.BytesIO(raw_bytes),
        header=0 if has_header else None,
        names=None if has_header else HEADERLESS_ARCHIVE_COLUMNS,
    )
    raw[REST_TIME_COLUMN] = (
        _archive_time_milliseconds(raw) + ARCHIVE_TO_REST_TIME_SHIFT_MILLISECONDS
    )
    return raw.drop(columns="create_time")


def grid_coverage(symbol: str, times: npt.NDArray[np.int64]) -> MetricsCoverage:
    """Gaps are intervals longer than the 5-minute grid step (a minute of slack)."""
    if times.size == 0:
        return MetricsCoverage(symbol, None, None, 0, [])
    differences = np.diff(times)
    gap_positions = np.nonzero(
        differences > METRICS_INTERVAL_MILLISECONDS + GRID_TOLERANCE_MILLISECONDS
    )[0]
    gaps = [
        MetricsGap(
            start_milliseconds=int(times[position]) + METRICS_INTERVAL_MILLISECONDS,
            end_milliseconds=int(times[position + 1]),
            missing_rows=max(
                1, round(int(differences[position]) / METRICS_INTERVAL_MILLISECONDS) - 1
            ),
        )
        for position in gap_positions
    ]
    return MetricsCoverage(
        symbol=symbol,
        first_milliseconds=int(times[0]),
        last_milliseconds=int(times[-1]),
        row_count=int(times.size),
        gaps=gaps,
    )


def archive_day(rest_time: int) -> date:
    """The archive day a stored row came from (stored times are shifted past create_time)."""
    return datetime_from_milliseconds(rest_time - ARCHIVE_TO_REST_TIME_SHIFT_MILLISECONDS).date()


def day_start_milliseconds(day: date) -> int:
    return milliseconds_from_datetime(datetime(day.year, day.month, day.day, tzinfo=UTC))


def replace_parquet(frame: pd.DataFrame, path: Path) -> None:
    """Write beside the target, then rename: a crash mid-write leaves the old file intact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(".parquet.tmp")
    frame.to_parquet(temporary_path, index=False)
    os.replace(temporary_path, path)


def _archive_time_milliseconds(raw: pd.DataFrame) -> "pd.Series[int]":
    """Archive create_time as epoch ms: "YYYY-MM-DD HH:MM:SS" UTC, or a raw epoch number."""
    create_time = raw["create_time"]
    if pd.api.types.is_numeric_dtype(create_time):
        return normalize_epoch_to_milliseconds(create_time.astype("int64"))
    moments = pd.to_datetime(create_time, format="%Y-%m-%d %H:%M:%S", utc=True)
    # Through a timedelta, not astype: the parsed resolution (s, ms, ns) varies by pandas version.
    return ((moments - UNIX_EPOCH) // pd.Timedelta(milliseconds=1)).astype("int64")
