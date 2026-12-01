"""Funding-rate history of the USDT-M perpetuals named like the spot universe.

A funding rate is the periodic payment between perpetual-futures longs and
shorts: positive means longs pay shorts. Binance settles it every 8 hours at
00/08/16 UTC, but history has irregularities (other intervals, millisecond
offsets such as 08:00:00.005), so what the exchange reports is stored as is
and grid deviations are recorded, never filled or snapped.

Storage is one parquet per symbol per area: settlements before the final-test
cutoff under <data_dir>/funding, the rest under <data_dir>/final-test/funding.
Rows are tiny (~90 per month), so every update rewrites both files whole.

The first run takes every completed month from the data.binance.vision archive
(REST for months the archive does not publish) and the rest from REST; later
runs only fetch the REST tail after the newest stored settlement.
"""

import io
import os
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import httpx
import numpy as np
import pandas as pd
import structlog

from engine.marketdata.binance import (
    fetch_first_funding_milliseconds,
    fetch_funding_rates,
    fetch_monthly_funding_zip,
    fetch_recent_funding_rates,
)
from engine.marketdata.klines import normalize_epoch_to_milliseconds
from engine.marketdata.storage import iterate_months, month_start_milliseconds
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

logger = structlog.get_logger()

FUNDING_COLUMNS: Final = ["funding_time", "funding_rate"]
FUNDING_RESEARCH_AREA: Final = "funding"
FUNDING_FINAL_TEST_AREA: Final = "final-test/funding"
# market_data_status rows for funding use this in place of a candle timeframe.
FUNDING_STATUS_TIMEFRAME: Final = "funding"

STANDARD_FUNDING_INTERVAL_MILLISECONDS: Final = 8 * 60 * MILLISECONDS_PER_MINUTE
# Settlements are stamped a few milliseconds past the boundary; a minute of slack keeps
# those offsets from counting as grid deviations.
GRID_TOLERANCE_MILLISECONDS: Final = MILLISECONDS_PER_MINUTE

# The live scanner's funding window: the widest funding_rate_average (90) plus margin.
RECENT_FUNDING_SETTLEMENTS: Final = 100

# Archive header names seen across file vintages, mapped onto the stored columns.
ARCHIVE_TIME_COLUMNS: Final = ("calc_time", "fundingTime", "funding_time")
ARCHIVE_RATE_COLUMNS: Final = ("last_funding_rate", "fundingRate", "funding_rate")
# Header-less archives follow the layout of the headed ones.
HEADERLESS_ARCHIVE_COLUMNS: Final = ["calc_time", "funding_interval_hours", "last_funding_rate"]


@dataclass(frozen=True)
class FundingGap:
    """Settlements missing between two stored ones; end is the next stored settlement."""

    start_milliseconds: int
    end_milliseconds: int
    missing_settlements: int


@dataclass(frozen=True)
class FundingCoverage:
    symbol: str
    first_funding_milliseconds: int | None
    last_funding_milliseconds: int | None
    settlement_count: int
    gaps: list[FundingGap]


@dataclass(frozen=True)
class FundingUpdateResult:
    symbol: str
    months_from_archive: int
    settlements_added: int
    coverage: FundingCoverage


