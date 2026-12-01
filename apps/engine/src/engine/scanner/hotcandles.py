"""The hot window: recent closed candles in Postgres, built exactly like the parquet history.

Candles reach hot_candles two ways, both through the same aggregation the backtests read:
seeded from the aggregated parquet archive (`bootstrap_hot_candles`), and extended from 1m
REST klines aggregated with `aggregate_minute_candles` (`update_hot_candles`). Only buckets
that have fully closed are ever stored (domain rule 3).

Prices cross from the research frame (float64) into numeric columns via Decimal(str(value)).
str() of a float is the shortest literal that round-trips to the same float, so for a raw
Binance price it is exactly the decimal literal Binance sent ("67123.45000000" -> 67123.45
-> "67123.45"), and for an aggregated value (a summed volume) it is the float itself, no
more and no less. Either way float(stored) gives back the identical float the backtest
saw, which is what makes the scanner's signals equal to the backtest's.
"""

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import httpx
import pandas as pd
import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine.db.models import HotCandle
from engine.marketdata.aggregate import aggregate_minute_candles
from engine.marketdata.binance import fetch_klines
from engine.marketdata.klines import parse_rest_klines
from engine.marketdata.storage import CANDLE_COLUMNS, list_month_paths, read_month
from engine.marketdata.timeframes import MILLISECONDS_PER_MINUTE, timeframe_milliseconds
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

logger = structlog.get_logger()

DEFAULT_LOOKBACK_DAYS: Final = 120
DEFAULT_RETENTION_DAYS: Final = 130
PRICE_COLUMNS: Final = ("open", "high", "low", "close", "volume")
# 7 bound parameters per row; psycopg allows 65535 per statement.
UPSERT_CHUNK_ROWS: Final = 5_000


def bootstrap_hot_candles(
    session: Session,
    data_dir: Path,
    symbols: Iterable[str],
    timeframes: Iterable[str],
    *,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    now: datetime,
) -> int:
    """Seeds the last lookback_days of closed candles from parquet; returns rows written.

    Reads the research AND final-test areas: the scanner is the live side, and the most
    recent months live in final-test. Re-running rewrites the same rows (idempotent).
    """
    window_start_milliseconds = milliseconds_from_datetime(now - timedelta(days=lookback_days))
    closed_through_milliseconds = start_of_current_minute_milliseconds(now)
    rows_written = 0
    for symbol in symbols:
        for timeframe in timeframes:
            candles = _archived_candles(
                data_dir,
                symbol,
                timeframe,
                window_start_milliseconds,
                closed_through_milliseconds,
            )
            rows_written += _upsert_candles(session, symbol, timeframe, candles)
            logger.info(
                "hot_candles_bootstrapped",
                symbol=symbol,
                timeframe=timeframe,
                rows=len(candles),
            )
    return rows_written


