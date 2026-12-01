"""Forward metrics: depth summary arithmetic by hand, then capture against the scratch DB."""

from datetime import UTC, datetime
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import ForwardMetric
from engine.marketdata.forward_metrics import (
    DepthSummary,
    capture_forward_metrics,
    parse_order_book,
    summarize_order_book,
)

# mid = (99.9 + 100.1) / 2 = 100; bands: 0.5% -> [99.5, 100.5], 1% -> [99, 101], 2% -> [98, 102].
BIDS = [["99.90", "2"], ["99.50", "1"], ["98.50", "4"]]
ASKS = [["100.10", "3"], ["100.80", "1"], ["102.50", "2"]]


def test_depth_summary_sums_each_band_by_hand() -> None:
    summary = summarize_order_book(parse_order_book(BIDS, ASKS), level_limit=5000)

    assert summary.mid_price == Decimal("100")
    assert summary.spread_fraction == Decimal("0.002")
    # 99.50 sits exactly on the 0.5% boundary and counts; 98.50 only enters at 2%.
    assert summary.bid_depths == (Decimal("299.3"), Decimal("299.3"), Decimal("693.3"))
    # 102.50 lies beyond even the 2% ceiling.
    assert summary.ask_depths == (Decimal("300.3"), Decimal("401.1"), Decimal("401.1"))


def test_a_band_the_cut_book_does_not_cover_is_unknown_not_partial() -> None:
    # Three levels per side at a limit of three: the bid side may continue past 98.50.
    summary = summarize_order_book(parse_order_book(BIDS, ASKS), level_limit=3)

    assert summary.bid_depths == (Decimal("299.3"), Decimal("299.3"), None)
    assert summary.ask_depths == (Decimal("300.3"), Decimal("401.1"), Decimal("401.1"))


def fixed_depth(mid_price: str) -> DepthSummary:
    one = Decimal("1")
    return DepthSummary(Decimal(mid_price), Decimal("0.001"), (one, one, one), (one, one, one))


def rows_for(session: Session, symbols: list[str]) -> list[tuple[str, datetime, Decimal]]:
    return [
        (row.symbol, row.captured_at, row.mid_price)
        for row in session.scalars(
            select(ForwardMetric)
            .where(ForwardMetric.symbol.in_(symbols))
            .order_by(ForwardMetric.captured_at, ForwardMetric.symbol)
        )
    ]


def test_captures_within_one_hour_write_one_row_set_and_the_next_hour_a_new_one(
    session_factory: sessionmaker[Session],
) -> None:
    symbols = ["IDEMPOTENTAUSDT", "IDEMPOTENTBUSDT"]
    hour = datetime(2026, 11, 7, 10, tzinfo=UTC)
    next_hour = datetime(2026, 11, 7, 11, tzinfo=UTC)

    def capture(now: datetime, mid_price: str) -> int:
        with session_factory.begin() as session, httpx.Client() as client:
            return capture_forward_metrics(
                session,
                client,
                symbols,
                now=now,
                open_interest_fetcher=lambda client, symbol: Decimal("5"),
                depth_fetcher=lambda client, symbol: fixed_depth(mid_price),
            )

    written = [
        capture(datetime(2026, 11, 7, 10, 1, 4, tzinfo=UTC), "100"),
        capture(datetime(2026, 11, 7, 10, 47, 30, tzinfo=UTC), "200"),
        capture(datetime(2026, 11, 7, 11, 1, 2, tzinfo=UTC), "300"),
    ]

    assert written == [2, 0, 2]
    with session_factory.begin() as session:
        assert rows_for(session, symbols) == [
            ("IDEMPOTENTAUSDT", hour, Decimal("100")),
            ("IDEMPOTENTBUSDT", hour, Decimal("100")),
            ("IDEMPOTENTAUSDT", next_hour, Decimal("300")),
            ("IDEMPOTENTBUSDT", next_hour, Decimal("300")),
        ]


def test_unreachable_futures_keep_the_depth_and_a_failed_symbol_skips_only_itself(
    session_factory: sessionmaker[Session],
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "fapi.binance.com":
            return httpx.Response(451, json={"msg": "restricted location"})
        if request.url.params["symbol"] == "PARTIALBROKENUSDT":
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
        return httpx.Response(200, json={"lastUpdateId": 1, "bids": BIDS, "asks": ASKS})

    now = datetime(2026, 11, 7, 12, 1, 5, tzinfo=UTC)
    with (
        session_factory.begin() as session,
        httpx.Client(transport=httpx.MockTransport(handle)) as client,
    ):
        written = capture_forward_metrics(
            session, client, ["PARTIALBROKENUSDT", "PARTIALOKUSDT"], now=now
        )

    assert written == 1
    with session_factory.begin() as session:
        (row,) = session.scalars(select(ForwardMetric).where(ForwardMetric.symbol.like("PARTIAL%")))
        assert (row.symbol, row.captured_at, row.open_interest) == (
            "PARTIALOKUSDT", datetime(2026, 11, 7, 12, tzinfo=UTC), None,
        )  # fmt: skip
        assert (row.mid_price, row.bid_depth_1, row.ask_depth_1) == (
            Decimal("100"), Decimal("299.3"), Decimal("401.1"),
        )  # fmt: skip
