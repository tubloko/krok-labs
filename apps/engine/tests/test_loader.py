from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from engine.marketdata.storage import CANDLE_COLUMNS, month_path, write_month
from engine.research.loader import ResearchDataNotFoundError, load_research_candles
from engine.utc import milliseconds_from_datetime

# March 2024 onward lives in the final-test area.
CUTOFF = date(2024, 3, 1)
JANUARY_FIRST = datetime(2024, 1, 1, tzinfo=UTC)
JANUARY_FIRST_0100 = datetime(2024, 1, 1, 1, tzinfo=UTC)
FEBRUARY_FIRST = datetime(2024, 2, 1, tzinfo=UTC)
FEBRUARY_FIRST_0100 = datetime(2024, 2, 1, 1, tzinfo=UTC)
MARCH_FIRST = datetime(2024, 3, 1, tzinfo=UTC)


def write_hour_month(data_dir: Path, symbol: str, moments: list[datetime]) -> None:
    frame = pd.DataFrame(
        {
            "open_time": pd.Series(
                [milliseconds_from_datetime(moment) for moment in moments], dtype="int64"
            ),
            **{column: 1.0 for column in CANDLE_COLUMNS[1:]},
        }
    )
    first = moments[0]
    write_month(frame, month_path(data_dir, symbol, "1h", first.year, first.month, CUTOFF))


def loaded_open_times(candles: pd.DataFrame) -> list[int]:
    return [int(value) for value in candles["open_time"]]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    # Written out of order to show the loader orders months itself.
    write_hour_month(tmp_path, "BTCUSDT", [MARCH_FIRST])
    write_hour_month(tmp_path, "BTCUSDT", [FEBRUARY_FIRST, FEBRUARY_FIRST_0100])
    write_hour_month(tmp_path, "BTCUSDT", [JANUARY_FIRST, JANUARY_FIRST_0100])
    return tmp_path


def test_reads_all_research_months_in_order_and_never_final_test(data_dir: Path) -> None:
    assert (data_dir / "final-test/candles/BTCUSDT/1h/2024-03.parquet").exists()

    candles = load_research_candles(data_dir, "BTCUSDT", "1h")

    assert loaded_open_times(candles) == [
        milliseconds_from_datetime(moment)
        for moment in (JANUARY_FIRST, JANUARY_FIRST_0100, FEBRUARY_FIRST, FEBRUARY_FIRST_0100)
    ]


def test_symbol_with_only_final_test_data_has_no_research_data(tmp_path: Path) -> None:
    write_hour_month(tmp_path, "ETHUSDT", [MARCH_FIRST])

    with pytest.raises(ResearchDataNotFoundError):
        load_research_candles(tmp_path, "ETHUSDT", "1h")


def test_start_is_inclusive_and_end_is_exclusive(data_dir: Path) -> None:
    candles = load_research_candles(
        data_dir, "BTCUSDT", "1h", start=JANUARY_FIRST_0100, end=FEBRUARY_FIRST_0100
    )

    assert loaded_open_times(candles) == [
        milliseconds_from_datetime(JANUARY_FIRST_0100),
        milliseconds_from_datetime(FEBRUARY_FIRST),
    ]


def test_paths_cannot_be_steered_out_of_the_research_area(data_dir: Path) -> None:
    with pytest.raises(ValueError):
        load_research_candles(data_dir, "../final-test/candles/BTCUSDT", "1h")
    with pytest.raises(ValueError):
        load_research_candles(data_dir / "final-test", "BTCUSDT", "1h")