def update_hot_candles(
    session: Session,
    client: httpx.Client,
    symbol: str,
    timeframe: str,
    *,
    now: datetime,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> int:
    """Fetches the missing tail from 1m REST klines; returns how many new buckets were added.

    The fetch starts at the newest stored bucket itself, not after it, and rewrites it:
    a bucket built while Binance had not yet published its last minutes heals on the
    next run instead of staying short forever.
    """
    bucket_milliseconds = timeframe_milliseconds(timeframe)
    closed_through_milliseconds = start_of_current_minute_milliseconds(now)
    last_stored_open_time = latest_hot_candle_open_time(session, symbol, timeframe)
    if last_stored_open_time is None:
        window_start = milliseconds_from_datetime(now - timedelta(days=lookback_days))
        fetch_start_milliseconds = window_start - window_start % bucket_milliseconds
        last_stored_milliseconds = None
    else:
        last_stored_milliseconds = milliseconds_from_datetime(last_stored_open_time)
        fetch_start_milliseconds = last_stored_milliseconds
    if fetch_start_milliseconds + bucket_milliseconds > closed_through_milliseconds:
        return 0

    rows = fetch_klines(client, symbol, fetch_start_milliseconds, closed_through_milliseconds)
    if not rows:
        return 0
    buckets = aggregate_minute_candles(parse_rest_klines(rows), timeframe)
    closed_buckets = buckets[
        buckets["open_time"] + bucket_milliseconds <= closed_through_milliseconds
    ]
    _upsert_candles(session, symbol, timeframe, closed_buckets)
    if last_stored_milliseconds is None:
        return len(closed_buckets)
    return int((closed_buckets["open_time"] > last_stored_milliseconds).sum())


def prune_hot_candles(
    session: Session, *, now: datetime, retention_days: int = DEFAULT_RETENTION_DAYS
) -> int:
    cutoff = now - timedelta(days=retention_days)
    result = session.execute(delete(HotCandle).where(HotCandle.open_time < cutoff))
    deleted: int = result.rowcount  # type: ignore[attr-defined]
    return deleted


def hot_candle_frame(
    session: Session,
    symbol: str,
    timeframe: str,
    *,
    bars: int,
    last_open_time: datetime | None = None,
) -> pd.DataFrame:
    """The newest `bars` hot candles (ending at last_open_time when given), oldest first.

    Research-shaped: open_time int64 epoch ms and float64 OHLCV, the frame the spec
    interpreter computes on. float is correct here: signal computation is research
    convention, and float(Decimal(str(x))) == x makes this frame bit-identical to the
    parquet one.
    """
    query = select(HotCandle).where(HotCandle.symbol == symbol, HotCandle.timeframe == timeframe)
    if last_open_time is not None:
        query = query.where(HotCandle.open_time <= last_open_time)
    newest_first = list(session.scalars(query.order_by(HotCandle.open_time.desc()).limit(bars)))
    oldest_first = list(reversed(newest_first))
    frame = pd.DataFrame(
        {
            "open_time": pd.Series(
                [milliseconds_from_datetime(candle.open_time) for candle in oldest_first],
                dtype="int64",
            ),
            **{
                column: pd.Series(
                    [float(getattr(candle, column)) for candle in oldest_first], dtype="float64"
                )
                for column in PRICE_COLUMNS
            },
        }
    )
    return frame[CANDLE_COLUMNS]


def hot_candles_after(
    session: Session, symbol: str, timeframe: str, *, after_open_time: datetime
) -> list[HotCandle]:
    """Stored (hence closed) candles opening strictly after after_open_time, oldest first."""
    return list(
        session.scalars(
            select(HotCandle)
            .where(
                HotCandle.symbol == symbol,
                HotCandle.timeframe == timeframe,
                HotCandle.open_time > after_open_time,
            )
            .order_by(HotCandle.open_time)
        )
    )


def latest_hot_candle_open_time(session: Session, symbol: str, timeframe: str) -> datetime | None:
    latest: datetime | None = session.scalar(
        select(func.max(HotCandle.open_time)).where(
            HotCandle.symbol == symbol, HotCandle.timeframe == timeframe
        )
    )
    return latest


def start_of_current_minute_milliseconds(now: datetime) -> int:
    now_milliseconds = milliseconds_from_datetime(now)
    return now_milliseconds - now_milliseconds % MILLISECONDS_PER_MINUTE


def decimal_from_research_float(value: float) -> Decimal:
    return Decimal(str(float(value)))


def _archived_candles(
    data_dir: Path,
    symbol: str,
    timeframe: str,
    window_start_milliseconds: int,
    closed_through_milliseconds: int,
) -> pd.DataFrame:
    bucket_milliseconds = timeframe_milliseconds(timeframe)
    window_start_month = datetime_from_milliseconds(window_start_milliseconds).strftime("%Y-%m")
    month_paths = [
        path
        for path in list_month_paths(data_dir, symbol, timeframe)
        if path.stem >= window_start_month
    ]
    if not month_paths:
        logger.warning("hot_candles_no_archive", symbol=symbol, timeframe=timeframe)
        return pd.DataFrame(columns=CANDLE_COLUMNS)
    candles = pd.concat([read_month(path) for path in month_paths], ignore_index=True)
    in_window = (candles["open_time"] >= window_start_milliseconds) & (
        candles["open_time"] + bucket_milliseconds <= closed_through_milliseconds
    )
    return candles[in_window].reset_index(drop=True)


def _upsert_candles(session: Session, symbol: str, timeframe: str, candles: pd.DataFrame) -> int:
    rows: list[dict[str, Any]] = [
        {
            "symbol": symbol,
            "timeframe": timeframe,
            "open_time": datetime_from_milliseconds(int(open_time)),
            **{
                column: decimal_from_research_float(value)
                for column, value in zip(PRICE_COLUMNS, prices, strict=True)
            },
        }
        for open_time, *prices in candles[CANDLE_COLUMNS].itertuples(index=False, name=None)
    ]
    for chunk_start in range(0, len(rows), UPSERT_CHUNK_ROWS):
        statement = insert(HotCandle).values(rows[chunk_start : chunk_start + UPSERT_CHUNK_ROWS])
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[HotCandle.symbol, HotCandle.timeframe, HotCandle.open_time],
                set_={column: statement.excluded[column] for column in PRICE_COLUMNS},
            )
        )
    return len(rows)
