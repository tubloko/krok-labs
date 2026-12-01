"""Parity replay of the execution contract (docs/execution-contract.md, 7.1).

One synthetic candle set (three symbols, 381 hourly bars: 300 flat warm-up bars, then the
scenarios) is driven through
(a) the research executor, via the validation suite's shared-account runner, and
(b) the scanner evaluation and the paper state machine on the scratch database, pass by
    pass in simulated time, every signal confirmed at exactly its fill bar's open,
and both must produce the same trades (entry and exit bars, reasons, fill prices and
quantities), the same skipped entries, the same expired signals and the same final equity.

The scenarios, by bar: a plain time exit whose last held bar also signals (ETHUSDT 300),
a stop on the fill bar (SOLUSDT 310), a gap open through the stop (ADAUSDT 320), a take
profit touch (ETHUSDT 330), one bar touching stop and target (SOLUSDT 340), a stop whose
bar signals again and re-enters (ADAUSDT 350), three same-bar signals of which the third
cannot be funded (360), an entry funded by two time exits filling at its own fill bar's
open (ADAUSDT 364), an entry sized against a position held at a gain (370), and a
position open at the end next to a signal on the very last bar (378, 380).

Database module: krok_test via tests/conftest.py, skipped when Postgres is not up.
"""

import math
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import Fill, HotCandle, Order, Position, Signal, Strategy
from engine.db.research import add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.research.backtest import INITIAL_EQUITY
from engine.research.validation.shared_account import simulate_shared_account
from engine.research.validation.suite import STANDARD_FEE_RATE, STANDARD_SLIPPAGE_FRACTION
from engine.scanner.evaluate import scan_strategy
from engine.scanner.hotcandles import decimal_from_research_float
from engine.scanner.run import manage_open_positions, mark_strategy_scanned, record_missed_signals
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.interpreter import SpecEntrySignals, entries_from_spec
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import (
    PAPER_MODE,
    MarkPriceLookup,
    account_equity,
    confirm_signal,
    create_signal,
    expire_stale_signals,
    open_paper_account,
    paper_account,
)
from engine.utc import milliseconds_from_datetime

REPLAY_ACTOR = "replay"
FIRST_OPEN = datetime(2026, 1, 1, tzinfo=UTC)
ONE_HOUR = timedelta(hours=1)
PASS_DELAY = timedelta(minutes=1)
WARM_UP_BARS = 300
BAR_COUNT = 381
RELATIVE_TOLERANCE = 1e-9
SLIPPAGE = 0.0005

SPEC = StrategySpec.model_validate(
    {
        "name": "execution parity",
        "symbols": ["ETHUSDT", "SOLUSDT", "ADAUSDT"],
        "timeframe": "1h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": 1,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "take_profit_fraction": 0.06,
        "max_hold_candles": 4,
        "equity_fraction": 0.4,
    }
)
ETH, SOL, ADA = SPEC.symbols


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float


FLAT = Bar(100, 100, 100, 100)
SIGNAL_DROP = Bar(100, 100, 94, 94)
QUIET = Bar(100, 100.5, 99.5, 100)
QUIET_CLOSING_HIGHER = Bar(100, 100.5, 99.5, 101)
RALLY_BELOW_TARGET = Bar(100, 105, 100, 105)
SIGNAL_DROP_ABOVE_STOP = Bar(104, 104, 99.5, 99.5)
GAP_DOWN_TO_99 = Bar(99, 100, 99, 100)
DIP_THROUGH_STOP = Bar(100, 100.5, 96, 99)
GAP_BELOW_STOP = Bar(96, 97, 95.5, 96.5)
RALLY_THROUGH_TARGET = Bar(100, 107, 99.5, 104)
STOP_AND_TARGET_TOUCHED = Bar(100, 107, 96, 101)
STOP_THEN_SIGNAL_DROP = Bar(100, 100, 93, 93)
QUIET_AT_93 = Bar(93, 93.5, 92.5, 93)
QUIET_AT_102 = Bar(102, 103, 101, 102)

