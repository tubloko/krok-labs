"""Scanner building blocks: history sizing, the hot window, signal drafts, position exits.

Database tests use the scratch krok_test database (tests/conftest.py) and skip without
Postgres. Binance is replaced by an httpx.MockTransport serving hand-written 1m klines,
so the real REST pagination code runs without network.
"""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs

from engine.db.models import AuditEvent, Fill, HotCandle, Order, Position, Signal, Strategy
from engine.db.research import add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.marketdata.aggregate import aggregate_minute_candles
from engine.marketdata.klines import parse_rest_klines
from engine.scanner.evaluate import scan_strategy
from engine.scanner.hotcandles import update_hot_candles
from engine.scanner.run import (
    binance_current_candle_open,
    binance_minute_range,
    manage_open_positions,
    mark_strategy_scanned,
    record_missed_signals,
)
from engine.strategyspec.history import (
    MAXIMUM_HISTORY_BARS,
    MINIMUM_HISTORY_BARS,
    required_history_bars,
)
from engine.strategyspec.interpreter import (
    FundingRequiredError,
    LongShortRequiredError,
    OpenInterestRequiredError,
)
from engine.strategyspec.spec import (
    ConditionGroup,
    MovingAverageCondition,
    RsiCondition,
    StrategySpec,
)
from engine.trading.paper import (
    CandlePrices,
    EntrySkipped,
    MarkPriceLookup,
    close_position,
    confirm_signal,
    create_signal,
    open_paper_account,
    paper_account,
)
from engine.utc import milliseconds_from_datetime

ONE_MINUTE = timedelta(minutes=1)
ONE_HOUR = timedelta(hours=1)
FOUR_HOURS = timedelta(hours=4)
PAPER_EQUITY = Decimal("200")

MinuteKline = tuple[str, str, str, str, str]


def spec_with(**fields: object) -> StrategySpec:
    base: dict[str, object] = {
        "name": "scanner test",
        "symbols": ["BTCUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": 6,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 0.5,
    }
    return StrategySpec.model_validate({**base, **fields})


def entry_of(*conditions: dict[str, object]) -> dict[str, object]:
    return {"all": list(conditions)}


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            entry_of(
                {"block": "rsi", "period": 40, "operator": "<=", "threshold": 30.0},
                {"block": "moving_average", "window_candles": 150, "relation": "close_above"},
            ),
            400,
        ),
        (
            entry_of(
                {"block": "rsi", "period": 14, "operator": "<=", "threshold": 30.0},
                {"block": "moving_average", "window_candles": 250, "relation": "close_above"},
            ),
            500,
        ),
        (
            entry_of(
                {
                    "block": "price_change",
                    "lookback_candles": 6,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                },
                {"block": "candle_position", "operator": ">=", "threshold_fraction": 0.5},
            ),
            MINIMUM_HISTORY_BARS,
        ),
        (
            entry_of(
                {
                    "block": "relative_change_vs_btc",
                    "lookback_candles": 180,
                    "operator": "<=",
                    "threshold_fraction": 0.0,
                },
                {
                    "block": "average_range_fraction",
                    "window_candles": 100,
                    "operator": ">=",
                    "threshold_fraction": 0.02,
                },
            ),
            360,
        ),
        (
            entry_of(
                {
                    "block": "relative_change_vs_btc",
                    "lookback_candles": 24,
                    "operator": "<=",
                    "threshold_fraction": 0.0,
                },
                {
                    "block": "average_range_fraction",
                    "window_candles": 400,
                    "operator": ">=",
                    "threshold_fraction": 0.02,
                },
            ),
            800,
        ),
        (
            entry_of(
                {"block": "hour_of_day", "start_hour": 22, "end_hour": 3},
                {"block": "day_of_week", "days": [0, 4]},
                {"block": "round_level_distance", "operator": "<=", "threshold_fraction": 0.01},
            ),
            MINIMUM_HISTORY_BARS,
        ),
        (
            entry_of(
                {
                    "block": "funding_rate_average",
                    "settlement_count": 90,
                    "operator": ">=",
                    "threshold_fraction": 0.0,
                },
                {"block": "funding_rate_level", "operator": "<=", "threshold_fraction": 0.0},
            ),
            MINIMUM_HISTORY_BARS,
        ),
        (
            entry_of(
                {"block": "consecutive_bars", "direction": "down", "minimum_count": 10},
                {
                    "block": "range_position",
                    "window_candles": 400,
                    "operator": "<=",
                    "threshold_fraction": 0.2,
                },
            ),
            800,
        ),
        (
            entry_of(
                {
                    "block": "bars_since_high",
                    "window_candles": 450,
                    "operator": ">=",
                    "threshold_bars": 100,
                },
                {"block": "consecutive_bars", "direction": "up", "minimum_count": 3},
            ),
            900,
        ),
        (
            entry_of({"block": "consecutive_bars", "direction": "up", "minimum_count": 10}),
            MINIMUM_HISTORY_BARS,
        ),
        (
            entry_of(
                {
                    "block": "open_interest_change",
                    "lookback_candles": 120,
                    "operator": ">=",
                    "threshold_fraction": 0.0,
                },
                {
                    "block": "open_interest_ratio",
                    "window_candles": 100,
                    "operator": ">=",
                    "threshold_ratio": 1.1,
                },
            ),
            MINIMUM_HISTORY_BARS,
        ),
        (
            entry_of(
                {
                    "block": "open_interest_ratio",
                    "window_candles": 120,
                    "operator": ">=",
                    "threshold_ratio": 1.1,
                },
                {"block": "moving_average", "window_candles": 160, "relation": "close_above"},
            ),
            320,
        ),
        (
            entry_of(
                {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 2.0},
                {
                    "block": "top_trader_ratio_change",
                    "lookback_candles": 120,
                    "operator": "<=",
                    "threshold_fraction": -0.1,
                },
            ),
            MINIMUM_HISTORY_BARS,
        ),
    ],
    ids=[
        "rsi-times-ten-dominates",
        "long-window-times-two-dominates",
        "floor",
        "relative-change-lookback-times-two",
        "average-range-window-times-two",
        "calendar-and-round-level-floor",
        "funding-consumes-no-candle-history",
        "range-position-window-times-two",
        "bars-since-high-window-times-two",
        "consecutive-bars-floor",
        "open-interest-under-the-floor",
        "moving-average-beats-open-interest-window",
        "long-short-under-the-floor",
    ],
)
def test_required_history_bars(entry: dict[str, object], expected: int) -> None:
    assert required_history_bars(spec_with(entry=entry)) == expected


