"""Whole scanner passes on the scratch database: heartbeat rows, signals end to end, failure.

Binance is an httpx.MockTransport; tests/test_scanner.py has the same fake in detail.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import HotCandle, ScannerRun, Signal
from engine.db.research import add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.db.trading import live_strategies
from engine.notify.telegram import TelegramNotifier
from engine.scanner import run as scanner_run
from engine.scanner.run import run_scan
from engine.settings import MarketConfig, Settings
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

MARKET_CONFIG = MarketConfig.load(Path(__file__).resolve().parents[1] / "config" / "market.toml")
# Telegram off whatever the developer's .env says: a test pass must never message anyone.
SETTINGS = Settings(paper_equity_usdt=Decimal("200"), telegram_chat_id=None)
SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
FOUR_HOURS = timedelta(hours=4)


def refusing_binance() -> httpx.Client:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no Binance request expected, got {request.url}")

    return httpx.Client(transport=httpx.MockTransport(refuse))


def binance_serving_one_bucket(bucket_open: datetime, last_close: str) -> httpx.Client:
    """240 flat 1m klines at 2000 whose final minute closes at last_close."""
    rows: list[list[object]] = []
    for index in range(240):
        open_milliseconds = milliseconds_from_datetime(bucket_open + timedelta(minutes=index))
        close = last_close if index == 239 else "2000.00000000"
        low = last_close if index == 239 else "2000.00000000"
        rows.append(
            [open_milliseconds, "2000.00000000", "2000.00000000", low, close, "1.00000000",
             open_milliseconds + 59_999, "0", 1, "0", "0", "0"]
        )  # fmt: skip

    def handle(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["startTime"])
        end = int(request.url.params["endTime"])
        limit = int(request.url.params["limit"])
        return httpx.Response(
            200, json=[row for row in rows if start <= int(str(row[0])) <= end][:limit]
        )

    return httpx.Client(transport=httpx.MockTransport(handle))


def scanner_runs_started_at(session: Session, started_at: datetime) -> list[ScannerRun]:
    return list(session.scalars(select(ScannerRun).where(ScannerRun.started_at == started_at)))


def test_a_pass_without_live_strategies_still_records_an_ok_run(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        for strategy in live_strategies(session):
            set_strategy_status(session, strategy.id, "paused", actor="user")
    now = datetime(2026, 11, 5, 9, 1, 7, tzinfo=UTC)

    with refusing_binance() as client:
        outcome = run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)

    # signals_expired is left out: pending signals of other tests may legitimately expire.
    assert (
        outcome.candles_added,
        outcome.signals_created,
        outcome.positions_closed,
        outcome.strategies_evaluated,
    ) == (0, 0, 0, 0)
    with session_factory.begin() as session:
        (row,) = scanner_runs_started_at(session, now)
        assert (row.status, row.strategies_evaluated, row.signals_created, row.error) == (
            "ok", 0, 0, None,
        )  # fmt: skip
        assert row.candle_open_time == datetime(2026, 11, 5, 8, tzinfo=UTC)


def test_a_pass_turns_a_freshly_closed_drop_into_one_pending_signal(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    first_open = datetime(2026, 6, 1, tzinfo=UTC)
    stored_bars = 299
    bucket_open = first_open + stored_bars * FOUR_HOURS
    now = bucket_open + FOUR_HOURS + timedelta(minutes=1, seconds=12)
    with session_factory.begin() as session:
        for index in range(stored_bars):
            session.add(
                HotCandle(
                    symbol="BTCUSDT", timeframe="4h", open_time=first_open + index * FOUR_HOURS,
                    open=Decimal("2000"), high=Decimal("2000"), low=Decimal("2000"),
                    close=Decimal("2000"), volume=Decimal("1"),
                )
            )  # fmt: skip
        hypothesis = create_hypothesis(
            session, source="human", title="run e2e", rationale="plumbing", success_criteria={}
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        strategy_id = set_strategy_status(
            session, strategy.id, "live", actor="user", paper_test=True
        ).id

    telegram_messages: list[str] = []

    def record_telegram(request: httpx.Request) -> httpx.Response:
        telegram_messages.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 5150}})

    notifier = TelegramNotifier(
        bot_token=SecretStr("test-token"),
        chat_id="42",
        public_url=None,
        transport=httpx.MockTransport(record_telegram),
    )
    monkeypatch.setattr(scanner_run, "telegram_notifier_from_settings", lambda _: notifier)

    with binance_serving_one_bucket(bucket_open, "1880.00000000") as client:
        first = run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)
        second = run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)

    assert (first.candles_added, first.signals_created) == (1, 1)
    # Once: the second pass finds the signal already recorded and announces nothing.
    assert [message.splitlines()[0] for message in telegram_messages] == [
        "📝 <b>BTCUSDT</b> · paper"
    ]
    assert first.strategies_evaluated >= 1
    assert second.signals_created == 0
    with session_factory.begin() as session:
        (signal,) = session.scalars(select(Signal).where(Signal.strategy_id == strategy_id))
        assert (signal.status, signal.mode, signal.signal_candle_open_time) == (
            "pending", "paper", bucket_open,
        )  # fmt: skip
        assert signal.reference_price == Decimal("1880")
        # Recorded for marking the message once the signal is decided.
        assert (signal.telegram_message_id, signal.telegram_marked_outcome) == (5150, None)
        assert signal.stop_price == Decimal("1823.60")
        # The fresh paper account's 200 at equity_fraction 1.0, at the expected fill
        # 1880 * 1.0005 = 1880.94 with the entry fee: 200 / 1.001 / 1880.94, rounded down.
        assert signal.proposed_quantity == Decimal("0.10622359")
        assert signal.proposed_notional == Decimal("0.10622359") * Decimal("1880.94")
        statuses = [row.status for row in scanner_runs_started_at(session, now)]
        assert statuses == ["ok", "ok"]
        set_strategy_status(session, strategy_id, "paused", actor="user")


def test_a_failing_stage_is_recorded_as_a_failed_run_and_re_raised(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_stage(session: Session) -> list[tuple[str, str]]:
        raise RuntimeError("stage exploded")

    monkeypatch.setattr(scanner_run, "needed_candle_pairs", broken_stage)
    now = datetime(2026, 11, 5, 10, 1, 3, tzinfo=UTC)

    with refusing_binance() as client, pytest.raises(RuntimeError, match="stage exploded"):
        run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)

    with session_factory.begin() as session:
        (row,) = scanner_runs_started_at(session, now)
        assert row.status == "failed"
        assert row.error == "RuntimeError: stage exploded"
        assert row.strategies_evaluated == 0


def test_a_failing_forward_metrics_capture_leaves_the_pass_ok(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_capture(*arguments: object, **keywords: object) -> int:
        raise RuntimeError("database refused the forward log")

    monkeypatch.setattr(scanner_run, "capture_forward_metrics", broken_capture)
    with session_factory.begin() as session:
        for strategy in live_strategies(session):
            set_strategy_status(session, strategy.id, "paused", actor="user")
    now = datetime(2026, 11, 5, 11, 1, 9, tzinfo=UTC)

    with refusing_binance() as client:
        outcome = run_scan(session_factory, client, MARKET_CONFIG, SETTINGS, now=now)

    assert outcome.forward_metrics_captured == 0
    with session_factory.begin() as session:
        (row,) = scanner_runs_started_at(session, now)
        assert (row.status, row.error) == ("ok", None)
