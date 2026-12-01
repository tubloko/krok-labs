"""Open-interest history: metrics archive parsing, coverage, area split, research loader.

The shared fetch (resume, checkpoints, unpublished days) is tested in test_metrics_update.
"""

import io
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from engine.marketdata.metrics_archive import read_metrics_archive
from engine.marketdata.open_interest import (
    open_interest_coverage,
    open_interest_from_archive,
    parse_rest_open_interest,
    read_stored_open_interest,
    write_open_interest,
)
from engine.research.loader import ResearchDataNotFoundError, load_research_open_interest

MINUTE = 60_000
FIVE_MINUTES = 5 * MINUTE
DAY_MILLISECONDS = 86_400_000
JANUARY_10_2024 = 1_704_844_800_000
FEBRUARY_2024 = 1_706_745_600_000
CUTOFF = date(2024, 2, 1)

# The layout data.binance.vision serves (checked against BTCUSDT 2026-11-06 and 2026-11-07).
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,"
    "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
    "count_long_short_ratio,sum_taker_long_short_vol_ratio"
)


def zip_with_csv(csv_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-metrics-2024-01-10.csv", csv_text)
    return buffer.getvalue()


def metrics_line(create_time: str, open_interest: str, value: str) -> str:
    return f"{create_time},BTCUSDT,{open_interest},{value},3.3,2.1,2.9,1.4"


def parse_open_interest_zip(zip_bytes: bytes) -> pd.DataFrame:
    return open_interest_from_archive(read_metrics_archive(zip_bytes))


def test_archive_rows_are_sorted_and_restamped_to_the_rest_convention() -> None:
    # Out of order like the real files; the 00:10 row has no open interest.
    lines = [
        metrics_line(
            "2024-01-10 00:05:00", "94253.4280000000000000", "7184448698.6144000000000000"
        ),
        metrics_line(
            "2024-01-10 00:00:00", "94230.5990000000000000", "7183678283.6037890000000000"
        ),
        metrics_line("2024-01-10 00:10:00", "", ""),
    ]

    parsed = parse_open_interest_zip(zip_with_csv("\n".join([METRICS_HEADER, *lines]) + "\n"))

    # Archive 00:00:00 is the value the REST endpoint stamps 00:05:00.
    assert parsed["open_interest_time"].tolist() == [
        JANUARY_10_2024 + FIVE_MINUTES,
        JANUARY_10_2024 + 2 * FIVE_MINUTES,
    ]
    assert parsed["sum_open_interest"].tolist() == [94230.599, 94253.428]
    assert parsed["sum_open_interest_value"].tolist() == [7183678283.603789, 7184448698.6144]


def test_header_less_archive_follows_the_headed_layout() -> None:
    line = metrics_line("2024-01-10 00:00:00", "100.5", "5025.0")

    parsed = parse_open_interest_zip(zip_with_csv(line + "\n"))

    assert parsed["open_interest_time"].tolist() == [JANUARY_10_2024 + FIVE_MINUTES]
    assert parsed["sum_open_interest"].tolist() == [100.5]


def test_rest_rows_keep_the_exchange_stamp() -> None:
    rows: list[dict[str, object]] = [
        {
            "symbol": "BTCUSDT",
            "sumOpenInterest": "94230.59900000",
            "sumOpenInterestValue": "7183678283.60378900",
            "CMCCirculatingSupply": "20105365.00000000",
            "timestamp": JANUARY_10_2024 + FIVE_MINUTES,
        }
    ]

    parsed = parse_rest_open_interest(rows)

    assert parsed["open_interest_time"].tolist() == [JANUARY_10_2024 + FIVE_MINUTES]
    assert parsed["sum_open_interest"].tolist() == [94230.599]


def day_rows(day_start: int, value: float = 1000.0) -> pd.DataFrame:
    """A complete archive day in stored times: 00:05 of the day through 00:00 of the next."""
    return pd.DataFrame(
        {
            "open_interest_time": pd.Series(
                [day_start + (index + 1) * FIVE_MINUTES for index in range(288)], dtype="int64"
            ),
            "sum_open_interest": pd.Series([value] * 288, dtype="float64"),
            "sum_open_interest_value": pd.Series([value * 40] * 288, dtype="float64"),
        }
    )


def test_coverage_records_a_missing_day_and_a_missing_row_as_gaps() -> None:
    first_day = day_rows(JANUARY_10_2024)
    third_day = day_rows(JANUARY_10_2024 + 2 * DAY_MILLISECONDS)
    with_hole = first_day.drop(index=10)
    frame = pd.concat([with_hole, third_day], ignore_index=True)

    coverage = open_interest_coverage("BTCUSDT", frame)

    assert coverage.row_count == 2 * 288 - 1
    hole = JANUARY_10_2024 + 11 * FIVE_MINUTES
    second_day_start = JANUARY_10_2024 + DAY_MILLISECONDS
    assert [
        (gap.start_milliseconds, gap.end_milliseconds, gap.missing_rows) for gap in coverage.gaps
    ] == [
        (hole, hole + FIVE_MINUTES, 1),
        (second_day_start + FIVE_MINUTES, second_day_start + DAY_MILLISECONDS + FIVE_MINUTES, 288),
    ]


def test_write_splits_by_cutoff_and_the_research_loader_never_sees_final_test(
    tmp_path: Path,
) -> None:
    times = [FEBRUARY_2024 - FIVE_MINUTES, FEBRUARY_2024, FEBRUARY_2024 + FIVE_MINUTES]
    frame = pd.DataFrame(
        {
            "open_interest_time": pd.Series(times, dtype="int64"),
            "sum_open_interest": [1.0, 2.0, 3.0],
            "sum_open_interest_value": [40.0, 80.0, 120.0],
        }
    )
    write_open_interest(frame, tmp_path, "BTCUSDT", CUTOFF)

    assert (tmp_path / "final-test/open_interest/BTCUSDT.parquet").exists()
    assert load_research_open_interest(tmp_path, "BTCUSDT")["open_interest_time"].tolist() == [
        times[0]
    ]
    assert read_stored_open_interest(tmp_path, "BTCUSDT")["open_interest_time"].tolist() == times
    with pytest.raises(ValueError, match="final-test"):
        load_research_open_interest(tmp_path / "final-test", "BTCUSDT")
    with pytest.raises(ValueError, match="invalid symbol"):
        load_research_open_interest(tmp_path, "../final-test/open_interest/BTCUSDT")


def test_research_loader_raises_when_the_symbol_has_no_open_interest_file(
    tmp_path: Path,
) -> None:
    with pytest.raises(ResearchDataNotFoundError):
        load_research_open_interest(tmp_path, "BTCUSDT")