Tape = dict[int, Bar]


def bars_from(first_bar: int, *bars: Bar) -> Tape:
    return {first_bar + offset: bar for offset, bar in enumerate(bars)}


def time_exit_with_a_signal_on_the_last_held_bar(signal_bar: int) -> Tape:
    return bars_from(
        signal_bar, SIGNAL_DROP, QUIET, QUIET, RALLY_BELOW_TARGET, SIGNAL_DROP_ABOVE_STOP,
        GAP_DOWN_TO_99,
    )  # fmt: skip


def stop_on_the_fill_bar(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, DIP_THROUGH_STOP)


def gap_open_through_the_stop(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET, QUIET, GAP_BELOW_STOP)


def take_profit_touch(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET, RALLY_THROUGH_TARGET)


def stop_and_target_on_one_bar(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET, STOP_AND_TARGET_TOUCHED)


def stop_bar_signals_the_re_entry(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET, STOP_THEN_SIGNAL_DROP, *[QUIET_AT_93] * 5)


def signal_then_quiet_time_exit(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, *[QUIET] * 5)


def skipped_then_funded_by_exits_at_the_fill_open(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET, QUIET, QUIET, SIGNAL_DROP, *[QUIET] * 5)


def held_at_a_gain_through_its_time_exit(signal_bar: int) -> Tape:
    return bars_from(signal_bar, SIGNAL_DROP, QUIET_CLOSING_HIGHER, *[QUIET_AT_102] * 4)


def signal_on_the_last_bar() -> Tape:
    return {BAR_COUNT - 1: SIGNAL_DROP}


def held_open_at_the_end() -> Tape:
    return bars_from(BAR_COUNT - 3, SIGNAL_DROP, QUIET, QUIET)


def tape(*scenarios: Tape) -> list[Bar]:
    bars = [FLAT] * BAR_COUNT
    for scenario in scenarios:
        for index, bar in scenario.items():
            bars[index] = bar
    return bars


TAPES: Mapping[str, list[Bar]] = {
    ETH: tape(
        time_exit_with_a_signal_on_the_last_held_bar(300),
        take_profit_touch(330),
        signal_then_quiet_time_exit(360),
        held_at_a_gain_through_its_time_exit(370),
        signal_on_the_last_bar(),
    ),
    SOL: tape(
        stop_on_the_fill_bar(310),
        stop_and_target_on_one_bar(340),
        signal_then_quiet_time_exit(360),
        signal_then_quiet_time_exit(371),
        held_open_at_the_end(),
    ),
    ADA: tape(
        gap_open_through_the_stop(320),
        stop_bar_signals_the_re_entry(350),
        skipped_then_funded_by_exits_at_the_fill_open(360),
    ),
}

FILL_AT_100 = 100 * (1 + SLIPPAGE)
STOP_OF_FILL_AT_100 = FILL_AT_100 * 0.97
TARGET_OF_FILL_AT_100 = FILL_AT_100 * 1.06
EXPECTED_TRADES = [
    (ETH, 301, 305, "time", 99.0),
    (SOL, 311, 311, "stop_loss", STOP_OF_FILL_AT_100),
    (ADA, 321, 323, "stop_loss", 96.0),
    (ETH, 331, 332, "take_profit", TARGET_OF_FILL_AT_100),
    (SOL, 341, 342, "stop_loss", STOP_OF_FILL_AT_100),
    (ADA, 351, 352, "stop_loss", STOP_OF_FILL_AT_100),
    (ADA, 353, 357, "time", 93.0),
    (ETH, 361, 365, "time", 100.0),
    (SOL, 361, 365, "time", 100.0),
    (ADA, 365, 369, "time", 100.0),
    (ETH, 371, 375, "time", 102.0),
    (SOL, 372, 376, "time", 100.0),
    (SOL, 379, None, "end_of_data", None),
]
EXPECTED_SKIPPED = [(ADA, 360)]
EXPECTED_EXPIRED = [(ETH, BAR_COUNT - 1)]
PAPER_EXIT_REASONS = {"stop": "stop_loss", "take_profit": "take_profit", "time": "time"}


