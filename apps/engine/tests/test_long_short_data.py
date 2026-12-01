"""Long/short-ratio history: both stores from one archive, restamp, area split, loader, REST.

The shared fetch (resume, checkpoints, unpublished days) is tested in test_metrics_update.
"""

import io
import math
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from engine.marketdata.long_short import (
    LONG_SHORT_COLUMNS,
    long_short_from_archive,
    parse_rest_top_trader_position_ratio,
    read_stored_long_short,
    write_long_short,
)
from engine.marketdata.metrics_archive import read_metrics_archive
from engine.marketdata.open_interest import open_interest_from_archive
from engine.research.loader import ResearchDataNotFoundError, load_research_long_short

FIVE_MINUTES = 300_000
# 2026-11-07 00:00 UTC.
NOVEMBER_7_2026 = 1_794_009_600_000
FEBRUARY_2024 = 1_706_745_600_000
CUTOFF = date(2024, 2, 1)

# The layout data.binance.vision serves (checked against BTCUSDT 2026-11-07).
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,"
    "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
    "count_long_short_ratio,sum_taker_long_short_vol_ratio"
)


def zip_with_csv(csv_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-metrics-2026-11-07.csv", csv_text)
    return buffer.getvalue()


# Real rows of BTCUSDT-metrics-2026-11-07 (out of order, as served), plus two made-up rows:
# 00:15 has open interest but no ratios, 00:20 ratios but no open interest.
ARCHIVE_LINES = [
    "2026-11-07 00:10:00,BTCUSDT,96355.896,7.3e9,3.35671212,2.08444000,3.12670546,1.51362300",
    "2026-11-07 00:00:00,BTCUSDT,96382.611,7.3e9,3.35987654,2.08597900,3.13063383,1.93142900",
    "2026-11-07 00:05:00,BTCUSDT,96382.611,7.3e9,3.35757368,2.08497000,3.12873080,3.83791500",
    "2026-11-07 00:15:00,BTCUSDT,96349.824,7.3e9,,,,",
    "2026-11-07 00:20:00,BTCUSDT,,,3.35579986,2.08407100,3.12734696,0.96303100",
]


def test_one_archive_feeds_both_stores_each_dropping_its_own_empty_rows() -> None:
    archive_rows = read_metrics_archive(
        zip_with_csv("\n".join([METRICS_HEADER, *ARCHIVE_LINES]) + "\n")
    )

    long_short = long_short_from_archive(archive_rows)
    open_interest = open_interest_from_archive(archive_rows)

    assert list(long_short.columns) == LONG_SHORT_COLUMNS
    # Sorted, restamped +5 minutes (archive 00:05 is what REST stamps 00:10, verified on
    # 2026-11-09 for the top-trader position and global account ratios), no 00:15 row.
    assert long_short["long_short_time"].tolist() == [
        NOVEMBER_7_2026 + minutes * 60_000 for minutes in (5, 10, 15, 25)
    ]
    # Stored ratios are rounded to the live REST precision of 4 decimals: the backtest
    # must not see a sharper value than the scanner can fetch.
    assert long_short["top_trader_position_ratio"].tolist() == [2.086, 2.085, 2.0844, 2.0841]
    assert long_short["account_ratio"].tolist() == [3.1306, 3.1287, 3.1267, 3.1273]
    assert long_short["taker_volume_ratio"].tolist() == [1.9314, 3.8379, 1.5136, 0.963]
    assert open_interest["open_interest_time"].tolist() == [
        NOVEMBER_7_2026 + minutes * 60_000 for minutes in (5, 10, 15, 20)
    ]


def test_a_row_with_a_top_trader_ratio_keeps_its_missing_other_ratios_as_nan() -> None:
    line = "2026-11-07 00:00:00,BTCUSDT,96382.611,7.3e9,3.35987654,2.08597900,,"

    long_short = long_short_from_archive(
        read_metrics_archive(zip_with_csv("\n".join([METRICS_HEADER, line]) + "\n"))
    )

    assert long_short["top_trader_position_ratio"].tolist() == [2.086]
    assert math.isnan(long_short["account_ratio"].iloc[0])
    assert math.isnan(long_short["taker_volume_ratio"].iloc[0])


def test_header_less_archive_follows_the_headed_layout() -> None:
    long_short = long_short_from_archive(read_metrics_archive(zip_with_csv(ARCHIVE_LINES[1])))

    assert long_short["long_short_time"].tolist() == [NOVEMBER_7_2026 + FIVE_MINUTES]
    assert long_short["top_trader_position_ratio"].tolist() == [2.086]


def test_rest_top_trader_rows_keep_the_exchange_stamp_and_lack_the_other_ratios() -> None:
    rows: list[dict[str, object]] = [
        {
            "symbol": "BTCUSDT",
            "longAccount": "0.6759",
            "longShortRatio": "2.0850",
            "shortAccount": "0.3241",
            "timestamp": NOVEMBER_7_2026 + 2 * FIVE_MINUTES,
        }
    ]

    parsed = parse_rest_top_trader_position_ratio(rows)

    assert list(parsed.columns) == LONG_SHORT_COLUMNS
    assert parsed["long_short_time"].tolist() == [NOVEMBER_7_2026 + 2 * FIVE_MINUTES]
    assert parsed["top_trader_position_ratio"].tolist() == [2.085]
    assert parsed[["account_ratio", "taker_volume_ratio"]].isna().all().all()


def test_write_splits_by_cutoff_and_the_research_loader_never_sees_final_test(
    tmp_path: Path,
) -> None:
    times = [FEBRUARY_2024 - FIVE_MINUTES, FEBRUARY_2024, FEBRUARY_2024 + FIVE_MINUTES]
    frame = pd.DataFrame(
        {
            "long_short_time": pd.Series(times, dtype="int64"),
            "top_trader_position_ratio": [1.5, 1.6, 1.7],
            "account_ratio": [2.0, 2.1, 2.2],
            "taker_volume_ratio": [0.9, 1.0, 1.1],
        }
    )
    write_long_short(frame, tmp_path, "BTCUSDT", CUTOFF)

    assert (tmp_path / "final-test/long_short/BTCUSDT.parquet").exists()
    assert load_research_long_short(tmp_path, "BTCUSDT")["long_short_time"].tolist() == [times[0]]
    assert read_stored_long_short(tmp_path, "BTCUSDT")["long_short_time"].tolist() == times
    with pytest.raises(ValueError, match="final-test"):
        load_research_long_short(tmp_path / "final-test", "BTCUSDT")
    with pytest.raises(ValueError, match="invalid symbol"):
        load_research_long_short(tmp_path, "../final-test/long_short/BTCUSDT")


def test_research_loader_raises_when_the_symbol_has_no_long_short_file(tmp_path: Path) -> None:
    with pytest.raises(ResearchDataNotFoundError, match="long/short"):
        load_research_long_short(tmp_path, "BTCUSDT")
