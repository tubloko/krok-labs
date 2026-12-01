from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine.db.models import MarketDataStatus
from engine.marketdata.funding import FUNDING_STATUS_TIMEFRAME, FundingCoverage, FundingGap
from engine.marketdata.integrity import Gap, IntegrityReport
from engine.marketdata.long_short import LONG_SHORT_STATUS_TIMEFRAME
from engine.marketdata.metrics_archive import MetricsCoverage, MetricsGap
from engine.marketdata.open_interest import OPEN_INTEREST_STATUS_TIMEFRAME
from engine.utc import datetime_from_milliseconds


def upsert_market_data_status(
    session: Session, report: IntegrityReport, listed_at: datetime, timeframe: str
) -> None:
    """Insert or replace the status row; the caller owns the transaction."""
    _upsert_status_row(
        session,
        symbol=report.symbol,
        timeframe=timeframe,
        listed_at=listed_at,
        newest_milliseconds=report.last_open_milliseconds,
        gaps=[_serialize_gap(gap) for gap in report.gaps],
    )


def upsert_funding_status(session: Session, coverage: FundingCoverage) -> None:
    """The funding row: listed_at is the first settlement, downloaded_through the newest."""
    if coverage.first_funding_milliseconds is None:
        raise ValueError(f"{coverage.symbol}: no funding stored, nothing to record")
    _upsert_status_row(
        session,
        symbol=coverage.symbol,
        timeframe=FUNDING_STATUS_TIMEFRAME,
        listed_at=datetime_from_milliseconds(coverage.first_funding_milliseconds),
        newest_milliseconds=coverage.last_funding_milliseconds,
        gaps=[_serialize_funding_gap(gap) for gap in coverage.gaps],
    )


def upsert_open_interest_status(session: Session, coverage: MetricsCoverage) -> None:
    """The open-interest row: listed_at is the first stored row, downloaded_through the newest."""
    _upsert_metrics_status(session, coverage, OPEN_INTEREST_STATUS_TIMEFRAME, "open interest")


def upsert_long_short_status(session: Session, coverage: MetricsCoverage) -> None:
    """The long/short-ratio row, following the open-interest convention."""
    _upsert_metrics_status(session, coverage, LONG_SHORT_STATUS_TIMEFRAME, "long/short ratios")


def _upsert_metrics_status(
    session: Session, coverage: MetricsCoverage, timeframe: str, source_name: str
) -> None:
    if coverage.first_milliseconds is None:
        raise ValueError(f"{coverage.symbol}: no {source_name} stored, nothing to record")
    _upsert_status_row(
        session,
        symbol=coverage.symbol,
        timeframe=timeframe,
        listed_at=datetime_from_milliseconds(coverage.first_milliseconds),
        newest_milliseconds=coverage.last_milliseconds,
        gaps=[_serialize_metrics_gap(gap) for gap in coverage.gaps],
    )


def _upsert_status_row(
    session: Session,
    *,
    symbol: str,
    timeframe: str,
    listed_at: datetime,
    newest_milliseconds: int | None,
    gaps: list[dict[str, str | int]],
) -> None:
    downloaded_through = (
        None if newest_milliseconds is None else datetime_from_milliseconds(newest_milliseconds)
    )
    statement = insert(MarketDataStatus).values(
        symbol=symbol,
        timeframe=timeframe,
        listed_at=listed_at,
        downloaded_through=downloaded_through,
        gaps=gaps,
        updated_at=datetime.now(UTC),
    )
    statement = statement.on_conflict_do_update(
        index_elements=[MarketDataStatus.symbol, MarketDataStatus.timeframe],
        set_={
            "listed_at": statement.excluded.listed_at,
            "downloaded_through": statement.excluded.downloaded_through,
            "gaps": statement.excluded.gaps,
            "updated_at": statement.excluded.updated_at,
        },
    )
    session.execute(statement)


def _serialize_gap(gap: Gap) -> dict[str, str | int]:
    return {
        "start": datetime_from_milliseconds(gap.start_milliseconds).isoformat(),
        "end": datetime_from_milliseconds(gap.end_milliseconds).isoformat(),
        "missing_candles": gap.missing_candles,
    }


def _serialize_funding_gap(gap: FundingGap) -> dict[str, str | int]:
    return {
        "start": datetime_from_milliseconds(gap.start_milliseconds).isoformat(),
        "end": datetime_from_milliseconds(gap.end_milliseconds).isoformat(),
        "missing_settlements": gap.missing_settlements,
    }


def _serialize_metrics_gap(gap: MetricsGap) -> dict[str, str | int]:
    return {
        "start": datetime_from_milliseconds(gap.start_milliseconds).isoformat(),
        "end": datetime_from_milliseconds(gap.end_milliseconds).isoformat(),
        "missing_rows": gap.missing_rows,
    }