@dataclass(frozen=True)
class ReplayTrade:
    symbol: str
    entry_bar: int
    exit_bar: int | None
    exit_reason: str
    entry_price: float
    exit_price: float | None
    quantity: float


@dataclass(frozen=True)
class ReplayOutcome:
    trades: list[ReplayTrade]
    skipped: list[tuple[str, int]]
    expired: list[tuple[str, int]]
    final_equity: float


def open_time_of(bar: int) -> datetime:
    return FIRST_OPEN + bar * ONE_HOUR


def bar_of(moment: datetime | pd.Timestamp) -> int:
    return int((moment - FIRST_OPEN) / ONE_HOUR)


def research_candles(bars: list[Bar]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_time": [milliseconds_from_datetime(open_time_of(i)) for i in range(len(bars))],
            "open": [bar.open for bar in bars],
            "high": [bar.high for bar in bars],
            "low": [bar.low for bar in bars],
            "close": [bar.close for bar in bars],
            "volume": [1.0] * len(bars),
        }
    ).astype({"open_time": "int64"})


def run_research_executor() -> ReplayOutcome:
    symbol_signals: list[tuple[str, SpecEntrySignals]] = []
    for symbol in SPEC.symbols:
        candles = research_candles(TAPES[symbol])
        entries = entries_from_spec(SPEC, candles, None)
        ready = pd.Series(True, index=candles.index, dtype=bool)
        symbol_signals.append((symbol, SpecEntrySignals(candles, entries, ready)))
    run = simulate_shared_account(
        SPEC,
        symbol_signals,
        {},
        STANDARD_FEE_RATE,
        STANDARD_SLIPPAGE_FRACTION,
        SPEC.equity_fraction,
    )
    trades = [
        ReplayTrade(
            symbol=str(row["symbol"]),
            entry_bar=bar_of(row["entry_time"]),
            exit_bar=None if pd.isna(row["exit_time"]) else bar_of(row["exit_time"]),
            exit_reason=str(row["exit_reason"]),
            entry_price=float(row["entry_price"]),
            exit_price=None if math.isnan(row["exit_price"]) else float(row["exit_price"]),
            quantity=float(row["size"]),
        )
        for row in run.trades.to_dict("records")
    ]
    open_symbols = {trade.symbol for trade in trades if trade.exit_bar is None}
    last_bar_signals = [
        (symbol, len(signals.candles) - 1)
        for symbol, signals in symbol_signals
        if bool(signals.raw_entry_signals.iloc[-1]) and symbol not in open_symbols
    ]
    return ReplayOutcome(
        trades=trades,
        skipped=[
            (str(row["symbol"]), bar_of(row["signal_time"]))
            for row in run.ledger.skipped_entries.to_dict("records")
        ],
        expired=last_bar_signals,
        final_equity=float(run.equity_curve.iloc[-1]),
    )


def hot_candle(symbol: str, bar: int) -> HotCandle:
    prices = TAPES[symbol][bar]
    return HotCandle(
        symbol=symbol,
        timeframe=SPEC.timeframe,
        open_time=open_time_of(bar),
        open=decimal_from_research_float(prices.open),
        high=decimal_from_research_float(prices.high),
        low=decimal_from_research_float(prices.low),
        close=decimal_from_research_float(prices.close),
        volume=Decimal(1),
    )


def open_price_of(symbol: str, bar: int) -> Decimal | None:
    if bar >= BAR_COUNT:
        return None
    return decimal_from_research_float(TAPES[symbol][bar].open)


def current_bar_open(symbol: str, timeframe: str, open_time: datetime) -> Decimal | None:
    assert timeframe == SPEC.timeframe
    return open_price_of(symbol, bar_of(open_time))


def fill_bar_open(bar: int) -> MarkPriceLookup:
    def mark(symbol: str) -> Decimal:
        price = open_price_of(symbol, bar)
        assert price is not None
        return price

    return mark