def test_required_history_bars_is_capped() -> None:
    # Outside today's vocabulary ranges on purpose: the cap guards a future widening.
    oversized = spec_with().model_copy(
        update={
            "entry": ConditionGroup.model_construct(
                all=[
                    RsiCondition.model_construct(
                        block="rsi", period=500, operator="<=", threshold=30
                    ),
                    MovingAverageCondition.model_construct(
                        block="moving_average", window_candles=50, relation="close_above"
                    ),
                ]
            )
        }
    )
    assert required_history_bars(oversized) == MAXIMUM_HISTORY_BARS


def kline_row(open_time: datetime, prices: MinuteKline) -> list[object]:
    open_milliseconds = milliseconds_from_datetime(open_time)
    open_, high, low, close, volume = prices
    return [
        open_milliseconds, open_, high, low, close, volume,
        open_milliseconds + 59_999, "0", 1, "0", "0", "0",
    ]  # fmt: skip


def fake_binance(minutes: Mapping[datetime, MinuteKline]) -> httpx.Client:
    """Serves /klines like Binance: [startTime, endTime] inclusive, at most `limit` rows."""
    rows = sorted(kline_row(open_time, prices) for open_time, prices in minutes.items())

    def handle(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["startTime"])
        end = int(request.url.params["endTime"])
        limit = int(request.url.params["limit"])
        page = [row for row in rows if start <= int(str(row[0])) <= end][:limit]
        return httpx.Response(200, json=page)

    return httpx.Client(transport=httpx.MockTransport(handle))


def hour_of_minutes(hour_open: datetime, last_close: str) -> dict[datetime, MinuteKline]:
    """60 minutes at 100.1 with a 101.5 high and 99.25 low; volumes alternate 0.1 / 0.2."""
    minutes: dict[datetime, MinuteKline] = {}
    for index in range(60):
        close = last_close if index == 59 else "100.10000000"
        volume = "0.10000000" if index % 2 == 0 else "0.20000000"
        minutes[hour_open + index * ONE_MINUTE] = (
            "100.10000000", "101.50000000", "99.25000000", close, volume,
        )  # fmt: skip
    return minutes


def stored_hot_candles(session: Session, symbol: str, timeframe: str) -> list[HotCandle]:
    return list(
        session.scalars(
            select(HotCandle)
            .where(HotCandle.symbol == symbol, HotCandle.timeframe == timeframe)
            .order_by(HotCandle.open_time)
        )
    )


UPDATE_SYMBOL = "LINKUSDT"
FIRST_HOUR = datetime(2026, 11, 5, 1, tzinfo=UTC)


