"""Download and incremental update of candle history.

A month whose 1m file already holds the month's final minute is immutable and
never fetched again. Any other month (no file yet, the current month, or a month
that ended after its file was last written) is completed from the newest stored
candle onward, so re-running is idempotent and only extends the tail.

Only closed candles are stored: the REST range always ends at the start of the
minute that is still in progress, and aggregated buckets that have not closed
yet are left out until a later run.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pandas as pd
import structlog

from engine.marketdata.aggregate import aggregate_minute_candles
from engine.marketdata.binance import (
    create_client,
    fetch_first_candle_open_milliseconds,
    fetch_klines,
    fetch_monthly_klines_zip,
)
from engine.marketdata.klines import finalize_candles, parse_rest_klines, parse_vision_zip
from engine.marketdata.storage import (
    iterate_months,
    month_path,
    month_start_milliseconds,
    read_month,
    write_month,
)
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE, timeframe_milliseconds
from engine.settings import MarketConfig
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

logger = structlog.get_logger()

MINUTE_TIMEFRAME = "1m"


@dataclass(frozen=True)
class SymbolBackfillResult:
    symbol: str
    listed_milliseconds: int
    months_downloaded: int
    candles_total_added: int


@dataclass(frozen=True)
class MinuteMonthUpdate:
    candles: pd.DataFrame
    candles_added: int
    source: str


def backfill_symbol(
    client: httpx.Client,
    data_dir: Path,
    symbol: str,
    market_config: MarketConfig,
    now: datetime,
) -> SymbolBackfillResult:
    closed_through_milliseconds = _start_of_current_minute_milliseconds(now)
    listed_milliseconds = fetch_first_candle_open_milliseconds(client, symbol)
    listed_date = datetime_from_milliseconds(listed_milliseconds).date()

    months_downloaded = 0
    candles_total_added = 0
    for year, month in iterate_months(listed_date, now.astimezone(UTC).date()):
        minute_path = month_path(
            data_dir, symbol, MINUTE_TIMEFRAME, year, month, market_config.final_test_cutoff
        )
        update = _update_minute_month(
            client,
            minute_path,
            symbol,
            year,
            month,
            listed_milliseconds,
            closed_through_milliseconds,
        )
        if update is not None:
            months_downloaded += 1
            candles_total_added += update.candles_added
            logger.info(
                "minute_month_written",
                symbol=symbol,
                month=f"{year:04d}-{month:02d}",
                source=update.source,
                candles_added=update.candles_added,
            )
        _write_aggregated_months(
            data_dir,
            symbol,
            year,
            month,
            market_config,
            minute_path,
            None if update is None else update.candles,
            closed_through_milliseconds,
        )

    result = SymbolBackfillResult(
        symbol=symbol,
        listed_milliseconds=listed_milliseconds,
        months_downloaded=months_downloaded,
        candles_total_added=candles_total_added,
    )
    logger.info(
        "symbol_backfill_finished",
        symbol=symbol,
        listed_at=datetime_from_milliseconds(listed_milliseconds).isoformat(),
        months_downloaded=months_downloaded,
        candles_added=candles_total_added,
    )
    return result


def backfill_universe(
    data_dir: Path, market_config: MarketConfig, now: datetime
) -> list[SymbolBackfillResult]:
    results: list[SymbolBackfillResult] = []
    with create_client() as client:
        for position, symbol in enumerate(market_config.symbols, start=1):
            logger.info(
                "symbol_backfill_started",
                symbol=symbol,
                position=position,
                total=len(market_config.symbols),
            )
            results.append(backfill_symbol(client, data_dir, symbol, market_config, now))
    return results


def _start_of_current_minute_milliseconds(now: datetime) -> int:
    now_milliseconds = milliseconds_from_datetime(now)
    return now_milliseconds - now_milliseconds % MILLISECONDS_PER_MINUTE


def _next_month_start_milliseconds(year: int, month: int) -> int:
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    return month_start_milliseconds(next_year, next_month)


def _update_minute_month(
    client: httpx.Client,
    path: Path,
    symbol: str,
    year: int,
    month: int,
    listed_milliseconds: int,
    closed_through_milliseconds: int,
) -> MinuteMonthUpdate | None:
    month_start = max(month_start_milliseconds(year, month), listed_milliseconds)
    next_month_start = _next_month_start_milliseconds(year, month)
    fetch_end = min(next_month_start, closed_through_milliseconds)
    existing = read_month(path) if path.exists() else None

    if existing is not None and not existing.empty:
        last_stored_open_time = int(existing["open_time"].iloc[-1])
        # A month whose final minute had no trades never reaches this state and
        # is re-checked each run; that costs one empty REST request.
        if last_stored_open_time == next_month_start - MILLISECONDS_PER_MINUTE:
            return None
        fetched = _fetch_rest_candles(
            client, symbol, last_stored_open_time + MILLISECONDS_PER_MINUTE, fetch_end
        )
        source = "rest"
    else:
        fetched = None
        source = "vision"
        if next_month_start <= closed_through_milliseconds:
            archive = fetch_monthly_klines_zip(client, symbol, year, month)
            if archive is not None:
                fetched = parse_vision_zip(archive)
        if fetched is None:
            fetched = _fetch_rest_candles(client, symbol, month_start, fetch_end)
            source = "rest"

    if fetched is None or fetched.empty:
        return None
    if existing is None:
        merged = fetched
        previous_count = 0
    else:
        merged = finalize_candles(pd.concat([existing, fetched], ignore_index=True))
        previous_count = len(existing)
    candles_added = len(merged) - previous_count
    if candles_added == 0:
        return None
    write_month(merged, path)
    return MinuteMonthUpdate(candles=merged, candles_added=candles_added, source=source)


def _fetch_rest_candles(
    client: httpx.Client, symbol: str, start_milliseconds: int, end_milliseconds: int
) -> pd.DataFrame | None:
    if start_milliseconds >= end_milliseconds:
        return None
    rows = fetch_klines(client, symbol, start_milliseconds, end_milliseconds)
    if not rows:
        return None
    return parse_rest_klines(rows)


def _write_aggregated_months(
    data_dir: Path,
    symbol: str,
    year: int,
    month: int,
    market_config: MarketConfig,
    minute_path: Path,
    rewritten_minute_candles: pd.DataFrame | None,
    closed_through_milliseconds: int,
) -> None:
    minute_candles = rewritten_minute_candles
    for timeframe in market_config.aggregated_timeframes:
        aggregated_path = month_path(
            data_dir, symbol, timeframe, year, month, market_config.final_test_cutoff
        )
        if rewritten_minute_candles is None and aggregated_path.exists():
            continue
        if minute_candles is None:
            if not minute_path.exists():
                return
            minute_candles = read_month(minute_path)
        aggregated = aggregate_minute_candles(minute_candles, timeframe)
        bucket_is_closed = (
            aggregated["open_time"] + timeframe_milliseconds(timeframe)
            <= closed_through_milliseconds
        )
        write_month(aggregated[bucket_is_closed].reset_index(drop=True), aggregated_path)
