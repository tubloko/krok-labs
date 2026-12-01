"""The metrics stage of data-update: one archive fetch per day feeds both metrics stores.

Each store (open interest, long/short ratios) resumes on its own, at the archive day
after its newest stored row, or at the symbol's earliest archive day when it is empty;
the stage fetches from the earlier of the two, and a fetched day is parsed only into the
stores that do not hold it yet. A store is written every CHECKPOINT_DAYS days it gained,
so a crash loses at most that much of it, and a store that gained nothing is not
rewritten (its file, and with it the research fingerprint, stays as it was). Days the
archive does not publish are logged and skipped, never fatal; the holes they leave in
the 5-minute grid are what coverage records.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
import pandas as pd
import structlog

from engine.marketdata.binance import fetch_daily_metrics_zip, fetch_first_funding_milliseconds
from engine.marketdata.long_short import (
    LONG_SHORT_RESEARCH_AREA,
    finalize_long_short,
    long_short_coverage,
    long_short_from_archive,
    long_short_path,
    read_stored_long_short,
    write_long_short,
)
from engine.marketdata.metrics_archive import (
    METRICS_ARCHIVE_FIRST_DAY,
    MetricsCoverage,
    archive_day,
    read_metrics_archive,
)
from engine.marketdata.open_interest import (
    OPEN_INTEREST_RESEARCH_AREA,
    finalize_open_interest,
    open_interest_coverage,
    open_interest_from_archive,
    open_interest_path,
    read_stored_open_interest,
    write_open_interest,
)
from engine.utc import datetime_from_milliseconds

logger = structlog.get_logger()

CHECKPOINT_DAYS: Final = 30


@dataclass(frozen=True)
class MetricsStoreUpdate:
    days_from_archive: int
    rows_added: int
    coverage: MetricsCoverage


@dataclass(frozen=True)
class MetricsUpdateResult:
    symbol: str
    unpublished_days: list[date]
    open_interest: MetricsStoreUpdate
    long_short: MetricsStoreUpdate


@dataclass(frozen=True)
class _MetricsStore:
    """How the stage reads, cuts, writes and measures one store."""

    name: str
    time_column: str
    research_area: str
    read_stored: Callable[[Path, str], pd.DataFrame]
    from_archive: Callable[[pd.DataFrame], pd.DataFrame]
    finalize: Callable[[pd.DataFrame], pd.DataFrame]
    write: Callable[[pd.DataFrame, Path, str, date], None]
    path: Callable[[Path, str, str], Path]
    coverage: Callable[[str, pd.DataFrame], MetricsCoverage]


OPEN_INTEREST_STORE: Final = _MetricsStore(
    name="open_interest",
    time_column="open_interest_time",
    research_area=OPEN_INTEREST_RESEARCH_AREA,
    read_stored=read_stored_open_interest,
    from_archive=open_interest_from_archive,
    finalize=finalize_open_interest,
    write=write_open_interest,
    path=open_interest_path,
    coverage=open_interest_coverage,
)
LONG_SHORT_STORE: Final = _MetricsStore(
    name="long_short",
    time_column="long_short_time",
    research_area=LONG_SHORT_RESEARCH_AREA,
    read_stored=read_stored_long_short,
    from_archive=long_short_from_archive,
    finalize=finalize_long_short,
    write=write_long_short,
    path=long_short_path,
    coverage=long_short_coverage,
)


@dataclass
class _StoreProgress:
    """One store of one symbol during a run: rows on disk (merged) and not yet (pending)."""

    store: _MetricsStore
    data_dir: Path
    symbol: str
    final_test_cutoff: date
    existing: pd.DataFrame
    first_day: date
    merged: pd.DataFrame = field(init=False)
    pending: list[pd.DataFrame] = field(default_factory=list)
    days_from_archive: int = 0

    def __post_init__(self) -> None:
        self.merged = self.existing

    def add_day(self, archive_rows: pd.DataFrame) -> None:
        self.pending.append(self.store.from_archive(archive_rows))
        self.days_from_archive += 1
        if len(self.pending) >= CHECKPOINT_DAYS:
            self._write()

    def finish(self) -> MetricsStoreUpdate:
        research_path = self.store.path(self.data_dir, self.symbol, self.store.research_area)
        if self.pending or not research_path.exists():
            self._write()
        update = MetricsStoreUpdate(
            days_from_archive=self.days_from_archive,
            rows_added=len(self.merged) - len(self.existing),
            coverage=self.store.coverage(self.symbol, self.merged),
        )
        logger.info(
            f"{self.store.name}_symbol_updated",
            symbol=self.symbol,
            days_from_archive=update.days_from_archive,
            rows_added=update.rows_added,
            row_count=update.coverage.row_count,
            gap_count=len(update.coverage.gaps),
        )
        return update

    def _write(self) -> None:
        self.merged = self.store.finalize(
            pd.concat([self.merged, *self.pending], ignore_index=True)
        )
        self.store.write(self.merged, self.data_dir, self.symbol, self.final_test_cutoff)
        self.pending = []


def update_symbol_metrics(
    client: httpx.Client,
    data_dir: Path,
    symbol: str,
    final_test_cutoff: date,
    now: datetime,
) -> MetricsUpdateResult:
    """Fetch every archive day either store still lacks, up to yesterday (UTC).

    Today's file cannot exist yet, and yesterday's appears some hours into today: an
    unpublished recent day is simply requested again by the next run.
    """
    earliest_day: date | None = None

    def progress_of(store: _MetricsStore) -> _StoreProgress:
        nonlocal earliest_day
        existing = store.read_stored(data_dir, symbol)
        if existing.empty:
            if earliest_day is None:
                earliest_day = _earliest_archive_day(client, symbol)
            first_day = earliest_day
        else:
            first_day = archive_day(int(existing[store.time_column].iloc[-1])) + timedelta(days=1)
        return _StoreProgress(store, data_dir, symbol, final_test_cutoff, existing, first_day)

    open_interest = progress_of(OPEN_INTEREST_STORE)
    long_short = progress_of(LONG_SHORT_STORE)
    last_day = now.astimezone(UTC).date() - timedelta(days=1)

    unpublished_days: list[date] = []
    day = min(open_interest.first_day, long_short.first_day)
    while day <= last_day:
        archive = fetch_daily_metrics_zip(client, symbol, day)
        if archive is None:
            unpublished_days.append(day)
            logger.warning("metrics_day_unpublished", symbol=symbol, day=day.isoformat())
        else:
            archive_rows = read_metrics_archive(archive)
            for progress in (open_interest, long_short):
                if day >= progress.first_day:
                    progress.add_day(archive_rows)
        day += timedelta(days=1)

    return MetricsUpdateResult(
        symbol=symbol,
        unpublished_days=unpublished_days,
        open_interest=open_interest.finish(),
        long_short=long_short.finish(),
    )


def _earliest_archive_day(client: httpx.Client, symbol: str) -> date:
    """The perpetual's first funding day, or the archive's first day if that is later."""
    return max(
        METRICS_ARCHIVE_FIRST_DAY,
        datetime_from_milliseconds(fetch_first_funding_milliseconds(client, symbol)).date(),
    )