def finalize_funding(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize, validate and canonically order a raw funding frame."""
    funding = frame[FUNDING_COLUMNS].copy()
    funding["funding_time"] = normalize_epoch_to_milliseconds(
        funding["funding_time"].astype("int64")
    )
    funding["funding_rate"] = funding["funding_rate"].astype("float64")
    if funding["funding_rate"].isna().any():
        raise ValueError("funding frame contains settlements without a rate")
    funding = funding.sort_values("funding_time", kind="stable").drop_duplicates(
        "funding_time", keep="last"
    )
    return funding.reset_index(drop=True)


def parse_rest_funding(rows: list[dict[str, object]]) -> pd.DataFrame:
    """REST rows carry the rate as a decimal string; it becomes a research float here."""
    frame = pd.DataFrame(
        {
            "funding_time": [int(str(row["fundingTime"])) for row in rows],
            "funding_rate": [float(str(row["fundingRate"])) for row in rows],
        },
        columns=FUNDING_COLUMNS,
    )
    return finalize_funding(frame)


def parse_funding_zip(zip_bytes: bytes) -> pd.DataFrame:
    """Parse a monthly funding archive (one CSV, with or without a header row)."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        raw_bytes = archive.read(archive.namelist()[0])
    first_cell = raw_bytes.split(b"\n", 1)[0].split(b",", 1)[0].strip()
    has_header = not first_cell.isdigit()
    raw = pd.read_csv(
        io.BytesIO(raw_bytes),
        header=0 if has_header else None,
        names=None if has_header else HEADERLESS_ARCHIVE_COLUMNS,
    )
    time_column = _first_present(raw, ARCHIVE_TIME_COLUMNS)
    rate_column = _first_present(raw, ARCHIVE_RATE_COLUMNS)
    return finalize_funding(
        raw.rename(columns={time_column: "funding_time", rate_column: "funding_rate"})
    )


def funding_path(data_dir: Path, symbol: str, area: str) -> Path:
    return data_dir / area / f"{symbol}.parquet"


def read_stored_funding(data_dir: Path, symbol: str) -> pd.DataFrame:
    """Both areas together, for maintenance only; research reads via the research loader."""
    frames = [
        pd.read_parquet(path)
        for area in (FUNDING_RESEARCH_AREA, FUNDING_FINAL_TEST_AREA)
        if (path := funding_path(data_dir, symbol, area)).exists()
    ]
    if not frames:
        return _empty_funding()
    return finalize_funding(pd.concat(frames, ignore_index=True))


def write_funding(
    frame: pd.DataFrame, data_dir: Path, symbol: str, final_test_cutoff: date
) -> None:
    """Split by the cutoff on funding_time and replace both area files."""
    if list(frame.columns) != FUNDING_COLUMNS:
        raise ValueError(f"unexpected funding columns: {list(frame.columns)}")
    cutoff_milliseconds = _date_milliseconds(final_test_cutoff)
    is_research = frame["funding_time"] < cutoff_milliseconds
    for area, rows in (
        (FUNDING_RESEARCH_AREA, frame[is_research]),
        (FUNDING_FINAL_TEST_AREA, frame[~is_research]),
    ):
        _replace_parquet(rows.reset_index(drop=True), funding_path(data_dir, symbol, area))


def funding_coverage(symbol: str, funding: pd.DataFrame) -> FundingCoverage:
    """Gaps are intervals longer than the standard 8h; shorter ones are legitimate."""
    times = funding["funding_time"].to_numpy(dtype=np.int64)
    if times.size == 0:
        return FundingCoverage(symbol, None, None, 0, [])
    differences = np.diff(times)
    gap_positions = np.nonzero(
        differences > STANDARD_FUNDING_INTERVAL_MILLISECONDS + GRID_TOLERANCE_MILLISECONDS
    )[0]
    gaps = [
        FundingGap(
            start_milliseconds=int(times[position]) + STANDARD_FUNDING_INTERVAL_MILLISECONDS,
            end_milliseconds=int(times[position + 1]),
            missing_settlements=max(
                1, round(int(differences[position]) / STANDARD_FUNDING_INTERVAL_MILLISECONDS) - 1
            ),
        )
        for position in gap_positions
    ]
    return FundingCoverage(
        symbol=symbol,
        first_funding_milliseconds=int(times[0]),
        last_funding_milliseconds=int(times[-1]),
        settlement_count=int(times.size),
        gaps=gaps,
    )


def update_symbol_funding(
    client: httpx.Client,
    data_dir: Path,
    symbol: str,
    final_test_cutoff: date,
    now: datetime,
) -> FundingUpdateResult:
    now_milliseconds = milliseconds_from_datetime(now)
    existing = read_stored_funding(data_dir, symbol)
    fetched: list[pd.DataFrame] = []
    months_from_archive = 0

    if existing.empty:
        first_milliseconds = fetch_first_funding_milliseconds(client, symbol)
        tail_start = first_milliseconds
        first_month = datetime_from_milliseconds(first_milliseconds).date()
        for year, month in iterate_months(first_month, now.astimezone(UTC).date()):
            next_month_start = _next_month_start_milliseconds(year, month)
            if next_month_start > now_milliseconds:
                break
            archive = fetch_monthly_funding_zip(client, symbol, year, month)
            if archive is not None:
                month_funding = parse_funding_zip(archive)
                months_from_archive += 1
            else:
                month_funding = _fetch_rest_funding(
                    client,
                    symbol,
                    max(month_start_milliseconds(year, month), tail_start),
                    next_month_start,
                )
            fetched.append(month_funding)
            tail_start = next_month_start
    else:
        tail_start = int(existing["funding_time"].iloc[-1]) + 1
    fetched.append(_fetch_rest_funding(client, symbol, tail_start, now_milliseconds + 1))

    merged = finalize_funding(pd.concat([existing, *fetched], ignore_index=True))
    settlements_added = len(merged) - len(existing)
    if settlements_added > 0 or not funding_path(data_dir, symbol, FUNDING_RESEARCH_AREA).exists():
        write_funding(merged, data_dir, symbol, final_test_cutoff)
    coverage = funding_coverage(symbol, merged)
    logger.info(
        "funding_symbol_updated",
        symbol=symbol,
        months_from_archive=months_from_archive,
        settlements_added=settlements_added,
        settlement_count=coverage.settlement_count,
        gap_count=len(coverage.gaps),
    )
    return FundingUpdateResult(
        symbol=symbol,
        months_from_archive=months_from_archive,
        settlements_added=settlements_added,
        coverage=coverage,
    )


def fetch_recent_funding(client: httpx.Client, symbol: str) -> pd.DataFrame:
    """The newest settlements straight from the exchange, for the live scanner."""
    rows = fetch_recent_funding_rates(client, symbol, RECENT_FUNDING_SETTLEMENTS)
    return parse_rest_funding(rows) if rows else _empty_funding()


def _fetch_rest_funding(
    client: httpx.Client, symbol: str, start_milliseconds: int, end_milliseconds: int
) -> pd.DataFrame:
    if start_milliseconds >= end_milliseconds:
        return _empty_funding()
    rows = fetch_funding_rates(client, symbol, start_milliseconds, end_milliseconds)
    return parse_rest_funding(rows) if rows else _empty_funding()


def _replace_parquet(frame: pd.DataFrame, path: Path) -> None:
    """Write beside the target, then rename: a crash mid-write leaves the old file intact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(".parquet.tmp")
    frame.to_parquet(temporary_path, index=False)
    os.replace(temporary_path, path)


def _empty_funding() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "funding_time": pd.Series(dtype="int64"),
            "funding_rate": pd.Series(dtype="float64"),
        }
    )


def _first_present(frame: pd.DataFrame, candidates: tuple[str, ...]) -> str:
    for column in candidates:
        if column in frame.columns:
            return column
    raise ValueError(f"funding archive has none of {candidates}: {list(frame.columns)}")


def _date_milliseconds(day: date) -> int:
    return milliseconds_from_datetime(datetime(day.year, day.month, day.day, tzinfo=UTC))


def _next_month_start_milliseconds(year: int, month: int) -> int:
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    return month_start_milliseconds(next_year, next_month)
