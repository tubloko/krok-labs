"""Shadow paper track on the scratch database: eligibility, enrollment, observation,
auto-confirmed scans.

Binance is an httpx.MockTransport serving 1m klines and the ticker, as in
tests/test_scanner_run.py.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engine.db.dashboard import account_books
from engine.db.live import disable_live_trading, enable_live_trading
from engine.db.models import (
    AuditEvent,
    HotCandle,
    Order,
    PaperAccount,
    Position,
    Signal,
    Strategy,
)
from engine.db.research import (
    StatusTransitionError,
    add_strategy,
    create_hypothesis,
    set_hypothesis_status,
)
from engine.db.shadow import (
    OBSERVATION_NOTE,
    SHADOW_ELIGIBLE_REJECTION_REASON,
    ShadowEnrollmentError,
    eligible_shadow_hypotheses,
    enroll_shadow,
    observe_shadow,
    shadow_track_record,
)
from engine.db.strategies import set_strategy_status
from engine.db.trading import scanned_strategies
from engine.marketdata import binance
from engine.research.orchestrator import rejection_reason_from
from engine.research.validation.checks import (
    CROSS_ASSET,
    PARAMETER_NEIGHBORHOOD,
    REGIME_SPLIT,
    TRAIN_BACKTEST,
    VALIDATION_PERIOD,
    WALK_FORWARD,
    CheckResult,
    ValidationThresholds,
)
from engine.research.validation.suite import ValidationReport
from engine.scanner.run import manage_open_positions, run_scan
from engine.settings import MarketConfig, Settings
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import (
    PaperTradingError,
    TradingMode,
    close_position,
    confirm_signal,
    create_signal,
    open_paper_account,
    signal_expires_at,
)
from engine.utc import milliseconds_from_datetime

MARKET_CONFIG = MarketConfig.load(Path(__file__).resolve().parents[1] / "config" / "market.toml")
# Telegram off whatever the developer's .env says: a test pass must never message anyone.
SETTINGS = Settings(paper_equity_usdt=Decimal("200"), telegram_chat_id=None)
SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
FOUR_HOURS = timedelta(hours=4)
TRAIN_CHECKS = (TRAIN_BACKTEST, WALK_FORWARD, PARAMETER_NEIGHBORHOOD, CROSS_ASSET, REGIME_SPLIT)


def rejected_hypothesis(session: Session, title: str, rejection_reason: str) -> uuid.UUID:
    hypothesis = create_hypothesis(
        session, source="human", title=title, rationale="shadow", success_criteria={}
    )
    add_strategy(session, hypothesis.id, SPEC.name, SPEC)
    set_hypothesis_status(session, hypothesis.id, "testing")
    set_hypothesis_status(session, hypothesis.id, "rejected", rejection_reason)
    return hypothesis.id


def shadow_strategy(session: Session, title: str) -> Strategy:
    hypothesis_id = rejected_hypothesis(session, title, SHADOW_ELIGIBLE_REJECTION_REASON)
    return enroll_shadow(session, hypothesis_id, actor="user")


def audit_events(session: Session, entity_id: uuid.UUID) -> list[AuditEvent]:
    return list(
        session.scalars(
            select(AuditEvent).where(AuditEvent.entity_id == entity_id).order_by(AuditEvent.id)
        )
    )


def test_the_eligible_reason_is_what_the_orchestrator_writes_for_a_validation_only_failure() -> (
    None
):
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    report = ValidationReport(
        spec=SPEC, spec_symbols=("BTCUSDT",), universe_symbols=("BTCUSDT",), train_start=None,
        train_end=moment, validation_end=moment,
        checks=(
            *(CheckResult(name, passed=True, detail="") for name in TRAIN_CHECKS),
            CheckResult(VALIDATION_PERIOD, passed=False, detail=""),
        ),
        thresholds=ValidationThresholds(), started_at=moment, finished_at=moment,
    )  # fmt: skip

    assert rejection_reason_from(report) == SHADOW_ELIGIBLE_REJECTION_REASON


def test_only_the_exact_validation_only_reason_is_eligible(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        eligible = rejected_hypothesis(session, "only validation", SHADOW_ELIGIBLE_REJECTION_REASON)
        rejected_hypothesis(
            session,
            "validation and walk forward",
            "failed validation checks: walk_forward, validation_period",
        )
        rejected_hypothesis(
            session,
            "train failure, validation not run",
            "failed validation checks: walk_forward; not run: validation_period",
        )
        rejected_hypothesis(
            session,
            "validation-only, then a review rejection",
            "adversarial review: " + SHADOW_ELIGIBLE_REJECTION_REASON,
        )
        ineligible = rejected_hypothesis(
            session, "train-side failure", "failed validation checks: cross_asset"
        )
    with session_factory.begin() as session:
        assert [hypothesis.id for hypothesis in eligible_shadow_hypotheses(session)] == [eligible]
    with pytest.raises(ShadowEnrollmentError), session_factory.begin() as session:
        enroll_shadow(session, ineligible, actor="user")


def test_enrollment_is_audited_and_shadow_only_leads_to_retired(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = shadow_strategy(session, "enrollment")
        strategy_id, hypothesis_id = strategy.id, strategy.hypothesis_id
    with session_factory.begin() as session:
        enrolled = audit_events(session, strategy_id)[-1]
        assert (enrolled.actor, enrolled.event_type) == ("user", "shadow_enrolled")
        assert enrolled.payload == {
            "from": "candidate",
            "to": "shadow",
            "hypothesis_id": str(hypothesis_id),
            "reason": SHADOW_ELIGIBLE_REJECTION_REASON,
        }
    for forbidden in ("live", "approved", "paused"):
        with pytest.raises(StatusTransitionError), session_factory.begin() as session:
            set_strategy_status(session, strategy_id, forbidden, actor="user", paper_test=True)
    with session_factory.begin() as session:
        set_strategy_status(session, strategy_id, "retired", actor="user")
        assert audit_events(session, strategy_id)[-1].payload == {
            "from": "shadow",
            "to": "retired",
        }


def test_the_generic_status_command_cannot_bypass_the_eligibility_check(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="bypass", rationale="r", success_criteria={}
        )
        strategy_id = add_strategy(session, hypothesis.id, SPEC.name, SPEC).id
    with (
        pytest.raises(StatusTransitionError, match="shadow enroll"),
        session_factory.begin() as session,
    ):
        set_strategy_status(session, strategy_id, "shadow", actor="user")


def new_signal(
    session: Session, strategy: Strategy, mode: TradingMode, symbol: str
) -> Signal | None:
    open_time = datetime(2026, 9, 1, tzinfo=UTC)
    return create_signal(
        session, strategy=strategy, mode=mode, symbol=symbol, timeframe="4h",
        signal_candle_open_time=open_time, reference_price=Decimal("100"),
        proposed_quantity=Decimal("1"), proposed_notional=Decimal("100"),
        stop_price=Decimal("97"), take_profit_price=None,
        expires_at=signal_expires_at(open_time, "4h"), actor="scanner",
    )  # fmt: skip


def test_signal_mode_must_match_the_strategy_and_live_is_refused_downstream(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        shadow = shadow_strategy(session, "mode pairing")
        with pytest.raises(PaperTradingError, match="only from 'live'"):
            new_signal(session, shadow, "paper", "ETHUSDT")
        hypothesis = create_hypothesis(
            session, source="human", title="live one", rationale="r", success_criteria={}
        )
        live = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        set_strategy_status(session, live.id, "live", actor="user", paper_test=True)
        with pytest.raises(PaperTradingError, match="only from 'shadow'"):
            new_signal(session, live, "shadow", "ETHUSDT")
        live_signal = new_signal(session, live, "live", "ETHUSDT")
        assert live_signal is not None
        live_signal_id = live_signal.id
    confirm_time = datetime(2026, 9, 1, 4, 2, tzinfo=UTC)
    with pytest.raises(PaperTradingError, match="'live'"), session_factory.begin() as session:
        confirm_signal(
            session, live_signal_id, market_price=Decimal("100"),
            mark_price=lambda symbol: Decimal("100"), now=confirm_time, actor="user",
        )  # fmt: skip
    with session_factory.begin() as session:
        live_position = Position(
            id=uuid.uuid4(), strategy_id=live.id, signal_id=live_signal_id, mode="live",
            symbol="ETHUSDT", status="open", quantity=Decimal("1"),
            average_entry_price=Decimal("100"), stop_price=Decimal("97"), take_profit_price=None,
            max_holding_until=confirm_time + 12 * FOUR_HOURS,
            entry_candle_open_time=confirm_time.replace(minute=0), opened_at=confirm_time,
            fees_total=Decimal("0"),
        )  # fmt: skip
        session.add(live_position)
    with pytest.raises(PaperTradingError, match="'live'"), session_factory.begin() as session:
        close_position(
            session, live_position.id, market_price=Decimal("101"), exit_reason="manual",
            exit_candle_open_time=confirm_time.replace(minute=0) + FOUR_HOURS,
            now=confirm_time + FOUR_HOURS, actor="user",
        )  # fmt: skip
    # A hand-made live position with no exchange orders would be live work for later scanner
    # passes in this module (which have no exchange adapter), so it does not outlive the test.
    with session_factory.begin() as session:
        session.delete(session.get_one(Position, live_position.id))
        leftover_signal = session.get_one(Signal, live_signal_id)
        leftover_signal.status = "skipped"
        leftover_signal.decided_at = confirm_time


def test_scan_management_closes_a_shadow_position_on_a_stop_candle(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = shadow_strategy(session, "shadow exit")
        # Exactly what 1 unit costs at the 100.05 fill, entry fee included.
        open_paper_account(
            session, strategy, starting_cash=Decimal("100.15005"),
            now=datetime(2026, 9, 1, tzinfo=UTC), actor="scanner",
        )  # fmt: skip
        signal = new_signal(session, strategy, "shadow", "SOLUSDT")
        assert signal is not None
        entry_candle_open = signal.signal_candle_open_time + FOUR_HOURS
        outcome = confirm_signal(
            session, signal.id, market_price=Decimal("100"),
            mark_price=lambda symbol: Decimal("100"),
            now=entry_candle_open + timedelta(minutes=2), actor="scanner",
        )  # fmt: skip
        assert isinstance(outcome, Position)
        position_id = outcome.id
        stop_candle_open = entry_candle_open + FOUR_HOURS
        session.add(
            HotCandle(
                symbol="SOLUSDT", timeframe="4h", open_time=entry_candle_open,
                open=Decimal("100"), high=Decimal("100"), low=Decimal("99"),
                close=Decimal("100"), volume=Decimal("1"),
            )
        )  # fmt: skip
        session.add(
            HotCandle(
                symbol="SOLUSDT", timeframe="4h", open_time=stop_candle_open,
                open=Decimal("100"), high=Decimal("100"), low=Decimal("96"),
                close=Decimal("98"), volume=Decimal("1"),
            )
        )  # fmt: skip

    with session_factory.begin() as session:
        assert manage_open_positions(session, now=stop_candle_open + FOUR_HOURS) == 1
    with session_factory.begin() as session:
        position = session.get(Position, position_id)
        assert position is not None
        assert (position.mode, position.status, position.exit_reason) == (
            "shadow", "closed", "stop",
        )  # fmt: skip
        # Entry fill 100.05, stop 100.05 * 0.97 = 97.0485, exit fill 97.0485 * 0.9995
        # = 96.99997575: (96.99997575 - 100.05) - entry fee 0.10005 - exit fee 0.09699997575
        assert position.realized_pnl == Decimal("-3.24707422575")
        orders = session.scalars(select(Order).where(Order.position_id == position_id))
        assert {(order.purpose, order.mode) for order in orders} == {
            ("entry", "shadow"),
            ("stop_loss", "shadow"),
        }


def binance_with_a_fresh_drop(bucket_open: datetime, ticker: httpx.Response) -> httpx.Client:
    """The 4h bucket at bucket_open: flat 1m klines at 2000, the last one closing at 1880."""
    rows: list[list[object]] = []
    for index in range(240):
        open_milliseconds = milliseconds_from_datetime(bucket_open + timedelta(minutes=index))
        last = "1880.00000000" if index == 239 else "2000.00000000"
        rows.append(
            [open_milliseconds, "2000.00000000", "2000.00000000", last, last, "1.00000000",
             open_milliseconds + 59_999, "0", 1, "0", "0", "0"]
        )  # fmt: skip

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/ticker/price"):
            return ticker
        start = int(request.url.params["startTime"])
        end = int(request.url.params["endTime"])
        limit = int(request.url.params["limit"])
        return httpx.Response(
            200, json=[row for row in rows if start <= int(str(row[0])) <= end][:limit]
        )

    return httpx.Client(transport=httpx.MockTransport(handle))


def scan_a_fresh_drop_for_a_new_shadow_strategy(
    session_factory: sessionmaker[Session],
    first_open: datetime,
    ticker: httpx.Response,
    enter_shadow: Callable[[Session, str], Strategy] = shadow_strategy,
) -> tuple[uuid.UUID, datetime]:
    """299 flat stored bars, then a scan that fetches a closed bucket with a 6% drop."""
    stored_bars = 299
    bucket_open = first_open + stored_bars * FOUR_HOURS
    now = bucket_open + FOUR_HOURS + timedelta(minutes=1, seconds=12)
    with session_factory.begin() as session:
        for earlier in scanned_strategies(session):
            set_strategy_status(
                session,
                earlier.id,
                "retired" if earlier.status == "shadow" else "paused",
                actor="user",
            )
        for index in range(stored_bars):
            session.add(
                HotCandle(
                    symbol="BTCUSDT", timeframe="4h", open_time=first_open + index * FOUR_HOURS,
                    open=Decimal("2000"), high=Decimal("2000"), low=Decimal("2000"),
                    close=Decimal("2000"), volume=Decimal("1"),
                )
            )  # fmt: skip
        strategy_id = enter_shadow(session, f"auto confirm {first_open.isoformat()}").id

    with binance_with_a_fresh_drop(bucket_open, ticker) as client:
        outcome = run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)
    assert (outcome.signals_created, outcome.shadow_signals_created) == (0, 1)
    return strategy_id, now


def test_a_shadow_signal_is_confirmed_by_the_scanner_at_the_ticker_price(
    session_factory: sessionmaker[Session],
) -> None:
    ticker = httpx.Response(200, json={"symbol": "BTCUSDT", "price": "1885.10000000"})
    strategy_id, now = scan_a_fresh_drop_for_a_new_shadow_strategy(
        session_factory, datetime(2026, 3, 1, tzinfo=UTC), ticker
    )

    with session_factory.begin() as session:
        (signal,) = session.scalars(select(Signal).where(Signal.strategy_id == strategy_id))
        assert (signal.mode, signal.status, signal.decided_at) == ("shadow", "confirmed", now)
        position = session.scalars(select(Position).where(Position.signal_id == signal.id)).one()
        assert (position.mode, position.status, position.opened_at) == ("shadow", "open", now)
        # Ticker 1885.1 * (1 + 0.0005 slippage).
        assert position.average_entry_price == Decimal("1886.04255")
        # The signal's 3% stop (1823.60 under its 1880 close), re-anchored: 1886.04255 * 0.97.
        assert position.stop_price == Decimal("1829.4612735")
        order = session.scalars(select(Order).where(Order.position_id == position.id)).one()
        assert (order.mode, order.purpose, order.status) == ("shadow", "entry", "filled")
        decisions = [
            (event.actor, event.event_type)
            for event in audit_events(session, signal.id)
            + audit_events(session, position.id)
            + audit_events(session, order.id)
        ]
        assert decisions == [
            ("scanner", "signal_created"),
            ("scanner", "signal_confirmed"),
            ("scanner", "position_opened"),
            ("scanner", "order_filled"),
        ]


def test_a_failed_ticker_fetch_leaves_the_shadow_signal_pending(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(binance, "TRANSIENT_RETRY_DELAY_SECONDS", 0.0)
    strategy_id, _ = scan_a_fresh_drop_for_a_new_shadow_strategy(
        session_factory, datetime(2026, 7, 1, tzinfo=UTC), httpx.Response(503)
    )

    with session_factory.begin() as session:
        (signal,) = session.scalars(select(Signal).where(Signal.strategy_id == strategy_id))
        assert (signal.mode, signal.status) == ("shadow", "pending")
        assert session.scalars(select(Position).where(Position.signal_id == signal.id)).all() == []


OBSERVED_AT = datetime(2026, 9, 1, 2, tzinfo=UTC)
# A train-side death: the enrollment door refuses it, the observation door does not care.
TRAIN_SIDE_REJECTION = "failed validation checks: cross_asset"


def paper_scanned_strategy(session: Session, title: str) -> Strategy:
    """A rejected hypothesis's strategy scanned in paper, as the [forward] copies are."""
    hypothesis_id = rejected_hypothesis(session, title, TRAIN_SIDE_REJECTION)
    (strategy,) = session.scalars(select(Strategy).where(Strategy.hypothesis_id == hypothesis_id))
    return set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)


