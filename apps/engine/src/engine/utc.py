"""Conversions between epoch milliseconds (parquet, Binance) and aware UTC datetimes."""

from datetime import UTC, datetime


def datetime_from_milliseconds(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, tz=UTC)


def milliseconds_from_datetime(moment: datetime) -> int:
    if moment.tzinfo is None:
        raise ValueError("naive datetime is not allowed; pass a timezone-aware UTC datetime")
    return int(moment.timestamp() * 1000)
