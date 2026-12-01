"""Parquet layout for candle history.

Research-eligible months live under <data_dir>/candles, months at or after the
final-test cutoff under <data_dir>/final-test/candles. Research code must never
read the final-test area; keeping the split in the directory layout makes that
enforceable rather than a convention.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

CANDLE_COLUMNS = ["open_time", "open", "high", "low", "close", "volume"]

RESEARCH_AREA = "candles"
FINAL_TEST_AREA = "final-test/candles"


def is_final_test_month(year: int, month: int, final_test_cutoff: date) -> bool:
    return date(year, month, 1) >= final_test_cutoff


def month_path(
    data_dir: Path,
    symbol: str,
    timeframe: str,
    year: int,
    month: int,
    final_test_cutoff: date,
) -> Path:
    area = FINAL_TEST_AREA if is_final_test_month(year, month, final_test_cutoff) else RESEARCH_AREA
    return data_dir / area / symbol / timeframe / f"{year:04d}-{month:02d}.parquet"


def write_month(frame: pd.DataFrame, path: Path) -> None:
    if list(frame.columns) != CANDLE_COLUMNS:
        raise ValueError(f"unexpected candle columns: {list(frame.columns)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)


def read_month(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path)


def list_month_paths(data_dir: Path, symbol: str, timeframe: str) -> list[Path]:
    """All stored months for a symbol, research and final-test areas together.

    For integrity checking and aggregation only — research data access goes
    through the research area exclusively.
    """
    paths = [
        path
        for area in (RESEARCH_AREA, FINAL_TEST_AREA)
        for path in sorted((data_dir / area / symbol / timeframe).glob("*.parquet"))
    ]
    return paths


def month_start_milliseconds(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)


def iterate_months(start: date, end: date) -> list[tuple[int, int]]:
    """Inclusive list of (year, month) from start's month through end's month."""
    months: list[tuple[int, int]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months
