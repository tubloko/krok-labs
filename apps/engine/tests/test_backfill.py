import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

import engine.marketdata.backfill as backfill
from engine.marketdata.storage import month_path, read_month
from engine.settings import MarketConfig

MINUTE = 60_000
JANUARY_31_2357 = 1_706_745_420_000  # 2024-01-31 23:57 UTC, the symbol's listing minute
FEBRUARY_FIRST = 1_706_745_600_000  # 2024-02-01 00:00 UTC
MARKET_CONFIG = MarketConfig(
    symbols=["BTCUSDT"],
    aggregated_timeframes=["1h", "4h"],
    final_test_cutoff=date(2024, 2, 1),
    train_end=date(2024, 1, 1),
)


def kline_row(open_time: int) -> list[object]:
    return [open_time, 1.0, 2.0, 0.5, 1.5, 3.0, open_time + MINUTE - 1, 0, 0, 0, 0, 0]


class FakeBinance:
    """Exchange with minutes from listing through 2024-02-01 00:09; January is on Vision."""

    def __init__(self) -> None:
        self.minutes = [JANUARY_31_2357 + i * MINUTE for i in range(13)]
        self.archive_requests: list[tuple[int, int]] = []
        self.rest_requests: list[tuple[int, int]] = []

    def first_candle(self, client: httpx.Client, symbol: str) -> int:
        return self.minutes[0]

    def monthly_archive(
        self, client: httpx.Client, symbol: str, year: int, month: int
    ) -> bytes | None:
        self.archive_requests.append((year, month))
        if (year, month) != (2024, 1):
            return None
        csv_text = "\n".join(
            ",".join(str(value) for value in kline_row(open_time))
            for open_time in self.minutes
            if open_time < FEBRUARY_FIRST
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("BTCUSDT-1m-2024-01.csv", csv_text + "\n")
        return buffer.getvalue()

    def klines(
        self, client: httpx.Client, symbol: str, start_milliseconds: int, end_milliseconds: int
    ) -> list[list[object]]:
        self.rest_requests.append((start_milliseconds, end_milliseconds))
        return [
            kline_row(open_time)
            for open_time in self.minutes
            if start_milliseconds <= open_time < end_milliseconds
        ]


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> FakeBinance:
    fake = FakeBinance()
    monkeypatch.setattr(backfill, "fetch_first_candle_open_milliseconds", fake.first_candle)
    monkeypatch.setattr(backfill, "fetch_monthly_klines_zip", fake.monthly_archive)
    monkeypatch.setattr(backfill, "fetch_klines", fake.klines)
    return fake


def run_backfill(data_dir: Path, now: datetime) -> backfill.SymbolBackfillResult:
    with httpx.Client() as client:
        return backfill.backfill_symbol(client, data_dir, "BTCUSDT", MARKET_CONFIG, now)


def stored_open_times(data_dir: Path, timeframe: str, year: int, month: int) -> list[int]:
    path = month_path(data_dir, "BTCUSDT", timeframe, year, month, MARKET_CONFIG.final_test_cutoff)
    return read_month(path)["open_time"].tolist()


def test_first_run_takes_past_month_from_vision_and_current_month_from_rest(
    tmp_path: Path, exchange: FakeBinance
) -> None:
    result = run_backfill(tmp_path, datetime(2024, 2, 1, 0, 3, 30, tzinfo=UTC))

    assert exchange.archive_requests == [(2024, 1)]
    assert exchange.rest_requests == [(FEBRUARY_FIRST, FEBRUARY_FIRST + 3 * MINUTE)]
    assert stored_open_times(tmp_path, "1m", 2024, 1) == exchange.minutes[:3]
    assert stored_open_times(tmp_path, "1m", 2024, 2) == exchange.minutes[3:6]
    assert (tmp_path / "final-test/candles/BTCUSDT/1m/2024-02.parquet").exists()
    assert stored_open_times(tmp_path, "1h", 2024, 1) == [FEBRUARY_FIRST - 60 * MINUTE]
    assert stored_open_times(tmp_path, "1h", 2024, 2) == [], "the running hour is not closed"
    assert (result.months_downloaded, result.candles_total_added) == (2, 6)


def test_rerun_only_extends_the_current_month_tail(tmp_path: Path, exchange: FakeBinance) -> None:
    run_backfill(tmp_path, datetime(2024, 2, 1, 0, 3, 30, tzinfo=UTC))
    exchange.archive_requests.clear()
    exchange.rest_requests.clear()

    result = run_backfill(tmp_path, datetime(2024, 2, 1, 0, 4, 30, tzinfo=UTC))

    assert exchange.archive_requests == []
    assert exchange.rest_requests == [(FEBRUARY_FIRST + 3 * MINUTE, FEBRUARY_FIRST + 4 * MINUTE)]
    assert stored_open_times(tmp_path, "1m", 2024, 1) == exchange.minutes[:3]
    assert stored_open_times(tmp_path, "1m", 2024, 2) == exchange.minutes[3:7]
    assert (result.months_downloaded, result.candles_total_added) == (1, 1)
