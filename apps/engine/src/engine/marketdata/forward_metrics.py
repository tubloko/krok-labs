"""Forward-only log of open interest and order-book depth, one row per symbol per hour.

Binance keeps only 30 days of open-interest history and none of order-book depth, so
neither can be bought or backfilled later. Recording them from today on builds research
data that will exist nowhere else in a few months (raw material for a future block
vocabulary). It is a best-effort log: hours go missing whenever the machine sleeps or an
API is down, and every analysis of this table must tolerate holes. Nothing here may ever
break the scanner pass that drives it.

Open interest is the number of USDT-M perpetual contracts outstanding (base units). The
futures API can be geo-restricted, so its failure leaves open_interest null while the
spot depth metrics are still captured.

Depth is the USDT value (price x quantity) of resting spot orders within 0.5% / 1% / 2%
of the mid price on each side. Even 5000 levels do not always reach 2% (BTCUSDT reaches
~1.3%), so a band the fetched side does not cover is stored as null, never as a partial
sum that would read as thin liquidity.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine.db.models import ForwardMetric
from engine.marketdata.binance import fetch_open_interest_contracts, fetch_order_book
from engine.marketdata.timeframes import timeframe_milliseconds
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

logger = structlog.get_logger()

# The API maximum (request weight 250): 500 levels reach only ~0.1% on BTCUSDT.
# Full depth is fetched only for the deep-book majors; everyone else uses 1000 levels
# (weight 50), because 24 symbols at weight 250 would consume the entire 6000/min IP
# budget in one pass and risk a 429/418 ban. Mid-cap books are thinner, so 1000 levels
# usually reach the 2% band anyway; where they do not, the band is NULL as usual.
ORDER_BOOK_LEVEL_LIMIT: Final = 5000
REDUCED_ORDER_BOOK_LEVEL_LIMIT: Final = 1000
FULL_DEPTH_SYMBOLS: Final = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
DEPTH_BANDS: Final = (Decimal("0.005"), Decimal("0.01"), Decimal("0.02"))
CAPTURE_TIMEFRAME: Final = "1h"
COVERAGE_WINDOW_HOURS: Final = 7 * 24

# RuntimeError: the Binance client gave up after its transient-error retries. KeyError,
# ValueError, ArithmeticError (decimal.InvalidOperation): a payload not shaped as expected.
FETCH_ERRORS: Final = (httpx.HTTPError, RuntimeError, KeyError, ValueError, ArithmeticError)


@dataclass(frozen=True)
class OrderBookLevel:
    price: Decimal
    quantity: Decimal


@dataclass(frozen=True)
class OrderBook:
    """Bids best (highest) first, asks best (lowest) first, as Binance returns them."""

    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]


@dataclass(frozen=True)
class DepthSummary:
    mid_price: Decimal
    spread_fraction: Decimal
    # USDT value within each of DEPTH_BANDS, in that order; None where the book fell short.
    bid_depths: tuple[Decimal | None, ...]
    ask_depths: tuple[Decimal | None, ...]


@dataclass(frozen=True)
class ForwardMetricsCoverage:
    symbol: str
    row_count: int
    first_captured_at: datetime | None
    last_captured_at: datetime | None
    # Captured hours among the COVERAGE_WINDOW_HOURS ending with the current hour.
    recent_hours_captured: int

    @property
    def recent_coverage_percent(self) -> Decimal:
        return (Decimal(100) * self.recent_hours_captured / COVERAGE_WINDOW_HOURS).quantize(
            Decimal("0.1")
        )


OpenInterestFetcher = Callable[[httpx.Client, str], Decimal | None]
DepthFetcher = Callable[[httpx.Client, str], DepthSummary]


def parse_order_book(bids: list[list[str]], asks: list[list[str]]) -> OrderBook:
    return OrderBook(
        bids=tuple(OrderBookLevel(Decimal(price), Decimal(quantity)) for price, quantity in bids),
        asks=tuple(OrderBookLevel(Decimal(price), Decimal(quantity)) for price, quantity in asks),
    )


def summarize_order_book(book: OrderBook, *, level_limit: int) -> DepthSummary:
    """Mid, spread and band depths; a side shorter than level_limit is the whole side."""
    if not book.bids or not book.asks:
        raise ValueError("order book has an empty side; no mid price")
    best_bid = book.bids[0].price
    best_ask = book.asks[0].price
    mid_price = (best_bid + best_ask) / 2
    return DepthSummary(
        mid_price=mid_price,
        spread_fraction=(best_ask - best_bid) / mid_price,
        bid_depths=tuple(
            _band_value(book.bids, mid_price * (1 - band), is_bid=True, level_limit=level_limit)
            for band in DEPTH_BANDS
        ),
        ask_depths=tuple(
            _band_value(book.asks, mid_price * (1 + band), is_bid=False, level_limit=level_limit)
            for band in DEPTH_BANDS
        ),
    )


def _band_value(
    levels: tuple[OrderBookLevel, ...], boundary: Decimal, *, is_bid: bool, level_limit: int
) -> Decimal | None:
    """USDT value of the levels between the best price and boundary, inclusive.

    None when the side was cut at level_limit while still inside the band: whatever lies
    beyond the cut is unknown, so the sum would be partial.
    """

    def within(price: Decimal) -> bool:
        return price >= boundary if is_bid else price <= boundary

    if len(levels) >= level_limit and within(levels[-1].price):
        return None
    return sum(
        (level.price * level.quantity for level in levels if within(level.price)), Decimal(0)
    )


def fetch_open_interest(client: httpx.Client, symbol: str) -> Decimal | None:
    try:
        return fetch_open_interest_contracts(client, symbol)
    except FETCH_ERRORS as error:
        logger.warning(
            "forward_metrics_open_interest_unavailable",
            symbol=symbol,
            error=f"{type(error).__name__}: {error}",
        )
        return None


def fetch_depth_summary(client: httpx.Client, symbol: str) -> DepthSummary:
    level_limit = (
        ORDER_BOOK_LEVEL_LIMIT if symbol in FULL_DEPTH_SYMBOLS else REDUCED_ORDER_BOOK_LEVEL_LIMIT
    )
    bids, asks = fetch_order_book(client, symbol, level_limit)
    return summarize_order_book(parse_order_book(bids, asks), level_limit=level_limit)


def capture_hour(now: datetime) -> datetime:
    milliseconds = milliseconds_from_datetime(now)
    return datetime_from_milliseconds(
        milliseconds - milliseconds % timeframe_milliseconds(CAPTURE_TIMEFRAME)
    )


def capture_forward_metrics(
    session: Session,
    client: httpx.Client,
    symbols: Sequence[str],
    *,
    now: datetime,
    open_interest_fetcher: OpenInterestFetcher = fetch_open_interest,
    depth_fetcher: DepthFetcher = fetch_depth_summary,
) -> int:
    """One row per symbol stamped with the current UTC hour; returns rows newly written.

    A symbol whose depth cannot be fetched is skipped (logged); the others continue. A rerun
    within the same hour writes nothing: the first observation of the hour stands.
    """
    captured_at = capture_hour(now)
    written = 0
    for symbol in symbols:
        try:
            depth = depth_fetcher(client, symbol)
        except FETCH_ERRORS as error:
            logger.warning(
                "forward_metrics_depth_unavailable",
                symbol=symbol,
                error=f"{type(error).__name__}: {error}",
            )
            continue
        open_interest = open_interest_fetcher(client, symbol)
        bid_depth_05, bid_depth_1, bid_depth_2 = depth.bid_depths
        ask_depth_05, ask_depth_1, ask_depth_2 = depth.ask_depths
        inserted_symbol = session.execute(
            insert(ForwardMetric)
            .values(
                symbol=symbol,
                captured_at=captured_at,
                open_interest=open_interest,
                mid_price=depth.mid_price,
                spread_fraction=depth.spread_fraction,
                bid_depth_05=bid_depth_05,
                ask_depth_05=ask_depth_05,
                bid_depth_1=bid_depth_1,
                ask_depth_1=ask_depth_1,
                bid_depth_2=bid_depth_2,
                ask_depth_2=ask_depth_2,
            )
            .on_conflict_do_nothing(index_elements=["symbol", "captured_at"])
            .returning(ForwardMetric.symbol)
        ).scalar_one_or_none()
        if inserted_symbol is not None:
            written += 1
    logger.info(
        "forward_metrics_captured",
        captured_at=captured_at.isoformat(),
        symbols=len(symbols),
        rows_written=written,
    )
    return written


def forward_metrics_coverage(
    session: Session, symbols: Sequence[str], *, now: datetime
) -> list[ForwardMetricsCoverage]:
    window_start = capture_hour(now) - timedelta(hours=COVERAGE_WINDOW_HOURS - 1)
    rows = session.execute(
        select(
            ForwardMetric.symbol,
            func.count(),
            func.min(ForwardMetric.captured_at),
            func.max(ForwardMetric.captured_at),
            func.count().filter(ForwardMetric.captured_at >= window_start),
        ).group_by(ForwardMetric.symbol)
    ).all()
    by_symbol = {
        symbol: ForwardMetricsCoverage(symbol, count, first, last, recent)
        for symbol, count, first, last, recent in rows
    }
    logged_symbols = list(symbols) + sorted(set(by_symbol) - set(symbols))
    return [
        by_symbol.get(symbol, ForwardMetricsCoverage(symbol, 0, None, None, 0))
        for symbol in logged_symbols
    ]