def test_observing_a_paper_scanned_strategy_restarts_its_account_in_shadow_and_is_audited(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = paper_scanned_strategy(session, "observe from live")
        account = open_paper_account(
            session, strategy, starting_cash=Decimal("200"),
            now=datetime(2026, 8, 1, tzinfo=UTC), actor="scanner",
        )  # fmt: skip
        # What a closed paper winner of +9.80 would have left in it.
        account.cash = Decimal("209.80")
        strategy_id, hypothesis_id, account_id = strategy.id, strategy.hypothesis_id, account.id
    with session_factory.begin() as session:
        observe_shadow(
            session, strategy_id, reason="  forward copy, watch without buttons ",
            actor="user", now=OBSERVED_AT,
        )  # fmt: skip

    with session_factory.begin() as session:
        assert session.get_one(Strategy, strategy_id).status == "shadow"
        assert strategy_id in {strategy.id for strategy in scanned_strategies(session)}
        changed = audit_events(session, strategy_id)[-1]
        assert (changed.actor, changed.event_type) == ("user", "strategy_status_changed")
        assert changed.payload == {
            "from": "live",
            "to": "shadow",
            "observation_enrollment": True,
            "reason": "forward copy, watch without buttons",
            "note": OBSERVATION_NOTE,
            "hypothesis_id": str(hypothesis_id),
            "hypothesis_status": "rejected",
            "hypothesis_rejection_reason": TRAIN_SIDE_REJECTION,
        }
        account = session.get_one(PaperAccount, account_id)
        assert (account.mode, account.starting_cash, account.cash, account.opened_at) == (
            "shadow", Decimal("209.80"), Decimal("209.80"), OBSERVED_AT,
        )  # fmt: skip
        moved = audit_events(session, account_id)[-1]
        assert moved.event_type == "paper_account_moved_to_shadow"
        assert moved.payload["previous"] == {
            "mode": "paper",
            "starting_cash": "200",
            "opened_at": "2026-08-01T00:00:00+00:00",
        }


def test_observing_a_candidate_ignores_the_gate_history_that_enrollment_requires(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        hypothesis_id = rejected_hypothesis(session, "observe a candidate", TRAIN_SIDE_REJECTION)
        (strategy,) = session.scalars(
            select(Strategy).where(Strategy.hypothesis_id == hypothesis_id)
        )
        strategy_id = strategy.id
    with pytest.raises(ShadowEnrollmentError), session_factory.begin() as session:
        enroll_shadow(session, hypothesis_id, actor="user")
    with session_factory.begin() as session:
        observe_shadow(
            session, strategy_id, reason="user decision A", actor="user", now=OBSERVED_AT
        )

    with session_factory.begin() as session:
        assert session.get_one(Strategy, strategy_id).status == "shadow"
        payload = audit_events(session, strategy_id)[-1].payload
        assert (payload["from"], payload["observation_enrollment"], payload["reason"]) == (
            "candidate", True, "user decision A",
        )  # fmt: skip
        assert (
            session.scalars(
                select(PaperAccount).where(PaperAccount.strategy_id == strategy_id)
            ).all()
            == []
        )


def test_the_status_command_names_both_doors_into_shadow(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy_id = paper_scanned_strategy(session, "both doors").id
    with (
        pytest.raises(StatusTransitionError, match=r"shadow enroll.*shadow observe"),
        session_factory.begin() as session,
    ):
        set_strategy_status(session, strategy_id, "shadow", actor="user")


def assert_observation_refused(
    session_factory: sessionmaker[Session],
    strategy_id: uuid.UUID,
    error: type[Exception],
    match: str,
    reason: str = "watch it",
) -> None:
    with session_factory.begin() as session:
        status_before = session.get_one(Strategy, strategy_id).status
    with pytest.raises(error, match=match), session_factory.begin() as session:
        observe_shadow(session, strategy_id, reason=reason, actor="user", now=OBSERVED_AT)
    with session_factory.begin() as session:
        assert session.get_one(Strategy, strategy_id).status == status_before


def test_observation_is_refused_for_a_live_enabled_strategy(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy_id = paper_scanned_strategy(session, "live-enabled").id
        enable_live_trading(session, strategy_id, actor="user")
    assert_observation_refused(
        session_factory, strategy_id, ShadowEnrollmentError, "live-enabled for real trading"
    )
    # A live-enabled strategy is live work for the later scans of this module (no adapter).
    with session_factory.begin() as session:
        disable_live_trading(session, strategy_id, actor="user")


def test_observation_is_refused_while_the_strategy_holds_an_open_live_position(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = paper_scanned_strategy(session, "open live position")
        live_signal = new_signal(session, strategy, "live", "ETHUSDT")
        assert live_signal is not None
        live_signal.status = "confirmed"
        live_signal.decided_at = OBSERVED_AT
        position = Position(
            id=uuid.uuid4(), strategy_id=strategy.id, signal_id=live_signal.id, mode="live",
            symbol="ETHUSDT", status="open", quantity=Decimal("1"),
            average_entry_price=Decimal("100"), stop_price=Decimal("97"), take_profit_price=None,
            max_holding_until=OBSERVED_AT + 12 * FOUR_HOURS,
            entry_candle_open_time=live_signal.signal_candle_open_time + FOUR_HOURS,
            opened_at=OBSERVED_AT, fees_total=Decimal("0"),
        )  # fmt: skip
        session.add(position)
        strategy_id, position_id = strategy.id, position.id
    assert_observation_refused(
        session_factory, strategy_id, ShadowEnrollmentError, "open live position"
    )
    # An open live position is live work for the later scans of this module (no adapter).
    with session_factory.begin() as session:
        session.delete(session.get_one(Position, position_id))


def test_observation_is_refused_while_a_paper_signal_awaits_the_human(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = paper_scanned_strategy(session, "pending paper signal")
        assert new_signal(session, strategy, "paper", "ETHUSDT") is not None
        strategy_id = strategy.id
    assert_observation_refused(
        session_factory, strategy_id, ShadowEnrollmentError, "pending paper signal"
    )


def test_observation_needs_a_reason_and_a_candidate_or_live_strategy(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        live_id = paper_scanned_strategy(session, "no reason").id
        paused_id = paper_scanned_strategy(session, "paused").id
        set_strategy_status(session, paused_id, "paused", actor="user")
        enrolled_id = shadow_strategy(session, "already enrolled").id
    assert_observation_refused(
        session_factory, live_id, ShadowEnrollmentError, "non-empty reason", reason="   "
    )
    assert_observation_refused(session_factory, paused_id, StatusTransitionError, "'paused'")
    assert_observation_refused(session_factory, enrolled_id, StatusTransitionError, "'shadow'")


def observed_from_paper(session: Session, title: str) -> Strategy:
    strategy = paper_scanned_strategy(session, title)
    open_paper_account(
        session, strategy, starting_cash=Decimal("200"), now=OBSERVED_AT, actor="scanner"
    )
    return observe_shadow(session, strategy.id, reason="watch", actor="user", now=OBSERVED_AT)


def test_an_observed_strategy_is_scanned_and_confirmed_like_any_shadow_one(
    session_factory: sessionmaker[Session],
) -> None:
    ticker = httpx.Response(200, json={"symbol": "BTCUSDT", "price": "1885.10000000"})
    strategy_id, now = scan_a_fresh_drop_for_a_new_shadow_strategy(
        session_factory, datetime(2026, 10, 1, tzinfo=UTC), ticker, observed_from_paper
    )

    with session_factory.begin() as session:
        (signal,) = session.scalars(select(Signal).where(Signal.strategy_id == strategy_id))
        assert (signal.mode, signal.status, signal.decided_at) == ("shadow", "confirmed", now)
        position = session.scalars(select(Position).where(Position.signal_id == signal.id)).one()
        assert (position.mode, position.status) == ("shadow", "open")
        assert strategy_id in {
            book.account.strategy_id for book in account_books(session, "shadow")
        }
        assert strategy_id not in {
            book.account.strategy_id for book in account_books(session, "paper")
        }


def test_track_record_counts_wins_losses_and_the_profit_factor() -> None:
    record = shadow_track_record(
        [Decimal("10"), Decimal("-5"), Decimal("3"), Decimal("-2"), Decimal("0")],
        open_position_count=1,
    )

    assert (record.closed_trade_count, record.win_count, record.loss_count) == (5, 2, 2)
    assert record.realized_pnl_total == Decimal("6")
    assert record.profit_factor == Decimal(13) / Decimal(7)
    assert record.open_position_count == 1
    assert not record.ready_for_review


def test_track_record_without_losses_has_no_finite_profit_factor_and_review_starts_at_30() -> None:
    winners_only = shadow_track_record([Decimal("1")] * 29, open_position_count=0)
    assert (winners_only.profit_factor, winners_only.ready_for_review) == (None, False)
    assert shadow_track_record([Decimal("1")] * 30, open_position_count=0).ready_for_review
    assert shadow_track_record([], open_position_count=0).profit_factor is None
