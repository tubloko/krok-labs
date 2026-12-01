"""The metrics stage: one archive fetch per day feeds open interest and long/short ratios,
each store resuming on its own after a crash, unpublished days recorded as gaps."""

import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from engine.marketdata import metrics_update as metrics_update_module
from engine.marketdata.long_short import read_stored_long_short
from engine.marketdata.metrics_update import MetricsUpdateResult, update_symbol_metrics
from engine.marketdata.open_interest import read_stored_open_interest

FIVE_MINUTES = 300_000
DAY_MILLISECONDS = 86_400_000
JANUARY_10_2024 = 1_704_844_800_000
CUTOFF = date(2024, 2, 1)
ROWS_PER_DAY = 288

METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,"
    "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
    "count_long_short_ratio,sum_taker_long_short_vol_ratio"
)


def archive_time(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


class FakeMetricsArchive:
    """Daily archives from 2024-01-10 (the perpetual's first funding day); 01-12 never published."""

    def __init__(self, published_through: date) -> None:
        self.published_through = published_through
        self.failing_day: date | None = None
        self.requests: list[date] = []

    def first_funding(self, client: httpx.Client, symbol: str) -> int:
        return JANUARY_10_2024 + 8 * 3_600_000

    def daily_zip(self, client: httpx.Client, symbol: str, day: date) -> bytes | None:
        self.requests.append(day)
        if day == self.failing_day:
            raise RuntimeError("binance request failed after retries")
        if day == date(2024, 1, 12) or day > self.published_through:
            return None
        day_start = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)
        values = "1000.0,40000.0,3.3,2.1,2.9,1.4"
        lines = [
            f"{archive_time(day_start + index * FIVE_MINUTES)},BTCUSDT,{values}"
            for index in range(ROWS_PER_DAY)
        ]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(f"BTCUSDT-metrics-{day}.csv", "\n".join([METRICS_HEADER, *lines]))
        return buffer.getvalue()


@pytest.fixture
def archive(monkeypatch: pytest.MonkeyPatch) -> FakeMetricsArchive:
    fake = FakeMetricsArchive(published_through=date(2024, 1, 14))
    monkeypatch.setattr(
        metrics_update_module, "fetch_first_funding_milliseconds", fake.first_funding
    )
    monkeypatch.setattr(metrics_update_module, "fetch_daily_metrics_zip", fake.daily_zip)
    return fake


def run_update(data_dir: Path, now: datetime) -> MetricsUpdateResult:
    with httpx.Client() as client:
        return update_symbol_metrics(client, data_dir, "BTCUSDT", CUTOFF, now)


def days_from(first: date, count: int) -> list[date]:
    return [first + timedelta(days=offset) for offset in range(count)]


def test_one_fetch_per_day_fills_both_stores_records_the_unpublished_day_and_resumes(
    tmp_path: Path, archive: FakeMetricsArchive
) -> None:
    # 2024-01-15 10:00: yesterday (01-14) is the newest day that can be published.
    first = run_update(tmp_path, datetime(2024, 1, 15, 10, tzinfo=UTC))

    assert archive.requests == days_from(date(2024, 1, 10), 5)
    assert first.unpublished_days == [date(2024, 1, 12)]
    for store in (first.open_interest, first.long_short):
        assert (store.days_from_archive, store.rows_added) == (4, 4 * ROWS_PER_DAY)
        assert [gap.missing_rows for gap in store.coverage.gaps] == [ROWS_PER_DAY]

    archive.requests.clear()
    archive.published_through = date(2024, 1, 15)
    second = run_update(tmp_path, datetime(2024, 1, 16, 10, tzinfo=UTC))

    # Only the new day; the unpublished 01-12 lies before the newest rows and stays a gap.
    assert archive.requests == [date(2024, 1, 15)]
    assert second.open_interest.rows_added == second.long_short.rows_added == ROWS_PER_DAY
    assert second.long_short.coverage.last_milliseconds == JANUARY_10_2024 + 6 * DAY_MILLISECONDS
    assert len(read_stored_open_interest(tmp_path, "BTCUSDT")) == 5 * ROWS_PER_DAY
    assert len(read_stored_long_short(tmp_path, "BTCUSDT")) == 5 * ROWS_PER_DAY


def test_long_short_backfills_from_the_earliest_day_without_rewriting_complete_open_interest(
    tmp_path: Path, archive: FakeMetricsArchive
) -> None:
    now = datetime(2024, 1, 15, 10, tzinfo=UTC)
    run_update(tmp_path, now)
    # As in production when v7 ships: open interest complete, the ratio store not begun.
    for area in ("long_short", "final-test/long_short"):
        (tmp_path / area / "BTCUSDT.parquet").unlink()
    open_interest_file = tmp_path / "open_interest" / "BTCUSDT.parquet"
    open_interest_written = open_interest_file.stat().st_mtime_ns
    archive.requests.clear()

    result = run_update(tmp_path, now)

    assert archive.requests == days_from(date(2024, 1, 10), 5)
    assert (result.long_short.days_from_archive, result.long_short.rows_added) == (
        4,
        4 * ROWS_PER_DAY,
    )
    assert (result.open_interest.days_from_archive, result.open_interest.rows_added) == (0, 0)
    assert result.open_interest.coverage.row_count == 4 * ROWS_PER_DAY
    assert open_interest_file.stat().st_mtime_ns == open_interest_written


def test_a_failed_run_resumes_each_store_from_its_last_checkpoint(
    tmp_path: Path, archive: FakeMetricsArchive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metrics_update_module, "CHECKPOINT_DAYS", 2)
    archive.failing_day = date(2024, 1, 14)
    now = datetime(2024, 1, 15, 10, tzinfo=UTC)

    with pytest.raises(RuntimeError):
        run_update(tmp_path, now)

    # 01-10 and 01-11 were checkpointed; 01-13 was fetched after that and is lost.
    assert len(read_stored_open_interest(tmp_path, "BTCUSDT")) == 2 * ROWS_PER_DAY
    assert len(read_stored_long_short(tmp_path, "BTCUSDT")) == 2 * ROWS_PER_DAY

    archive.failing_day = None
    archive.requests.clear()
    resumed = run_update(tmp_path, now)

    assert archive.requests == days_from(date(2024, 1, 12), 3)
    assert resumed.open_interest.coverage.row_count == 4 * ROWS_PER_DAY
    assert resumed.long_short.coverage.row_count == 4 * ROWS_PER_DAY
