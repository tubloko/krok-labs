"""Candle, funding-rate, open-interest and long/short access for research code.

This is the only way research reads market data. Paths are built exclusively
under the research areas from a validated symbol and timeframe, so no argument
can steer a read into data/final-test.
"""

import re
from datetime import datetime
from pathlib import Path

import pandas as pd

from engine.marketdata.funding import FUNDING_COLUMNS, FUNDING_RESEARCH_AREA
from engine.marketdata.long_short import LONG_SHORT_COLUMNS, LONG_SHORT_RESEARCH_AREA
from engine.marketdata.open_interest import OPEN_INTEREST_COLUMNS, OPEN_INTEREST_RESEARCH_AREA
from engine.marketdata.storage import CANDLE_COLUMNS, FINAL_TEST_AREA, RESEARCH_AREA
from engine.marketdata.timeframes import timeframe_milliseconds
from engine.utc import milliseconds_from_datetime

SYMBOL_PATTERN = re.compile(r"[A-Z0-9]+")
MONTH_FILE_PATTERN = re.compile(r"(\d{4})-(\d{2})")
FINAL_TEST_DIRECTORY_NAME = FINAL_TEST_AREA.split("/")[0]


class ResearchDataNotFoundError(LookupError):
    pass


def load_research_candles(
    data_dir: Path,
    symbol: str,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Candles of one symbol/timeframe from the research area, oldest first.

    `start` is inclusive and `end` exclusive, both compared against open_time.
    """
    timeframe_directory = _research_timeframe_directory(data_dir, symbol, timeframe)
    start_milliseconds = None if start is None else milliseconds_from_datetime(start)
    end_milliseconds = None if end is None else milliseconds_from_datetime(end)

    month_paths = [
        path
        for path in sorted(timeframe_directory.glob("*.parquet"))
        if _month_may_overlap(path, start, end)
    ]
    if not month_paths:
        raise ResearchDataNotFoundError(
            f"no research candles for {symbol} {timeframe} under {timeframe_directory}"
            f" (start={start}, end={end})"
        )

    candles = pd.concat([pd.read_parquet(path) for path in month_paths], ignore_index=True)
    if list(candles.columns) != CANDLE_COLUMNS:
        raise ValueError(f"unexpected candle columns: {list(candles.columns)}")
    if start_milliseconds is not None:
        candles = candles[candles["open_time"] >= start_milliseconds]
    if end_milliseconds is not None:
        candles = candles[candles["open_time"] < end_milliseconds]
    candles = candles.reset_index(drop=True)

    if candles.empty:
        raise ResearchDataNotFoundError(
            f"no research candles for {symbol} {timeframe} between {start} and {end}"
        )
    if not candles["open_time"].is_monotonic_increasing or candles["open_time"].duplicated().any():
        raise ValueError(f"open_time is not strictly increasing for {symbol} {timeframe}")
    return candles


def load_research_funding(
    data_dir: Path,
    symbol: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Funding settlements of one perpetual from the research area, oldest first.

    `start` is inclusive and `end` exclusive, both compared against funding_time.
    A missing file raises; a window without settlements is an empty frame, since
    funding history starts years after the spot candles.
    """
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError(f"invalid symbol: {symbol!r}")
    path = _research_root(data_dir, FUNDING_RESEARCH_AREA) / f"{symbol}.parquet"
    if not path.exists():
        raise ResearchDataNotFoundError(f"no research funding for {symbol} at {path}")
    funding = pd.read_parquet(path)
    if list(funding.columns) != FUNDING_COLUMNS:
        raise ValueError(f"unexpected funding columns: {list(funding.columns)}")
    if start is not None:
        funding = funding[funding["funding_time"] >= milliseconds_from_datetime(start)]
    if end is not None:
        funding = funding[funding["funding_time"] < milliseconds_from_datetime(end)]
    funding = funding.reset_index(drop=True)
    if (
        not funding["funding_time"].is_monotonic_increasing
        or funding["funding_time"].duplicated().any()
    ):
        raise ValueError(f"funding_time is not strictly increasing for {symbol}")
    return funding


def load_research_open_interest(data_dir: Path, symbol: str) -> pd.DataFrame:
    """5-minute open-interest rows of one perpetual from the research area, oldest first.

    A missing file raises, like funding: a spec that reads open interest cannot be
    evaluated without it.
    """
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError(f"invalid symbol: {symbol!r}")
    path = _research_root(data_dir, OPEN_INTEREST_RESEARCH_AREA) / f"{symbol}.parquet"
    if not path.exists():
        raise ResearchDataNotFoundError(f"no research open interest for {symbol} at {path}")
    open_interest = pd.read_parquet(path)
    if list(open_interest.columns) != OPEN_INTEREST_COLUMNS:
        raise ValueError(f"unexpected open interest columns: {list(open_interest.columns)}")
    times = open_interest["open_interest_time"]
    if not times.is_monotonic_increasing or times.duplicated().any():
        raise ValueError(f"open_interest_time is not strictly increasing for {symbol}")
    return open_interest.reset_index(drop=True)


def load_research_long_short(data_dir: Path, symbol: str) -> pd.DataFrame:
    """5-minute long/short ratios of one perpetual from the research area, oldest first.

    A missing file raises, like open interest.
    """
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError(f"invalid symbol: {symbol!r}")
    path = _research_root(data_dir, LONG_SHORT_RESEARCH_AREA) / f"{symbol}.parquet"
    if not path.exists():
        raise ResearchDataNotFoundError(f"no research long/short ratios for {symbol} at {path}")
    long_short = pd.read_parquet(path)
    if list(long_short.columns) != LONG_SHORT_COLUMNS:
        raise ValueError(f"unexpected long/short columns: {list(long_short.columns)}")
    times = long_short["long_short_time"]
    if not times.is_monotonic_increasing or times.duplicated().any():
        raise ValueError(f"long_short_time is not strictly increasing for {symbol}")
    return long_short.reset_index(drop=True)


def _research_root(data_dir: Path, area: str) -> Path:
    research_root = data_dir / area
    if FINAL_TEST_DIRECTORY_NAME in research_root.resolve().parts:
        raise ValueError(f"data_dir points inside the final-test area: {data_dir}")
    return research_root


def _research_timeframe_directory(data_dir: Path, symbol: str, timeframe: str) -> Path:
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError(f"invalid symbol: {symbol!r}")
    timeframe_milliseconds(timeframe)
    return _research_root(data_dir, RESEARCH_AREA) / symbol / timeframe


def _month_may_overlap(path: Path, start: datetime | None, end: datetime | None) -> bool:
    match = MONTH_FILE_PATTERN.fullmatch(path.stem)
    if match is None:
        raise ValueError(f"unexpected candle file name: {path}")
    month_key = (int(match.group(1)), int(match.group(2)))
    if start is not None and month_key < (start.year, start.month):
        return False
    return end is None or month_key <= (end.year, end.month)
