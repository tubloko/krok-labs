from datetime import date
from pathlib import Path

from engine.marketdata.storage import is_final_test_month, iterate_months, month_path

CUTOFF = date(2026, 5, 1)


def test_months_before_cutoff_are_research_and_from_cutoff_are_final_test() -> None:
    assert not is_final_test_month(2026, 4, CUTOFF)
    assert is_final_test_month(2026, 5, CUTOFF)


def test_month_path_routes_by_cutoff() -> None:
    data_dir = Path("data")

    assert month_path(data_dir, "BTCUSDT", "1m", 2026, 4, CUTOFF) == Path(
        "data/candles/BTCUSDT/1m/2026-04.parquet"
    )
    assert month_path(data_dir, "BTCUSDT", "1h", 2026, 5, CUTOFF) == Path(
        "data/final-test/candles/BTCUSDT/1h/2026-05.parquet"
    )


def test_iterate_months_crosses_year_boundary_inclusively() -> None:
    assert iterate_months(date(2023, 11, 15), date(2024, 2, 1)) == [
        (2023, 11),
        (2023, 12),
        (2024, 1),
        (2024, 2),
    ]
