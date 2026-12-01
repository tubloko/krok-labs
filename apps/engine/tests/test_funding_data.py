"""Funding history: archive/REST parsing, area split, incremental update, coverage, loader."""

import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pandas as pd
import pytest

from engine.marketdata import funding as funding_module
from engine.marketdata.funding import (
    funding_coverage,
    parse_funding_zip,
    parse_rest_funding,
    read_stored_funding,
    update_symbol_funding,
    write_funding,
)
from engine.research.loader import ResearchDataNotFoundError, load_research_funding

HOUR = 3_600_000
EIGHT_HOURS = 8 * HOUR
JANUARY_2024 = 1_704_067_200_000
FEBRUARY_2024 = 1_706_745_600_000
MARCH_2024 = 1_709_251_200_000
# February 2024 onward lives in the final-test area.
CUTOFF = date(2024, 2, 1)


def zip_with_csv(csv_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-fundingRate-2024-01.csv", csv_text)
    return buffer.getvalue()


def funding_frame(times: list[int], rates: list[float] | None = None) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "funding_time": pd.Series(times, dtype="int64"),
            "funding_rate": pd.Series(rates or [0.0001] * len(times), dtype="float64"),
        }
    )


@pytest.mark.parametrize("with_header", [True, False])
def test_archive_parses_with_and_without_header(with_header: bool) -> None:
    # The layout data.binance.vision serves (checked against BTCUSDT 2020-01 and 2026-09).
    lines = [f"{JANUARY_2024},8,-0.00012359", f"{JANUARY_2024 + EIGHT_HOURS + 1},8,0.00010000"]
    header = ["calc_time,funding_interval_hours,last_funding_rate"] if with_header else []

    parsed = parse_funding_zip(zip_with_csv("\n".join(header + lines) + "\n"))

    assert list(parsed.columns) == ["funding_time", "funding_rate"]
    assert parsed["funding_time"].tolist() == [JANUARY_2024, JANUARY_2024 + EIGHT_HOURS + 1]
    assert parsed["funding_rate"].tolist() == [-0.00012359, 0.0001]


def test_microsecond_settlement_times_are_converted_to_milliseconds() -> None:
    csv_text = (
        "calc_time,funding_interval_hours,last_funding_rate\n"
        f"{JANUARY_2024 * 1000},8,0.0001\n"
        f"{JANUARY_2024 + EIGHT_HOURS},8,0.0002\n"
    )

    parsed = parse_funding_zip(zip_with_csv(csv_text))

    assert parsed["funding_time"].tolist() == [JANUARY_2024, JANUARY_2024 + EIGHT_HOURS]


def test_rest_rows_are_parsed_ordered_and_deduplicated_keeping_the_last() -> None:
    rows: list[dict[str, object]] = [
        {"symbol": "BTCUSDT", "fundingTime": JANUARY_2024 + EIGHT_HOURS, "fundingRate": "0.0002"},
        {
            "symbol": "BTCUSDT",
            "fundingTime": JANUARY_2024,
            "fundingRate": "0.0001",
            "markPrice": "",
        },
        {"symbol": "BTCUSDT", "fundingTime": JANUARY_2024, "fundingRate": "-0.0003"},
    ]

    parsed = parse_rest_funding(rows)

    assert parsed["funding_time"].tolist() == [JANUARY_2024, JANUARY_2024 + EIGHT_HOURS]
    assert parsed["funding_rate"].tolist() == [-0.0003, 0.0002]


def test_coverage_records_intervals_longer_than_8h_and_ignores_stamp_offsets_and_4h() -> None:
    times = [
        JANUARY_2024,
        JANUARY_2024 + EIGHT_HOURS + 5,
        JANUARY_2024 + 2 * EIGHT_HOURS,
        JANUARY_2024 + 2 * EIGHT_HOURS + 4 * HOUR,
        # 08:00 and 16:00 of the next day never arrived.
        JANUARY_2024 + 5 * EIGHT_HOURS,
    ]

    coverage = funding_coverage("BTCUSDT", funding_frame(times))

    assert coverage.settlement_count == 5
    assert (coverage.first_funding_milliseconds, coverage.last_funding_milliseconds) == (
        times[0],
        times[-1],
    )
    assert [
        (gap.start_milliseconds, gap.end_milliseconds, gap.missing_settlements)
        for gap in coverage.gaps
    ] == [(times[3] + EIGHT_HOURS, times[4], 1)]