def replay_pass(session_factory: sessionmaker[Session], strategy_id: uuid.UUID, bar: int) -> None:
    """The scanner pass right after bar - 1 closed, auto-confirming at bar's open."""
    now = open_time_of(bar) + PASS_DELAY
    with session_factory.begin() as session:
        session.add_all(hot_candle(symbol, bar - 1) for symbol in SPEC.symbols)
    with session_factory.begin() as session:
        expire_stale_signals(session, now=now, actor=REPLAY_ACTOR)
    with session_factory.begin() as session:
        manage_open_positions(session, now=now, current_candle_open=current_bar_open)
    with session_factory.begin() as session:
        strategy = session.get_one(Strategy, strategy_id)
        assert record_missed_signals(session, strategy, PAPER_MODE, now=now) == 0
        drafts = scan_strategy(session, strategy, now=now)
        mark_strategy_scanned(session, strategy, now=now)
        signal_ids = []
        for draft in drafts:
            signal = create_signal(
                session, strategy=strategy, mode=PAPER_MODE, symbol=draft.symbol,
                timeframe=draft.timeframe, signal_candle_open_time=draft.signal_candle_open_time,
                reference_price=draft.reference_price, proposed_quantity=draft.proposed_quantity,
                proposed_notional=draft.proposed_notional, stop_price=draft.stop_price,
                take_profit_price=draft.take_profit_price, expires_at=draft.expires_at,
                actor=REPLAY_ACTOR,
            )  # fmt: skip
            assert signal is not None
            signal_ids.append((signal.id, signal.symbol))
    if bar >= BAR_COUNT:
        return
    for signal_id, symbol in signal_ids:
        market_price = open_price_of(symbol, bar)
        assert market_price is not None
        with session_factory.begin() as session:
            confirm_signal(
                session,
                signal_id,
                market_price=market_price,
                mark_price=fill_bar_open(bar),
                now=now,
                actor=REPLAY_ACTOR,
            )


def paper_trades(session: Session, strategy_id: uuid.UUID) -> list[ReplayTrade]:
    symbol_rank = {symbol: rank for rank, symbol in enumerate(SPEC.symbols)}
    positions = sorted(
        session.scalars(select(Position).where(Position.strategy_id == strategy_id)),
        key=lambda position: (position.entry_candle_open_time, symbol_rank[position.symbol]),
    )
    trades = []
    for position in positions:
        exit_fill = session.scalars(
            select(Fill)
            .join(Order, Order.id == Fill.order_id)
            .where(Order.position_id == position.id, Order.side == "sell")
        ).one_or_none()
        exit_candle = position.exit_candle_open_time
        trades.append(
            ReplayTrade(
                symbol=position.symbol,
                entry_bar=bar_of(position.entry_candle_open_time),
                exit_bar=None if exit_candle is None else bar_of(exit_candle),
                exit_reason=(
                    "end_of_data"
                    if position.exit_reason is None
                    else PAPER_EXIT_REASONS[position.exit_reason]
                ),
                entry_price=float(position.average_entry_price),
                exit_price=None if exit_fill is None else float(exit_fill.price),
                quantity=float(position.quantity),
            )
        )
    return trades


def signals_with_status(
    session: Session, strategy_id: uuid.UUID, status: str
) -> list[tuple[str, int]]:
    return [
        (signal.symbol, bar_of(signal.signal_candle_open_time))
        for signal in session.scalars(
            select(Signal)
            .where(Signal.strategy_id == strategy_id, Signal.status == status)
            .order_by(Signal.signal_candle_open_time, Signal.symbol)
        )
    ]