def test_update_stores_only_closed_buckets_incrementally_with_exact_decimals(
    session_factory: sessionmaker[Session],
) -> None:
    minutes = {
        **hour_of_minutes(FIRST_HOUR, "100.20000000"),
        **hour_of_minutes(FIRST_HOUR + ONE_HOUR, "100.30000000"),
        **hour_of_minutes(FIRST_HOUR + 2 * ONE_HOUR, "100.40000000"),
    }
    with session_factory.begin() as session:
        session.add(
            HotCandle(
                symbol=UPDATE_SYMBOL, timeframe="1h", open_time=FIRST_HOUR,
                open=Decimal("1"), high=Decimal("1"), low=Decimal("1"), close=Decimal("1"),
                volume=Decimal("1"),
            )
        )  # fmt: skip

    # 03:30:20: the 01:00 and 02:00 buckets have closed, 03:00 is still forming.
    with fake_binance(minutes) as client, session_factory.begin() as session:
        added = update_hot_candles(
            session, client, UPDATE_SYMBOL, "1h", now=FIRST_HOUR + timedelta(hours=2, minutes=30)
        )
    assert added == 1
    with session_factory.begin() as session:
        stored = stored_hot_candles(session, UPDATE_SYMBOL, "1h")
        assert [candle.open_time for candle in stored] == [FIRST_HOUR, FIRST_HOUR + ONE_HOUR]
        # The newest stored bucket is re-fetched and rewritten, so a short one heals.
        first, second = stored
        assert (first.open, first.high, first.low, first.close) == (
            Decimal("100.1"), Decimal("101.5"), Decimal("99.25"), Decimal("100.2"),
        )  # fmt: skip
        assert second.close == Decimal("100.3")
        reference = aggregate_minute_candles(
            parse_rest_klines([kline_row(time, prices) for time, prices in minutes.items()]),
            "1h",
        )
        reference_volume = float(reference["volume"].iloc[1])
        assert second.volume == Decimal(str(reference_volume))
        assert float(second.volume) == reference_volume

    with fake_binance(minutes) as client, session_factory.begin() as session:
        added = update_hot_candles(
            session, client, UPDATE_SYMBOL, "1h", now=FIRST_HOUR + timedelta(hours=3, seconds=30)
        )
    assert added == 1
    with session_factory.begin() as session:
        stored = stored_hot_candles(session, UPDATE_SYMBOL, "1h")
        assert [candle.open_time for candle in stored] == [
            FIRST_HOUR, FIRST_HOUR + ONE_HOUR, FIRST_HOUR + 2 * ONE_HOUR,
        ]  # fmt: skip
        assert stored[-1].close == Decimal("100.4")


def live_strategy(
    session: Session, spec: StrategySpec, *, starting_cash: Decimal = PAPER_EQUITY
) -> Strategy:
    hypothesis = create_hypothesis(
        session, source="human", title=spec.name, rationale="scanner test", success_criteria={}
    )
    strategy = add_strategy(session, hypothesis.id, spec.name, spec)
    live = set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
    open_paper_account(
        session, live, starting_cash=starting_cash, now=SCAN_FIRST_OPEN, actor="scanner"
    )
    return live


def marked_at(price: str) -> MarkPriceLookup:
    return lambda symbol: Decimal(price)


def filled(outcome: Position | EntrySkipped) -> Position:
    assert isinstance(outcome, Position), outcome
    return outcome


def add_four_hour_candles(
    session: Session, symbol: str, first_open: datetime, closes: list[str]
) -> None:
    for index, close in enumerate(closes):
        price = Decimal(close)
        session.add(
            HotCandle(
                symbol=symbol, timeframe="4h", open_time=first_open + index * FOUR_HOURS,
                open=price, high=price, low=price, close=price, volume=Decimal("10"),
            )
        )  # fmt: skip


SCAN_SYMBOL = "ETHUSDT"
SCAN_FIRST_OPEN = datetime(2026, 9, 1, tzinfo=UTC)


def test_scan_drafts_a_signal_once_then_stays_quiet_while_pending_or_held(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="scan economy", symbols=[SCAN_SYMBOL], take_profit_fraction=0.06)
    bars = required_history_bars(spec)
    # Flat at 2000, then the newest bar drops 10% below the close six bars earlier.
    closes = ["2000"] * (bars - 1) + ["1800"]
    last_open = SCAN_FIRST_OPEN + (bars - 1) * FOUR_HOURS
    now = last_open + FOUR_HOURS + timedelta(minutes=1)
    with session_factory.begin() as session:
        add_four_hour_candles(session, SCAN_SYMBOL, SCAN_FIRST_OPEN, closes)
        strategy_id = live_strategy(session, spec).id

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        (draft,) = scan_strategy(session, strategy, now=now)
        assert draft.signal_candle_open_time == last_open
        assert draft.reference_price == Decimal("1800")
        assert draft.stop_price == Decimal("1746.00")
        assert draft.take_profit_price == Decimal("1908.00")
        # 0.5 of the account's 200 buys at the expected fill 1800 * 1.0005 = 1800.9, entry
        # fee included: 100 / 1.001 / 1800.9 = 0.055472319... rounded down to 1e-8.
        assert draft.proposed_quantity == Decimal("0.05547231")
        assert draft.proposed_notional == Decimal("0.05547231") * Decimal("1800.9")
        assert draft.expires_at == last_open + 2 * FOUR_HOURS
        # A scan an entire timeframe late must not act on that bar any more.
        assert scan_strategy(session, strategy, now=now + FOUR_HOURS) == []
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=draft.symbol,
            timeframe=draft.timeframe, signal_candle_open_time=draft.signal_candle_open_time,
            reference_price=draft.reference_price, proposed_quantity=draft.proposed_quantity,
            proposed_notional=draft.proposed_notional, stop_price=draft.stop_price,
            take_profit_price=draft.take_profit_price, expires_at=draft.expires_at,
            actor="scanner",
        )  # fmt: skip
        assert signal is not None
        signal_id = signal.id

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        assert scan_strategy(session, strategy, now=now) == []
        filled(
            confirm_signal(
                session, signal_id, market_price=Decimal("1801"), mark_price=marked_at("1801"),
                now=now + ONE_MINUTE, actor="user",
            )
        )  # fmt: skip

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        assert scan_strategy(session, strategy, now=now) == []


