"""Paper execution: exit semantics (pure) and the signal -> position lifecycle on Postgres.

The database tests use the scratch krok_test database from tests/conftest.py and skip
when Postgres is not up; the exit-evaluation tests need no database.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import AuditEvent, Fill, Order, PaperAccount, Position, Signal, Strategy
from engine.db.research import StatusTransitionError, add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.db.trading import live_strategies, open_positions, pending_signals
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import (
    CandlePrices,
    EntrySkipped,
    ExitDecision,
    PaperTradingError,
    close_position,
    confirm_signal,
    create_signal,
    evaluate_exit_at_open,
    evaluate_position_exits,
    expire_stale_signals,
    open_paper_account,
    paper_account,
    signal_expires_at,
    skip_signal,
)

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
FOUR_HOURS = timedelta(hours=4)
SIGNAL_CANDLE_OPEN = datetime(2026, 11, 2, 0, tzinfo=UTC)
ENTRY_CANDLE_OPEN = SIGNAL_CANDLE_OPEN + FOUR_HOURS
CONFIRMED_AT = ENTRY_CANDLE_OPEN + timedelta(minutes=3)
# signal candle open + (12 + 1) candles: the backtest fills its time exit at this moment.
MAX_HOLDING_UNTIL = SIGNAL_CANDLE_OPEN + 13 * FOUR_HOURS
STOP = Decimal("97")
TAKE_PROFIT = Decimal("106")
# Exactly what 0.35 units cost at the 100.05 fill (100 + 0.05% slippage) with the 0.1% entry
# fee: 0.35 * 100.05 * 1.001. The spec trades equity_fraction 1.0 of the account.
STARTING_CASH = Decimal("35.0525175")
ALWAYS_HUNDRED = Decimal("100")


def mark_at_hundred(symbol: str) -> Decimal:
    return ALWAYS_HUNDRED


def filled(outcome: Position | EntrySkipped) -> Position:
    assert isinstance(outcome, Position), outcome
    return outcome


def position_levels(take_profit: Decimal | None = TAKE_PROFIT) -> Position:
    return Position(
        stop_price=STOP,
        take_profit_price=take_profit,
        max_holding_until=MAX_HOLDING_UNTIL,
        entry_candle_open_time=ENTRY_CANDLE_OPEN,
    )


def candle(open_: str, high: str, low: str, close: str) -> CandlePrices:
    return CandlePrices(Decimal(open_), Decimal(high), Decimal(low), Decimal(close))


def evaluate_at(candle_open_time: datetime, prices: CandlePrices) -> ExitDecision | None:
    return evaluate_position_exits(position_levels(), prices, candle_open_time)


HELD_CANDLE_OPEN = ENTRY_CANDLE_OPEN + FOUR_HOURS


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        (candle("99", "101", "96", "98"), ExitDecision(STOP, "stop")),
        (candle("95", "96", "94", "95.5"), ExitDecision(Decimal("95"), "stop")),
        (candle("102", "107", "101", "105"), ExitDecision(TAKE_PROFIT, "take_profit")),
        (candle("108", "109", "104", "105"), ExitDecision(Decimal("108"), "take_profit")),
        (candle("100", "107", "96", "104"), ExitDecision(STOP, "stop")),
        (candle("100", "105.9", "97.1", "103"), None),
    ],
    ids=[
        "stop-touched",
        "gap-below-stop",
        "take-profit-touched",
        "gap-above-take-profit",
        "both-in-one-candle-stop-wins",
        "no-exit",
    ],
)
def test_exit_on_a_held_candle(prices: CandlePrices, expected: ExitDecision | None) -> None:
    assert evaluate_at(HELD_CANDLE_OPEN, prices) == expected


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        (candle("100", "101", "90", "99"), ExitDecision(STOP, "stop")),
        (candle("100", "107", "99", "104"), ExitDecision(TAKE_PROFIT, "take_profit")),
        # The fill candle's open precedes the fill: only its range decides.
        (candle("96", "101", "95", "99"), ExitDecision(STOP, "stop")),
        (candle("100", "105.9", "97.1", "103"), None),
    ],
    ids=["stop-touched", "take-profit-touched", "open-below-stop-is-not-a-gap", "no-exit"],
)
def test_the_fill_candle_range_is_evaluated(
    prices: CandlePrices, expected: ExitDecision | None
) -> None:
    assert evaluate_at(ENTRY_CANDLE_OPEN, prices) == expected


def test_the_candle_before_the_fill_candle_is_never_evaluated() -> None:
    assert evaluate_at(SIGNAL_CANDLE_OPEN, candle("100", "101", "90", "99")) is None


def test_time_exit_fills_at_the_open_of_the_candle_max_hold_candles_after_the_fill() -> None:
    last_held_open = MAX_HOLDING_UNTIL - FOUR_HOURS
    assert evaluate_at(last_held_open, candle("101", "103", "99", "102.5")) is None
    assert evaluate_exit_at_open(
        position_levels(), MAX_HOLDING_UNTIL, Decimal("102.4")
    ) == ExitDecision(Decimal("102.4"), "time")


@pytest.mark.parametrize(
    ("candle_open", "expected"),
    [
        (Decimal("96"), ExitDecision(Decimal("96"), "stop")),
        (Decimal("106.5"), ExitDecision(Decimal("106.5"), "take_profit")),
        (Decimal("100"), None),
    ],
    ids=["gap-below-stop", "gap-above-take-profit", "open-between-levels"],
)
def test_exit_at_the_open_of_a_held_candle(
    candle_open: Decimal, expected: ExitDecision | None
) -> None:
    assert evaluate_exit_at_open(position_levels(), HELD_CANDLE_OPEN, candle_open) == expected
    assert evaluate_exit_at_open(position_levels(), ENTRY_CANDLE_OPEN, candle_open) is None


def test_stop_on_the_last_held_candle_wins_over_the_time_exit() -> None:
    last_held_open = MAX_HOLDING_UNTIL - FOUR_HOURS
    assert evaluate_at(last_held_open, candle("101", "103", "96.5", "102")) == ExitDecision(
        STOP, "stop"
    )


def test_overdue_time_exit_at_the_deadline_candle_open_before_any_stop() -> None:
    assert evaluate_at(MAX_HOLDING_UNTIL, candle("103", "104", "90", "95")) == ExitDecision(
        Decimal("103"), "time"
    )


def test_no_take_profit_level_never_exits_on_a_rally() -> None:
    decision = evaluate_position_exits(
        position_levels(take_profit=None), candle("100", "150", "99", "140"), HELD_CANDLE_OPEN
    )
    assert decision is None


def live_strategy(session: Session, title: str) -> Strategy:
    hypothesis = create_hypothesis(
        session, source="human", title=title, rationale="plumbing", success_criteria={}
    )
    strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
    live = set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
    open_paper_account(
        session, live, starting_cash=STARTING_CASH, now=SIGNAL_CANDLE_OPEN, actor="scanner"
    )
    return live


def new_signal(session: Session, strategy: Strategy) -> Signal | None:
    return create_signal(
        session,
        strategy=strategy,
        mode="paper",
        symbol="BTCUSDT",
        timeframe="4h",
        signal_candle_open_time=SIGNAL_CANDLE_OPEN,
        reference_price=Decimal("100"),
        proposed_quantity=Decimal("0.35"),
        proposed_notional=Decimal("35"),
        stop_price=STOP,
        take_profit_price=None,
        expires_at=signal_expires_at(SIGNAL_CANDLE_OPEN, "4h"),
        actor="scanner",
    )


def created_signal(session: Session, strategy: Strategy) -> Signal:
    signal = new_signal(session, strategy)
    assert signal is not None
    return signal


def audit_trail(session: Session, entity_ids: list[uuid.UUID]) -> list[tuple[str, str]]:
    return [
        (event.entity_type, event.event_type)
        for event in session.scalars(
            select(AuditEvent).where(AuditEvent.entity_id.in_(entity_ids)).order_by(AuditEvent.id)
        )
    ]


def test_signal_creation_is_idempotent(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        strategy = live_strategy(session, "idempotent signal")
        first = created_signal(session, strategy)
        strategy_id, signal_id = strategy.id, first.id
        assert first.status == "pending"
        assert first.decided_at is None
    with session_factory.begin() as session:
        strategy_again = session.get(Strategy, strategy_id)
        assert strategy_again is not None
        assert new_signal(session, strategy_again) is None
    with session_factory.begin() as session:
        rows = list(session.scalars(select(Signal).where(Signal.strategy_id == strategy_id)))
        assert [row.id for row in rows] == [signal_id]
        assert audit_trail(session, [signal_id]) == [("signal", "signal_created")]


def test_confirm_opens_a_position_with_exact_decimal_amounts(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        signal_id = created_signal(session, live_strategy(session, "confirm")).id
    with session_factory.begin() as session:
        position = confirm_signal(
            session,
            signal_id,
            market_price=Decimal("100"),
            mark_price=mark_at_hundred,
            now=CONFIRMED_AT,
            actor="user",
        )
        assert isinstance(position, Position)
        position_id = position.id
    with session_factory.begin() as session:
        signal = session.get(Signal, signal_id)
        assert signal is not None
        assert (signal.status, signal.decided_at) == ("confirmed", CONFIRMED_AT)
        stored = session.get(Position, position_id)
        assert stored is not None
        assert stored.status == "open"
        assert stored.quantity == Decimal("0.35")
        # 100 market price * (1 + 0.0005 slippage).
        assert stored.average_entry_price == Decimal("100.05")
        # The signal's 3% stop distance, re-anchored at the fill: 100.05 * 0.97.
        assert stored.stop_price == Decimal("97.0485")
        assert stored.take_profit_price is None
        assert stored.max_holding_until == MAX_HOLDING_UNTIL
        assert stored.entry_candle_open_time == ENTRY_CANDLE_OPEN
        assert stored.opened_at == CONFIRMED_AT
        # 100.05 * 0.35 * 0.001 taker fee.
        assert stored.fees_total == Decimal("0.0350175")
        order = session.scalars(select(Order).where(Order.position_id == position_id)).one()
        assert order.client_order_id == f"paper-{signal_id}"
        assert order.signal_id == signal_id
        assert (order.mode, order.purpose, order.type, order.side, order.status) == (
            "paper",
            "entry",
            "market",
            "buy",
            "filled",
        )
        assert order.requested_quantity == Decimal("0.35")
        assert order.risk_check_result is None
        fill = session.scalars(select(Fill).where(Fill.order_id == order.id)).one()
        assert (fill.price, fill.quantity, fill.fee, fill.fee_asset) == (
            Decimal("100.05"),
            Decimal("0.35"),
            Decimal("0.0350175"),
            "USDT",
        )
        assert isinstance(fill.fee, Decimal)


def test_a_late_fill_moves_the_stop_and_take_profit_with_the_slipped_fill(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        signal = create_signal(
            session, strategy=live_strategy(session, "late fill"), mode="paper",
            symbol="BTCUSDT", timeframe="4h", signal_candle_open_time=SIGNAL_CANDLE_OPEN,
            reference_price=Decimal("100"), proposed_quantity=Decimal("0.35"),
            proposed_notional=Decimal("35"), stop_price=STOP, take_profit_price=TAKE_PROFIT,
            expires_at=signal_expires_at(SIGNAL_CANDLE_OPEN, "4h"), actor="scanner",
        )  # fmt: skip
        assert signal is not None
        signal_id = signal.id
    with session_factory.begin() as session:
        position = confirm_signal(
            session,
            signal_id,
            market_price=Decimal("102"),
            mark_price=mark_at_hundred,
            now=CONFIRMED_AT,
            actor="user",
        )
        # 102 * 1.0005; the signal's 3% stop and 6% target are kept relative to the fill,
        # not copied from the signal (97 would sit 4.95% under this fill).
        assert isinstance(position, Position)
        assert position.average_entry_price == Decimal("102.051")
        assert position.stop_price == Decimal("98.98947")
        assert position.take_profit_price == Decimal("108.17406")


def test_confirm_after_expiry_raises_and_changes_nothing(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        signal_id = created_signal(session, live_strategy(session, "late confirm")).id
    expired_at = signal_expires_at(SIGNAL_CANDLE_OPEN, "4h")
    with pytest.raises(PaperTradingError, match="expired"), session_factory.begin() as session:
        confirm_signal(
            session,
            signal_id,
            market_price=Decimal("100"),
            mark_price=mark_at_hundred,
            now=expired_at,
            actor="user",
        )
    with session_factory.begin() as session:
        signal = session.get(Signal, signal_id)
        assert signal is not None
        assert signal.status == "pending"
        assert (
            session.scalars(select(Position).where(Position.signal_id == signal_id)).first() is None
        )


def test_confirm_before_the_fill_candle_opens_raises(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        signal_id = created_signal(session, live_strategy(session, "early confirm")).id
    with (
        pytest.raises(PaperTradingError, match="before its fill candle"),
        session_factory.begin() as session,
    ):
        confirm_signal(
            session,
            signal_id,
            market_price=Decimal("100"),
            mark_price=mark_at_hundred,
            now=ENTRY_CANDLE_OPEN - timedelta(seconds=1),
            actor="user",
        )


def test_an_account_opened_late_takes_over_the_positions_already_booked(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="late account", rationale="r", success_criteria={}
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        strategy = set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
        held, closed = (
            create_signal(
                session, strategy=strategy, mode="paper", symbol=symbol, timeframe="4h",
                signal_candle_open_time=SIGNAL_CANDLE_OPEN, reference_price=Decimal("100"),
                proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
                stop_price=STOP, take_profit_price=None,
                expires_at=signal_expires_at(SIGNAL_CANDLE_OPEN, "4h"), actor="scanner",
            )
            for symbol in ("BTCUSDT", "ETHUSDT")
        )  # fmt: skip
        assert held is not None and closed is not None
        for signal, status, realized_pnl in ((held, "open", None), (closed, "closed", "-3")):
            session.add(
                Position(
                    id=uuid.uuid4(), strategy_id=strategy.id, signal_id=signal.id, mode="paper",
                    symbol=signal.symbol, status=status, quantity=Decimal("1"),
                    average_entry_price=Decimal("100"), stop_price=STOP, take_profit_price=None,
                    max_holding_until=MAX_HOLDING_UNTIL, entry_candle_open_time=ENTRY_CANDLE_OPEN,
                    opened_at=CONFIRMED_AT, fees_total=Decimal("0.1"),
                    closed_at=None if realized_pnl is None else CONFIRMED_AT,
                    exit_candle_open_time=None if realized_pnl is None else ENTRY_CANDLE_OPEN,
                    exit_reason=None if realized_pnl is None else "stop",
                    realized_pnl=None if realized_pnl is None else Decimal(realized_pnl),
                )
            )  # fmt: skip
        session.flush()
        account = open_paper_account(
            session, strategy, starting_cash=Decimal("200"), now=CONFIRMED_AT, actor="scanner"
        )
        # 200 - 3 realized - (100 notional + 0.1 entry fee) still committed.
        assert account.cash == Decimal("96.9")
        again = open_paper_account(
            session, strategy, starting_cash=Decimal("500"), now=CONFIRMED_AT, actor="scanner"
        )
        assert (again.id, again.starting_cash, again.cash) == (
            account.id,
            Decimal("200"),
            Decimal("96.9"),
        )
        assert audit_trail(session, [account.id]) == [("paper_account", "paper_account_opened")]


def test_skip_and_expire_record_the_decision_time(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        skipped_id = created_signal(session, live_strategy(session, "skip")).id
        expiring_id = created_signal(session, live_strategy(session, "expire")).id
    with session_factory.begin() as session:
        skip_signal(session, skipped_id, now=CONFIRMED_AT, actor="user")
    expiry_moment = signal_expires_at(SIGNAL_CANDLE_OPEN, "4h")
    with session_factory.begin() as session:
        assert expiring_id in [signal.id for signal in pending_signals(session, CONFIRMED_AT)]
        assert (
            expire_stale_signals(session, now=expiry_moment - timedelta(seconds=1), actor="scanner")
            == 0
        )
        assert expire_stale_signals(session, now=expiry_moment, actor="scanner") >= 1
    with session_factory.begin() as session:
        skipped = session.get(Signal, skipped_id)
        expired = session.get(Signal, expiring_id)
        assert skipped is not None
        assert expired is not None
        assert (skipped.status, skipped.decided_at) == ("skipped", CONFIRMED_AT)
        assert (expired.status, expired.decided_at) == ("expired", expiry_moment)
        assert audit_trail(session, [skipped_id]) == [
            ("signal", "signal_created"),
            ("signal", "signal_skipped"),
        ]
        assert audit_trail(session, [expiring_id]) == [
            ("signal", "signal_created"),
            ("signal", "signal_expired"),
        ]
        with pytest.raises(PaperTradingError, match="already 'skipped'"):
            skip_signal(session, skipped_id, now=CONFIRMED_AT, actor="user")


def test_full_lifecycle_books_pnl_after_both_fees_and_audits_every_step(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = live_strategy(session, "lifecycle")
        strategy_id = strategy.id
        assert strategy_id in [live.id for live in live_strategies(session)]
        signal_id = created_signal(session, strategy).id
    with session_factory.begin() as session:
        position_id = filled(
            confirm_signal(
                session,
                signal_id,
                market_price=Decimal("100"),
                mark_price=mark_at_hundred,
                now=CONFIRMED_AT,
                actor="user",
            )
        ).id
        account = paper_account(session, strategy_id)
        assert account is not None
        account_id = account.id
        assert account.cash == 0
    with session_factory.begin() as session:
        assert position_id in [position.id for position in open_positions(session, "paper")]
        closed = close_position(
            session,
            position_id,
            market_price=Decimal("104"),
            exit_reason="time",
            exit_candle_open_time=MAX_HOLDING_UNTIL,
            now=MAX_HOLDING_UNTIL,
            actor="scanner",
        )
        # Exit fill 104 * (1 - 0.0005) = 103.948, exit fee 103.948 * 0.35 * 0.001 = 0.0363818.
        # (103.948 - 100.05) * 0.35 - (0.0350175 entry fee + 0.0363818 exit fee)
        assert closed.realized_pnl == Decimal("1.2929007")
    with session_factory.begin() as session:
        stored = session.get(Position, position_id)
        assert stored is not None
        assert stored.status == "closed"
        assert stored.closed_at == MAX_HOLDING_UNTIL
        assert stored.exit_candle_open_time == MAX_HOLDING_UNTIL
        assert stored.exit_reason == "time"
        assert stored.fees_total == Decimal("0.0713993")
        assert stored.realized_pnl == Decimal("1.2929007")
        assert position_id not in [position.id for position in open_positions(session, "paper")]
        orders = {
            order.purpose: order
            for order in session.scalars(select(Order).where(Order.position_id == position_id))
        }
        exit_order = orders["exit_time"]
        assert exit_order.client_order_id == f"paper-exit-{position_id}-time"
        assert (exit_order.side, exit_order.signal_id) == ("sell", None)
        exit_fill = session.scalars(select(Fill).where(Fill.order_id == exit_order.id)).one()
        assert (exit_fill.price, exit_fill.fee) == (Decimal("103.948"), Decimal("0.0363818"))
        entry_order_id = orders["entry"].id
        assert audit_trail(
            session, [strategy_id, signal_id, position_id, entry_order_id, exit_order.id]
        ) == [
            ("strategy", "strategy_created"),
            ("strategy", "strategy_paper_test_enabled"),
            ("signal", "signal_created"),
            ("order", "order_filled"),
            ("position", "position_opened"),
            ("signal", "signal_confirmed"),
            ("order", "order_filled"),
            ("position", "position_closed"),
        ]
        actors = list(
            session.scalars(
                select(AuditEvent.actor)
                .where(AuditEvent.entity_id.in_([signal_id, position_id]))
                .order_by(AuditEvent.id)
            )
        )
        assert actors == ["scanner", "user", "user", "scanner"]
        account = session.get_one(PaperAccount, account_id)
        # 35.0525175 spent on the entry, 103.948 * 0.35 - 0.0363818 exit fee back.
        assert account.cash == STARTING_CASH + Decimal("1.2929007")
        assert [
            (event.event_type, event.payload.get("reason"), Decimal(event.payload["cash"]))
            if event.event_type == "paper_account_opened"
            else (event.event_type, event.payload["reason"], Decimal(event.payload["cash_after"]))
            for event in session.scalars(
                select(AuditEvent).where(AuditEvent.entity_id == account_id).order_by(AuditEvent.id)
            )
        ] == [
            ("paper_account_opened", None, STARTING_CASH),
            ("paper_account_cash_changed", "entry", Decimal(0)),
            ("paper_account_cash_changed", "exit", Decimal("36.3454182")),
        ]
        with pytest.raises(PaperTradingError, match="only an open position"):
            close_position(
                session,
                position_id,
                market_price=Decimal("104"),
                exit_reason="manual",
                exit_candle_open_time=MAX_HOLDING_UNTIL,
                now=MAX_HOLDING_UNTIL,
                actor="user",
            )


def test_paper_test_activation_is_audited_as_a_lifecycle_bypass(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy_id = live_strategy(session, "paper test").id
    with session_factory.begin() as session:
        event = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity_id == strategy_id)
            .order_by(AuditEvent.id.desc())
            .limit(1)
        ).one()
        assert (event.actor, event.event_type) == ("user", "strategy_paper_test_enabled")
        assert event.payload["from"] == "candidate"
        assert event.payload["to"] == "live"
        assert event.payload["bypassed_hypothesis_lifecycle"] is True


@pytest.mark.parametrize(
    ("path", "forbidden_status", "paper_test"),
    [
        ([], "live", False),
        ([], "paused", True),
        (["approved", "live"], "approved", False),
        (["approved", "retired"], "live", False),
        (["approved", "live"], "retired", False),
    ],
)
def test_forbidden_strategy_transition_raises_and_is_not_audited(
    session_factory: sessionmaker[Session],
    path: list[str],
    forbidden_status: str,
    paper_test: bool,
) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="transitions", rationale="r", success_criteria={}
        )
        strategy_id = add_strategy(session, hypothesis.id, SPEC.name, SPEC).id
        for status in path:
            set_strategy_status(session, strategy_id, status, actor="user")
    with pytest.raises(StatusTransitionError), session_factory.begin() as session:
        set_strategy_status(
            session, strategy_id, forbidden_status, actor="user", paper_test=paper_test
        )
    with session_factory.begin() as session:
        assert len(audit_trail(session, [strategy_id])) == 1 + len(path)