def test_write_splits_by_cutoff_and_the_research_loader_never_sees_final_test(
    tmp_path: Path,
) -> None:
    times = [JANUARY_2024, FEBRUARY_2024 - EIGHT_HOURS, FEBRUARY_2024, FEBRUARY_2024 + EIGHT_HOURS]
    write_funding(funding_frame(times), tmp_path, "BTCUSDT", CUTOFF)

    assert (tmp_path / "final-test/funding/BTCUSDT.parquet").exists()
    assert load_research_funding(tmp_path, "BTCUSDT")["funding_time"].tolist() == times[:2]
    later = datetime(2024, 1, 31, tzinfo=UTC)
    assert load_research_funding(tmp_path, "BTCUSDT", start=later)["funding_time"].tolist() == [
        times[1]
    ]
    assert read_stored_funding(tmp_path, "BTCUSDT")["funding_time"].tolist() == times


def test_research_loader_refuses_a_data_dir_inside_final_test(tmp_path: Path) -> None:
    write_funding(funding_frame([FEBRUARY_2024]), tmp_path, "BTCUSDT", CUTOFF)

    with pytest.raises(ValueError, match="final-test"):
        load_research_funding(tmp_path / "final-test", "BTCUSDT")
    with pytest.raises(ValueError, match="invalid symbol"):
        load_research_funding(tmp_path, "../final-test/funding/BTCUSDT")


def test_research_loader_raises_when_the_symbol_has_no_funding_file(tmp_path: Path) -> None:
    with pytest.raises(ResearchDataNotFoundError):
        load_research_funding(tmp_path, "BTCUSDT")


class FakeFundingExchange:
    """Settlements every 8h from mid-December 2023; the archive publishes January only."""

    def __init__(self) -> None:
        self.settlements = [
            JANUARY_2024 - 6 * EIGHT_HOURS + index * EIGHT_HOURS for index in range(150)
        ]
        self.archive_requests: list[tuple[int, int]] = []
        self.rest_requests: list[tuple[int, int]] = []

    def first_settlement(self, client: httpx.Client, symbol: str) -> int:
        return self.settlements[0]

    def monthly_archive(
        self, client: httpx.Client, symbol: str, year: int, month: int
    ) -> bytes | None:
        self.archive_requests.append((year, month))
        if (year, month) != (2024, 1):
            return None
        lines = [
            f"{time},8,0.0001" for time in self.settlements if JANUARY_2024 <= time < FEBRUARY_2024
        ]
        return zip_with_csv(
            "calc_time,funding_interval_hours,last_funding_rate\n" + "\n".join(lines)
        )

    def rest(
        self, client: httpx.Client, symbol: str, start_milliseconds: int, end_milliseconds: int
    ) -> list[dict[str, object]]:
        self.rest_requests.append((start_milliseconds, end_milliseconds))
        return [
            {"fundingTime": time, "fundingRate": "0.0001"}
            for time in self.settlements
            if start_milliseconds <= time < end_milliseconds
        ]


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> FakeFundingExchange:
    fake = FakeFundingExchange()
    monkeypatch.setattr(funding_module, "fetch_first_funding_milliseconds", fake.first_settlement)
    monkeypatch.setattr(funding_module, "fetch_monthly_funding_zip", fake.monthly_archive)
    monkeypatch.setattr(funding_module, "fetch_funding_rates", fake.rest)
    return fake


def run_update(data_dir: Path, now: datetime) -> funding_module.FundingUpdateResult:
    with httpx.Client() as client:
        return update_symbol_funding(client, data_dir, "BTCUSDT", CUTOFF, now)


def test_first_update_takes_archived_months_then_rest_and_a_rerun_only_the_tail(
    tmp_path: Path, exchange: FakeFundingExchange
) -> None:
    february_tenth = datetime(2024, 2, 10, 1, tzinfo=UTC)
    now_milliseconds = int(february_tenth.timestamp() * 1000)

    first = run_update(tmp_path, february_tenth)

    # December is not archived (REST from the first settlement), January is, and the running
    # month is never requested from the archive.
    assert exchange.archive_requests == [(2023, 12), (2024, 1)]
    assert exchange.rest_requests == [
        (exchange.settlements[0], JANUARY_2024),
        (FEBRUARY_2024, now_milliseconds + 1),
    ]
    expected = [time for time in exchange.settlements if time <= now_milliseconds]
    assert read_stored_funding(tmp_path, "BTCUSDT")["funding_time"].tolist() == expected
    assert (first.months_from_archive, first.settlements_added) == (1, len(expected))

    exchange.archive_requests.clear()
    exchange.rest_requests.clear()
    later = datetime(2024, 2, 11, 1, tzinfo=UTC)
    second = run_update(tmp_path, later)

    assert exchange.archive_requests == []
    assert exchange.rest_requests == [(expected[-1] + 1, int(later.timestamp() * 1000) + 1)]
    assert second.settlements_added == 3

    third = run_update(tmp_path, later)

    assert third.settlements_added == 0
    assert third.coverage.gaps == []