FUNDING_SCAN_SYMBOL = "ADAUSDT"
FUNDING_SCAN_FIRST_OPEN = datetime(2026, 7, 1, tzinfo=UTC)


def test_scan_feeds_the_evaluated_symbols_own_funding_to_funding_blocks(
    session_factory: sessionmaker[Session],
) -> None:
    crowded_longs = {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": 0.0005}
    spec = spec_with(
        name="crowded longs", symbols=[FUNDING_SCAN_SYMBOL], entry=entry_of(crowded_longs)
    )
    bars = required_history_bars(spec)
    last_open = FUNDING_SCAN_FIRST_OPEN + (bars - 1) * FOUR_HOURS
    last_close_milliseconds = milliseconds_from_datetime(last_open + FOUR_HOURS)
    now = last_open + FOUR_HOURS + timedelta(minutes=1)
    with session_factory.begin() as session:
        add_four_hour_candles(
            session, FUNDING_SCAN_SYMBOL, FUNDING_SCAN_FIRST_OPEN, ["2000"] * bars
        )
        strategy_id = live_strategy(session, spec).id

    requested_symbols: list[str] = []

    def funding_settled_at_the_last_close(symbol: str) -> pd.DataFrame:
        requested_symbols.append(symbol)
        return pd.DataFrame(
            {"funding_time": [last_close_milliseconds + 2], "funding_rate": [0.0007]}
        )

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        with pytest.raises(FundingRequiredError):
            scan_strategy(session, strategy, now=now)
        (draft,) = scan_strategy(
            session, strategy, now=now, funding_loader=funding_settled_at_the_last_close
        )
        assert draft.signal_candle_open_time == last_open
        assert requested_symbols == [FUNDING_SCAN_SYMBOL]


OPEN_INTEREST_SCAN_SYMBOL = "NEARUSDT"
OPEN_INTEREST_SCAN_FIRST_OPEN = datetime(2026, 7, 1, tzinfo=UTC)


def test_scan_feeds_the_evaluated_symbols_own_open_interest_to_open_interest_blocks(
    session_factory: sessionmaker[Session],
) -> None:
    building_leverage = {
        "block": "open_interest_change",
        "lookback_candles": 1,
        "operator": ">=",
        "threshold_fraction": 0.05,
    }
    spec = spec_with(
        name="building leverage",
        symbols=[OPEN_INTEREST_SCAN_SYMBOL],
        entry=entry_of(building_leverage),
    )
    bars = required_history_bars(spec)
    last_open = OPEN_INTEREST_SCAN_FIRST_OPEN + (bars - 1) * FOUR_HOURS
    last_close_milliseconds = milliseconds_from_datetime(last_open + FOUR_HOURS)
    now = last_open + FOUR_HOURS + timedelta(minutes=1)
    with session_factory.begin() as session:
        add_four_hour_candles(
            session, OPEN_INTEREST_SCAN_SYMBOL, OPEN_INTEREST_SCAN_FIRST_OPEN, ["2000"] * bars
        )
        strategy_id = live_strategy(session, spec).id

    requested_symbols: list[str] = []

    def open_interest_rising_into_the_last_close(symbol: str) -> pd.DataFrame:
        requested_symbols.append(symbol)
        # +10% over the last bar; the row stamped at the close itself is not yet published.
        return pd.DataFrame(
            {
                "open_interest_time": [
                    last_close_milliseconds - 4 * 3_600_000 - 300_000,
                    last_close_milliseconds - 300_000,
                    last_close_milliseconds,
                ],
                "sum_open_interest": [100.0, 110.0, 50.0],
                "sum_open_interest_value": [1e6, 1.1e6, 0.5e6],
            }
        )

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        with pytest.raises(OpenInterestRequiredError):
            scan_strategy(session, strategy, now=now)
        (draft,) = scan_strategy(
            session,
            strategy,
            now=now,
            open_interest_loader=open_interest_rising_into_the_last_close,
        )
        assert draft.signal_candle_open_time == last_open
        assert requested_symbols == [OPEN_INTEREST_SCAN_SYMBOL]


LONG_SHORT_SCAN_SYMBOL = "AVAXUSDT"


def test_scan_feeds_the_evaluated_symbols_own_long_short_ratios_to_long_short_blocks(
    session_factory: sessionmaker[Session],
) -> None:
    top_traders_long = {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 2.0}
    spec = spec_with(
        name="top traders long",
        symbols=[LONG_SHORT_SCAN_SYMBOL],
        entry=entry_of(top_traders_long),
    )
    bars = required_history_bars(spec)
    last_open = OPEN_INTEREST_SCAN_FIRST_OPEN + (bars - 1) * FOUR_HOURS
    last_close_milliseconds = milliseconds_from_datetime(last_open + FOUR_HOURS)
    now = last_open + FOUR_HOURS + timedelta(minutes=1)
    with session_factory.begin() as session:
        add_four_hour_candles(
            session, LONG_SHORT_SCAN_SYMBOL, OPEN_INTEREST_SCAN_FIRST_OPEN, ["30"] * bars
        )
        strategy_id = live_strategy(session, spec).id

    requested_symbols: list[str] = []

    def top_traders_turning_long_at_the_last_close(symbol: str) -> pd.DataFrame:
        requested_symbols.append(symbol)
        # 2.1 published by the last close; the row stamped at the close itself is not yet.
        return pd.DataFrame(
            {
                "long_short_time": [
                    last_close_milliseconds - 4 * 3_600_000 - 300_000,
                    last_close_milliseconds - 300_000,
                    last_close_milliseconds,
                ],
                "top_trader_position_ratio": [1.2, 2.1, 0.9],
                "account_ratio": float("nan"),
                "taker_volume_ratio": float("nan"),
            }
        )

    with session_factory.begin() as session:
        strategy = session.get(Strategy, strategy_id)
        assert strategy is not None
        with pytest.raises(LongShortRequiredError):
            scan_strategy(session, strategy, now=now)
        (draft,) = scan_strategy(
            session,
            strategy,
            now=now,
            long_short_loader=top_traders_turning_long_at_the_last_close,
        )
        assert draft.signal_candle_open_time == last_open
        assert requested_symbols == [LONG_SHORT_SCAN_SYMBOL]


POSITION_SYMBOL = "SOLUSDT"
SIGNAL_CANDLE_OPEN = datetime(2026, 10, 1, tzinfo=UTC)


def test_position_closes_on_the_earliest_exit_candle(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="exit ordering", symbols=[POSITION_SYMBOL])
    entry_candle_open = SIGNAL_CANDLE_OPEN + FOUR_HOURS
    max_holding_until = SIGNAL_CANDLE_OPEN + (spec.max_hold_candles + 1) * FOUR_HOURS
    with session_factory.begin() as session:
        # Exactly what 1 unit costs at the 100.05 fill, entry fee included, at 0.5 of equity.
        strategy = live_strategy(session, spec, starting_cash=Decimal("200.3001"))
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=POSITION_SYMBOL, timeframe="4h",
            signal_candle_open_time=SIGNAL_CANDLE_OPEN, reference_price=Decimal("100"),
            proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
            stop_price=Decimal("97"), take_profit_price=None,
            expires_at=SIGNAL_CANDLE_OPEN + 2 * FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        position_id = filled(
            confirm_signal(
                session, signal.id, market_price=Decimal("100"), mark_price=marked_at("100"),
                now=entry_candle_open + timedelta(minutes=2), actor="user",
            )
        ).id  # fmt: skip
        candles = [
            (entry_candle_open, "100", "101", "99", "100"),
            (entry_candle_open + FOUR_HOURS, "100", "102", "98", "101"),
            # Stop touched here ...
            (entry_candle_open + 2 * FOUR_HOURS, "101", "101", "96", "98"),
            # ... though this later candle is an overdue time exit at its open.
            (max_holding_until, "99", "99", "99", "99"),
        ]
        for open_time, open_, high, low, close in candles:
            session.add(
                HotCandle(
                    symbol=POSITION_SYMBOL, timeframe="4h", open_time=open_time,
                    open=Decimal(open_), high=Decimal(high), low=Decimal(low),
                    close=Decimal(close), volume=Decimal("1"),
                )
            )  # fmt: skip

    scan_time = max_holding_until + FOUR_HOURS + ONE_MINUTE
    with session_factory.begin() as session:
        assert manage_open_positions(session, now=scan_time) >= 1
    with session_factory.begin() as session:
        position = session.get(Position, position_id)
        assert position is not None
        assert (position.status, position.exit_reason) == ("closed", "stop")
        assert position.closed_at == scan_time
        assert position.exit_candle_open_time == entry_candle_open + 2 * FOUR_HOURS
        assert position.quantity == Decimal("1")
        # Entry fill 100.05, stop 100.05 * 0.97 = 97.0485, exit fill 97.0485 * 0.9995
        # = 96.99997575: (96.99997575 - 100.05) - entry fee 0.10005 - exit fee 0.09699997575
        assert position.realized_pnl == Decimal("-3.24707422575")


FILL_CANDLE_SYMBOL = "XRPUSDT"


def test_the_fill_candle_itself_can_stop_the_position(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="fill candle stop", symbols=[FILL_CANDLE_SYMBOL])
    signal_candle_open = datetime(2026, 10, 5, tzinfo=UTC)
    entry_candle_open = signal_candle_open + FOUR_HOURS
    with session_factory.begin() as session:
        strategy = live_strategy(session, spec)
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=FILL_CANDLE_SYMBOL, timeframe="4h",
            signal_candle_open_time=signal_candle_open, reference_price=Decimal("100"),
            proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
            stop_price=Decimal("97"), take_profit_price=None,
            expires_at=signal_candle_open + 2 * FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        position_id = filled(
            confirm_signal(
                session, signal.id, market_price=Decimal("100"), mark_price=marked_at("100"),
                now=entry_candle_open + timedelta(minutes=2), actor="user",
            )
        ).id  # fmt: skip
        session.add(
            HotCandle(
                symbol=FILL_CANDLE_SYMBOL, timeframe="4h", open_time=entry_candle_open,
                open=Decimal("100"), high=Decimal("101"), low=Decimal("90"),
                close=Decimal("91"), volume=Decimal("1"),
            )
        )  # fmt: skip

    with session_factory.begin() as session:
        assert manage_open_positions(session, now=entry_candle_open + FOUR_HOURS + ONE_MINUTE) == 1
    with session_factory.begin() as session:
        position = session.get_one(Position, position_id)
        assert (position.exit_reason, position.exit_candle_open_time) == ("stop", entry_candle_open)


AT_OPEN_SYMBOL = "DOGEUSDT"


def test_a_time_exit_fills_at_the_open_of_the_candle_now_trading(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="time exit at open", symbols=[AT_OPEN_SYMBOL], max_hold_candles=2)
    signal_candle_open = datetime(2026, 10, 10, tzinfo=UTC)
    entry_candle_open = signal_candle_open + FOUR_HOURS
    due_candle_open = entry_candle_open + 2 * FOUR_HOURS
    with session_factory.begin() as session:
        strategy = live_strategy(session, spec)
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=AT_OPEN_SYMBOL, timeframe="4h",
            signal_candle_open_time=signal_candle_open, reference_price=Decimal("100"),
            proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
            stop_price=Decimal("97"), take_profit_price=None,
            expires_at=signal_candle_open + 2 * FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        position_id = filled(
            confirm_signal(
                session, signal.id, market_price=Decimal("100"), mark_price=marked_at("100"),
                now=entry_candle_open + timedelta(minutes=2), actor="user",
            )
        ).id  # fmt: skip
        add_four_hour_candles(session, AT_OPEN_SYMBOL, entry_candle_open, ["100", "101"])

    observed: list[tuple[str, str, datetime]] = []

    def current_candle_open(symbol: str, timeframe: str, open_time: datetime) -> Decimal:
        observed.append((symbol, timeframe, open_time))
        return Decimal("102")

    pass_time = due_candle_open + ONE_MINUTE
    with session_factory.begin() as session:
        assert manage_open_positions(session, now=pass_time - FOUR_HOURS) == 0
        closed = manage_open_positions(
            session, now=pass_time, current_candle_open=current_candle_open
        )
        assert closed == 1
    assert observed == [(AT_OPEN_SYMBOL, "4h", due_candle_open)]
    with session_factory.begin() as session:
        position = session.get_one(Position, position_id)
        assert (position.exit_reason, position.exit_candle_open_time) == ("time", due_candle_open)
        exit_fill = Decimal("102") * Decimal("0.9995")
        assert (
            position.realized_pnl
            == (exit_fill - position.average_entry_price) * (position.quantity)
            - position.fees_total
        )


REENTRY_SYMBOL = "LINKUSDT"


def test_a_symbol_whose_exit_filled_after_the_signal_bar_was_not_flat_there(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="held at signal close", symbols=[REENTRY_SYMBOL])
    bars = required_history_bars(spec)
    closes = ["2000"] * (bars - 1) + ["1800"]
    last_open = SCAN_FIRST_OPEN + (bars - 1) * FOUR_HOURS
    now = last_open + FOUR_HOURS + ONE_MINUTE
    with session_factory.begin() as session:
        add_four_hour_candles(session, REENTRY_SYMBOL, SCAN_FIRST_OPEN, closes)
        strategy = live_strategy(session, spec)
        earlier_signal_open = last_open - 3 * FOUR_HOURS
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=REENTRY_SYMBOL, timeframe="4h",
            signal_candle_open_time=earlier_signal_open, reference_price=Decimal("2000"),
            proposed_quantity=Decimal("0.01"), proposed_notional=Decimal("20"),
            stop_price=Decimal("1940"), take_profit_price=None,
            expires_at=earlier_signal_open + 2 * FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        position_id = filled(
            confirm_signal(
                session, signal.id, market_price=Decimal("2000"), mark_price=marked_at("2000"),
                now=earlier_signal_open + FOUR_HOURS + ONE_MINUTE, actor="user",
            )
        ).id  # fmt: skip
        close_position(
            session, position_id, market_price=Decimal("1800"), exit_reason="time",
            exit_candle_open_time=last_open + FOUR_HOURS, now=now, actor="scanner",
        )  # fmt: skip
        assert scan_strategy(session, strategy, now=now) == []
        session.get_one(Position, position_id).exit_candle_open_time = last_open
        session.flush()
        (draft,) = scan_strategy(session, strategy, now=now)
        assert draft.signal_candle_open_time == last_open


MISSED_SYMBOL = "AVAXUSDT"
MISSED_HELD_SYMBOL = "DOTUSDT"


def test_signals_of_candles_no_pass_saw_are_recorded_as_expired_unless_held(
    session_factory: sessionmaker[Session],
) -> None:
    spec = spec_with(name="scanner downtime", symbols=[MISSED_SYMBOL, MISSED_HELD_SYMBOL])
    history = required_history_bars(spec)
    closes = ["2000"] * history + ["2000", "1800", "2000", "2000"]
    last_scanned_open = SCAN_FIRST_OPEN + (history - 1) * FOUR_HOURS
    missed_drop_open = last_scanned_open + 2 * FOUR_HOURS
    newest_open = last_scanned_open + 4 * FOUR_HOURS
    now = newest_open + FOUR_HOURS + ONE_MINUTE
    with session_factory.begin() as session:
        for symbol in spec.symbols:
            add_four_hour_candles(session, symbol, SCAN_FIRST_OPEN, closes)
        strategy = live_strategy(session, spec)
        held_signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=MISSED_HELD_SYMBOL, timeframe="4h",
            signal_candle_open_time=last_scanned_open - FOUR_HOURS,
            reference_price=Decimal("2000"), proposed_quantity=Decimal("0.01"),
            proposed_notional=Decimal("20"), stop_price=Decimal("1940"), take_profit_price=None,
            expires_at=last_scanned_open + FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert held_signal is not None
        filled(
            confirm_signal(
                session, held_signal.id, market_price=Decimal("2000"),
                mark_price=marked_at("2000"), now=last_scanned_open + ONE_MINUTE, actor="user",
            )
        )  # fmt: skip
        account = paper_account(session, strategy.id)
        assert account is not None
        account.last_scanned_candle_open_time = last_scanned_open
        strategy_id = strategy.id

    with session_factory.begin() as session:
        strategy = session.get_one(Strategy, strategy_id)
        assert record_missed_signals(session, strategy, "paper", now=now) == 1
        assert record_missed_signals(session, strategy, "paper", now=now) == 0
        mark_strategy_scanned(session, strategy, now=now)
        assert record_missed_signals(session, strategy, "paper", now=now) == 0

    with session_factory.begin() as session:
        missed = session.scalars(
            select(Signal).where(Signal.strategy_id == strategy_id, Signal.status == "expired")
        ).one()
        assert (missed.symbol, missed.signal_candle_open_time) == (MISSED_SYMBOL, missed_drop_open)
        assert missed.decided_at == now
        expiry = session.scalars(
            select(AuditEvent).where(
                AuditEvent.entity_id == missed.id, AuditEvent.event_type == "signal_expired"
            )
        ).one()
        assert expiry.payload["missed_by_scanner"] is True
        account = paper_account(session, strategy_id)
        assert account is not None
        assert account.last_scanned_candle_open_time == newest_open


def test_the_current_candle_open_is_its_first_minute_open_or_unknown() -> None:
    candle_open = datetime(2026, 10, 20, 8, tzinfo=UTC)
    minutes = {
        candle_open: ("101.25000000", "101.5", "101", "101.4", "1"),
        candle_open + ONE_MINUTE: ("101.4", "102", "101.3", "101.9", "1"),
    }
    with fake_binance(minutes) as client:
        lookup = binance_current_candle_open(client)
        assert lookup("BTCUSDT", "4h", candle_open) == Decimal("101.25")
        assert lookup("BTCUSDT", "4h", candle_open + FOUR_HOURS) is None

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(418)

    with httpx.Client(transport=httpx.MockTransport(refuse)) as client:
        assert binance_current_candle_open(client)("BTCUSDT", "4h", candle_open) is None


# The audit's probe (third independent audit, 2026-11-10): the 4h fill candle trades
# 12:00-16:00, the human BUY fills at 15:59:30 at 100.05, stop 97.0485. The candle's low of
# 90 printed at 13:00, BEFORE the fill; only the 15:59 minute is the position's.
FAIRNESS_SIGNAL_CANDLE_OPEN = datetime(2026, 10, 14, 8, tzinfo=UTC)
FAIRNESS_FILL_CANDLE_OPEN = FAIRNESS_SIGNAL_CANDLE_OPEN + FOUR_HOURS
FAIRNESS_FILLED_AT = FAIRNESS_FILL_CANDLE_OPEN + timedelta(hours=3, minutes=59, seconds=30)
FAIRNESS_PASS_TIME = FAIRNESS_FILL_CANDLE_OPEN + FOUR_HOURS + ONE_MINUTE


def fill_candle_minutes(post_entry_low: str) -> dict[datetime, MinuteKline]:
    """The fill candle's 240 minutes at 100, a 90 low at 13:00, the 15:59 minute's low as
    given."""
    minutes: dict[datetime, MinuteKline] = {}
    for index in range(240):
        open_time = FAIRNESS_FILL_CANDLE_OPEN + index * ONE_MINUTE
        low = "90" if open_time.hour == 13 and open_time.minute == 0 else "99.9"
        if index == 239:
            low = post_entry_low
        minutes[open_time] = ("100", "100.2", low, "100", "1")
    return minutes


def mid_candle_paper_position(
    session_factory: sessionmaker[Session], symbol: str, candles: list[MinuteKline]
) -> uuid.UUID:
    """A paper position bought at 15:59:30 inside its fill candle; candles are the 4h
    candles from the fill candle on (open, high, low, close, volume)."""
    spec = spec_with(name=f"fill candle fairness {symbol}", symbols=[symbol])
    with session_factory.begin() as session:
        strategy = live_strategy(session, spec)
        signal = create_signal(
            session, strategy=strategy, mode="paper", symbol=symbol, timeframe="4h",
            signal_candle_open_time=FAIRNESS_SIGNAL_CANDLE_OPEN, reference_price=Decimal("100"),
            proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
            stop_price=Decimal("97"), take_profit_price=None,
            expires_at=FAIRNESS_SIGNAL_CANDLE_OPEN + 2 * FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        position = filled(
            confirm_signal(
                session, signal.id, market_price=Decimal("100"), mark_price=marked_at("100"),
                now=FAIRNESS_FILLED_AT, actor="user",
            )
        )  # fmt: skip
        for index, (open_, high, low, close, volume) in enumerate(candles):
            session.add(
                HotCandle(
                    symbol=symbol, timeframe="4h",
                    open_time=FAIRNESS_FILL_CANDLE_OPEN + index * FOUR_HOURS,
                    open=Decimal(open_), high=Decimal(high), low=Decimal(low),
                    close=Decimal(close), volume=Decimal(volume),
                )
            )  # fmt: skip
        return position.id


FAIRNESS_FILL_CANDLE: MinuteKline = ("100", "100.2", "90", "100", "240")


def test_a_low_printed_before_a_mid_candle_fill_does_not_stop_the_position(
    session_factory: sessionmaker[Session],
) -> None:
    position_id = mid_candle_paper_position(session_factory, "TRXUSDT", [FAIRNESS_FILL_CANDLE])

    with fake_binance(fill_candle_minutes(post_entry_low="99.5")) as client:
        with session_factory.begin() as session:
            manage_open_positions(
                session, now=FAIRNESS_PASS_TIME, minute_range=binance_minute_range(client)
            )
        with session_factory.begin() as session:
            assert session.get_one(Position, position_id).status == "open"

        # Candles after the fill candle keep the whole-range rule.
        with session_factory.begin() as session:
            session.add(
                HotCandle(
                    symbol="TRXUSDT", timeframe="4h",
                    open_time=FAIRNESS_FILL_CANDLE_OPEN + FOUR_HOURS,
                    open=Decimal("100"), high=Decimal("100"), low=Decimal("96"),
                    close=Decimal("99"), volume=Decimal("1"),
                )
            )  # fmt: skip
        with session_factory.begin() as session:
            manage_open_positions(
                session,
                now=FAIRNESS_PASS_TIME + FOUR_HOURS,
                minute_range=binance_minute_range(client),
            )
    with session_factory.begin() as session:
        position = session.get_one(Position, position_id)
        assert (position.status, position.exit_reason, position.exit_candle_open_time) == (
            "closed", "stop", FAIRNESS_FILL_CANDLE_OPEN + FOUR_HOURS,
        )  # fmt: skip


def test_a_low_printed_after_a_mid_candle_fill_still_stops_it_on_the_fill_candle(
    session_factory: sessionmaker[Session],
) -> None:
    position_id = mid_candle_paper_position(session_factory, "ATOMUSDT", [FAIRNESS_FILL_CANDLE])

    with (
        fake_binance(fill_candle_minutes(post_entry_low="96.5")) as client,
        session_factory.begin() as session,
    ):
        manage_open_positions(
            session, now=FAIRNESS_PASS_TIME, minute_range=binance_minute_range(client)
        )
    with session_factory.begin() as session:
        position = session.get_one(Position, position_id)
        assert (position.exit_reason, position.exit_candle_open_time) == (
            "stop", FAIRNESS_FILL_CANDLE_OPEN,
        )  # fmt: skip
        # Exited at the stop level 100.05 x 0.97 = 97.0485, less the modeled slippage.
        (exit_fill,) = session.scalars(
            select(Fill.price)
            .join(Order, Fill.order_id == Order.id)
            .where(Order.position_id == position_id, Order.side == "sell")
        )
        assert exit_fill == Decimal("97.0485") * Decimal("0.9995")


def test_unobservable_post_entry_minutes_fall_back_to_the_whole_candle_and_say_so(
    session_factory: sessionmaker[Session],
) -> None:
    position_id = mid_candle_paper_position(session_factory, "FILUSDT", [FAIRNESS_FILL_CANDLE])

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(418)

    with (
        httpx.Client(transport=httpx.MockTransport(refuse)) as client,
        capture_logs() as logs,
        session_factory.begin() as session,
    ):
        manage_open_positions(
            session, now=FAIRNESS_PASS_TIME, minute_range=binance_minute_range(client)
        )
    with session_factory.begin() as session:
        position = session.get_one(Position, position_id)
        assert (position.exit_reason, position.exit_candle_open_time) == (
            "stop", FAIRNESS_FILL_CANDLE_OPEN,
        )  # fmt: skip
    fallbacks = [
        log
        for log in logs
        if log["event"] == "fill_candle_minutes_unavailable"
        and log["position_id"] == str(position_id)
    ]
    assert len(fallbacks) == 1


def test_the_minute_range_aggregates_every_minute_or_reports_none() -> None:
    start = datetime(2026, 10, 20, 8, tzinfo=UTC)
    minutes = {
        start: ("101", "101.5", "100.5", "101.2", "1"),
        start + ONE_MINUTE: ("101.2", "102.25", "99.75", "100", "1"),
    }
    with fake_binance(minutes) as client:
        lookup = binance_minute_range(client)
        assert lookup("BTCUSDT", start, start + 2 * ONE_MINUTE) == CandlePrices(
            Decimal("101"), Decimal("102.25"), Decimal("99.75"), Decimal("100")
        )
        # A missing minute is not a lower bound on the low: the range is unknown.
        assert lookup("BTCUSDT", start, start + 3 * ONE_MINUTE) is None
