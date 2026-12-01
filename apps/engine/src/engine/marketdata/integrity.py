"""Continuity checking for stored candle history.

Binance omits minutes with no trades, and the exchange has occasional downtime,
so gaps are recorded as facts rather than silently filled. Research and reviews
consult the gap record instead of assuming continuous data.
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from engine.marketdata.storage import list_month_paths, read_month
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE


@dataclass(frozen=True)
class Gap:
    start_milliseconds: int
    end_milliseconds: int

    @property
    def missing_candles(self) -> int:
        return (self.end_milliseconds - self.start_milliseconds) // MILLISECONDS_PER_MINUTE


@dataclass(frozen=True)
class IntegrityReport:
    symbol: str
    first_open_milliseconds: int | None
    last_open_milliseconds: int | None
    candle_count: int
    gaps: list[Gap]


def find_gaps(open_times_milliseconds: "np.typing.NDArray[np.int64]") -> list[Gap]:
    """Gaps between consecutive 1m candles; a gap spans the missing range [start, end)."""
    if open_times_milliseconds.size < 2:
        return []
    differences = np.diff(open_times_milliseconds)
    gap_positions = np.nonzero(differences > MILLISECONDS_PER_MINUTE)[0]
    return [
        Gap(
            start_milliseconds=int(open_times_milliseconds[position]) + MILLISECONDS_PER_MINUTE,
            end_milliseconds=int(open_times_milliseconds[position + 1]),
        )
        for position in gap_positions
    ]


def check_symbol(data_dir: Path, symbol: str) -> IntegrityReport:
    month_paths = list_month_paths(data_dir, symbol, "1m")
    open_time_arrays = [
        read_month(path)["open_time"].to_numpy(dtype="int64") for path in month_paths
    ]
    if not open_time_arrays:
        return IntegrityReport(
            symbol=symbol,
            first_open_milliseconds=None,
            last_open_milliseconds=None,
            candle_count=0,
            gaps=[],
        )
    open_times = np.concatenate(open_time_arrays)
    if not bool(np.all(np.diff(open_times) > 0)):
        raise ValueError(f"{symbol}: stored candles are not strictly increasing across months")
    return IntegrityReport(
        symbol=symbol,
        first_open_milliseconds=int(open_times[0]),
        last_open_milliseconds=int(open_times[-1]),
        candle_count=int(open_times.size),
        gaps=find_gaps(open_times),
    )


def frame_is_strictly_increasing(frame: pd.DataFrame) -> bool:
    open_time = frame["open_time"]
    return bool(open_time.is_monotonic_increasing and open_time.is_unique)