def run_paper_replay(session_factory: sessionmaker[Session]) -> ReplayOutcome:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="parity", rationale="replay", success_criteria={}
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        strategy = set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
        strategy_id = strategy.id
        open_paper_account(
            session,
            strategy,
            starting_cash=decimal_from_research_float(INITIAL_EQUITY),
            now=FIRST_OPEN,
            actor=REPLAY_ACTOR,
        )
        first_scanned_bar = required_history_bars(SPEC)
        session.add_all(
            hot_candle(symbol, bar)
            for symbol in SPEC.symbols
            for bar in range(first_scanned_bar - 1)
        )
    for bar in range(first_scanned_bar, BAR_COUNT + 1):
        replay_pass(session_factory, strategy_id, bar)
    with session_factory.begin() as session:
        expire_stale_signals(session, now=open_time_of(BAR_COUNT + 1), actor=REPLAY_ACTOR)
    with session_factory.begin() as session:
        account = paper_account(session, strategy_id)
        assert account is not None
        trades = paper_trades(session, strategy_id)
        positions = list(
            session.scalars(select(Position).where(Position.strategy_id == strategy_id))
        )
        booked_cash = account.starting_cash + sum(
            (
                position.realized_pnl
                if position.realized_pnl is not None
                else -(position.quantity * position.average_entry_price + position.fees_total)
                for position in positions
            ),
            Decimal(0),
        )
        assert account.cash == booked_cash
        last_closes = {
            symbol: decimal_from_research_float(TAPES[symbol][-1].close) for symbol in SPEC.symbols
        }
        return ReplayOutcome(
            trades=trades,
            skipped=signals_with_status(session, strategy_id, "skipped_insufficient_cash"),
            expired=signals_with_status(session, strategy_id, "expired"),
            final_equity=float(account_equity(session, account, last_closes.__getitem__)),
        )


def close_enough(paper: float | None, research: float | None) -> bool:
    if paper is None or research is None:
        return paper is research
    return math.isclose(paper, research, rel_tol=RELATIVE_TOLERANCE)


def discrete(trade: ReplayTrade) -> tuple[str, int, int | None, str]:
    return (trade.symbol, trade.entry_bar, trade.exit_bar, trade.exit_reason)


@pytest.fixture(scope="module")
def outcomes(
    session_factory_for_module: sessionmaker[Session],
) -> tuple[ReplayOutcome, ReplayOutcome]:
    return run_research_executor(), run_paper_replay(session_factory_for_module)


@pytest.fixture(scope="module")
def session_factory_for_module(database_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=database_engine, expire_on_commit=False)


def test_the_fixture_exercises_every_scenario(
    outcomes: tuple[ReplayOutcome, ReplayOutcome],
) -> None:
    research, _ = outcomes
    assert [discrete(trade) for trade in research.trades] == [
        (symbol, entry_bar, exit_bar, reason)
        for symbol, entry_bar, exit_bar, reason, _ in EXPECTED_TRADES
    ]
    for trade, (*_, exit_market_price) in zip(research.trades, EXPECTED_TRADES, strict=True):
        expected_exit = None if exit_market_price is None else exit_market_price * (1 - SLIPPAGE)
        assert close_enough(trade.exit_price, expected_exit), trade
    assert research.skipped == EXPECTED_SKIPPED
    assert research.expired == EXPECTED_EXPIRED


def test_paper_replays_the_research_trade_sequence(
    outcomes: tuple[ReplayOutcome, ReplayOutcome],
) -> None:
    research, paper = outcomes
    assert [discrete(trade) for trade in paper.trades] == [
        discrete(trade) for trade in research.trades
    ]
    for paper_trade, research_trade in zip(paper.trades, research.trades, strict=True):
        assert close_enough(paper_trade.entry_price, research_trade.entry_price), paper_trade
        assert close_enough(paper_trade.exit_price, research_trade.exit_price), paper_trade
        assert close_enough(paper_trade.quantity, research_trade.quantity), paper_trade


def test_paper_skips_and_expires_what_research_skips_and_never_fills(
    outcomes: tuple[ReplayOutcome, ReplayOutcome],
) -> None:
    research, paper = outcomes
    assert paper.skipped == research.skipped
    assert paper.expired == research.expired


def test_paper_ends_on_the_research_equity(
    outcomes: tuple[ReplayOutcome, ReplayOutcome],
) -> None:
    research, paper = outcomes
    assert close_enough(paper.final_equity, research.final_equity)
    assert paper.final_equity != INITIAL_EQUITY
