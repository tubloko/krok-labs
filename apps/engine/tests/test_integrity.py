from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.marketdata.integrity import Gap, IntegrityReport, check_symbol, find_gaps
from engine.marketdata.storage import CANDLE_COLUMNS, month_path, write_month

MINUTE = 60_000
JANUARY_31_2356 = 1_706_745_360_000  # 2024-01-31 23:56 UTC
FEBRUARY_FIRST = 1_706_745_600_000  # 2024-02-01 00:00 UTC
# February lands in the final-test area, so the check must read both areas in order.
CUTOFF = date(2024, 2, 1)


def open_times(*values: int) -> "np.typing.NDArray[np.int64]":
    return np.array(values, dtype=np.int64)


def write_minute_month(data_dir: Path, year: int, month: int, open_time_values: list[int]) -> None:
    frame = pd.DataFrame(
        {
            "open_time": pd.Series(open_time_values, dtype="int64"),
            **{column: 1.0 for column in CANDLE_COLUMNS[1:]},
        }
    )
    write_month(frame, month_path(data_dir, "BTCUSDT", "1m", year, month, CUTOFF))


def test_continuous_minutes_have_no_gaps() -> None:
    assert find_gaps(open_times(0, MINUTE, 2 * MINUTE)) == []


def test_interior_gap_covers_exactly_the_missing_minutes() -> None:
    gaps = find_gaps(open_times(0, MINUTE, 4 * MINUTE, 5 * MINUTE))

    assert gaps == [Gap(start_milliseconds=2 * MINUTE, end_milliseconds=4 * MINUTE)]
    assert gaps[0].missing_candles == 2


def test_gap_spanning_two_stored_months_is_found(tmp_path: Path) -> None:
    write_minute_month(tmp_path, 2024, 1, [JANUARY_31_2356, JANUARY_31_2356 + MINUTE])
    write_minute_month(tmp_path, 2024, 2, [FEBRUARY_FIRST + MINUTE])

    report = check_symbol(tmp_path, "BTCUSDT")

    assert report == IntegrityReport(
        symbol="BTCUSDT",
        first_open_milliseconds=JANUARY_31_2356,
        last_open_milliseconds=FEBRUARY_FIRST + MINUTE,
        candle_count=3,
        gaps=[
            Gap(
                start_milliseconds=JANUARY_31_2356 + 2 * MINUTE,
                end_milliseconds=FEBRUARY_FIRST + MINUTE,
            )
        ],
    )
    assert report.gaps[0].missing_candles == 3


def test_symbol_without_stored_data_gives_empty_report(tmp_path: Path) -> None:
    assert check_symbol(tmp_path, "BTCUSDT") == IntegrityReport(
        symbol="BTCUSDT",
        first_open_milliseconds=None,
        last_open_milliseconds=None,
        candle_count=0,
        gaps=[],
    )


def test_months_that_overlap_are_rejected(tmp_path: Path) -> None:
    write_minute_month(tmp_path, 2024, 1, [JANUARY_31_2356, FEBRUARY_FIRST + MINUTE])
    write_minute_month(tmp_path, 2024, 2, [FEBRUARY_FIRST + MINUTE])

    with pytest.raises(ValueError, match="strictly increasing"):
        check_symbol(tmp_path, "BTCUSDT")
