"""Marking signal announcements in Telegram, on the scratch krok_test database (skips when
Postgres is down): which decided signals a scanner pass marks, that each is marked once,
and that a failing Telegram leaves the rows unmarked for a later pass.

Telegram is an httpx.MockTransport; nothing reaches the network.
"""

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import Signal, Strategy
from engine.db.research import add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.notify.signal_messages import (
    mark_decided_signal_messages,
    mark_signal_message,
    record_signal_message_ids,
)
from engine.notify.telegram import TelegramNotifier
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import create_signal, expire_stale_signals, skip_signal

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
FOUR_HOURS = timedelta(hours=4)
FIRST_CANDLE_OPEN = datetime(2026, 11, 1, tzinfo=UTC)
PUBLIC_URL = "https://krok.example"


def telegram(handle: Callable[[httpx.Request], httpx.Response]) -> TelegramNotifier:
    return TelegramNotifier(
        bot_token=SecretStr("123:token"),
        chat_id="42",
        public_url=PUBLIC_URL,
        transport=httpx.MockTransport(handle),
    )


def recording_telegram(edits: list[dict[str, Any]]) -> TelegramNotifier:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/editMessageText")
        edits.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    return telegram(handle)


def unreachable_telegram(attempts: list[httpx.Request]) -> TelegramNotifier:
    def refuse(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ConnectError("telegram unreachable", request=request)

    return telegram(refuse)


def paper_strategy(session_factory: sessionmaker[Session], title: str) -> uuid.UUID:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title=title, rationale="marking", success_criteria={}
        )
        strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        return set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True).id


def announced_signal(
    session_factory: sessionmaker[Session],
    strategy_id: uuid.UUID,
    candle_index: int,
    *,
    message_id: int | None,
    symbol: str = "BTCUSDT",
) -> uuid.UUID:
    candle_open = FIRST_CANDLE_OPEN + candle_index * FOUR_HOURS
    with session_factory.begin() as session:
        signal = create_signal(
            session,
            strategy=session.get_one(Strategy, strategy_id),
            mode="paper",
            symbol=symbol,
            timeframe="4h",
            signal_candle_open_time=candle_open,
            reference_price=Decimal("100"),
            proposed_quantity=Decimal("0.35"),
            proposed_notional=Decimal("35"),
            stop_price=Decimal("97"),
            take_profit_price=None,
            expires_at=candle_open + 2 * FOUR_HOURS,
            actor="scanner",
        )
        assert signal is not None
        signal_id = signal.id
    if message_id is not None:
        record_signal_message_ids(session_factory, {signal_id: message_id})
    return signal_id


@pytest.fixture(autouse=True)
def no_announced_signals_of_other_tests(session_factory: sessionmaker[Session]) -> None:
    """A pass marks every eligible row in the database; each test sees only its own."""
    with session_factory.begin() as session:
        session.execute(update(Signal).values(telegram_message_id=None))


def marked_outcome(session_factory: sessionmaker[Session], signal_id: uuid.UUID) -> str | None:
    with session_factory() as session:
        return session.get_one(Signal, signal_id).telegram_marked_outcome


def test_a_pass_marks_each_decided_announced_signal_once_and_nothing_else(
    session_factory: sessionmaker[Session],
) -> None:
    strategy_id = paper_strategy(session_factory, "expiry marking")
    expired = announced_signal(session_factory, strategy_id, 0, message_id=101)
    skipped = announced_signal(session_factory, strategy_id, 1, message_id=102)
    silent = announced_signal(session_factory, strategy_id, 2, message_id=None)
    pending = announced_signal(session_factory, strategy_id, 9, message_id=104)
    now = FIRST_CANDLE_OPEN + 4 * FOUR_HOURS
    with session_factory.begin() as session:
        skip_signal(session, skipped, now=now - timedelta(hours=5, minutes=13), actor="user")
        assert expire_stale_signals(session, now=now, actor="scanner") == 2
    edits: list[dict[str, Any]] = []

    first = mark_decided_signal_messages(session_factory, recording_telegram(edits))
    second = mark_decided_signal_messages(session_factory, recording_telegram(edits))

    assert (first, second) == (2, 0)
    texts = {edit["message_id"]: edit["text"] for edit in edits}
    assert texts == {
        101: (
            "⌛ EXPIRED\n"
            "📝 <b>BTCUSDT</b> · paper\n"
            "Strategy: learning mean reversion\n"
            "Valid until 08:00 UTC\n"
            "https://krok.example/signals"
        ),
        102: (
            "✖ SKIPPED · 10:47 UTC\n"
            "📝 <b>BTCUSDT</b> · paper\n"
            "Strategy: learning mean reversion\n"
            "Valid until 12:00 UTC\n"
            "https://krok.example/signals"
        ),
    }
    assert [marked_outcome(session_factory, signal_id) for signal_id in (expired, skipped)] == [
        "expired",
        "skipped",
    ]
    assert marked_outcome(session_factory, silent) is None
    assert marked_outcome(session_factory, pending) is None
    # The API's own mark after the skip finds nothing left to do either.
    assert mark_signal_message(session_factory, recording_telegram(edits), skipped) is False
    assert len(edits) == 2


def test_an_unreachable_telegram_costs_one_attempt_and_leaves_the_rows_for_a_later_pass(
    session_factory: sessionmaker[Session],
) -> None:
    strategy_id = paper_strategy(session_factory, "telegram down")
    signal_ids = [
        announced_signal(session_factory, strategy_id, index, message_id=200 + index)
        for index in range(3)
    ]
    with session_factory.begin() as session:
        expire_stale_signals(session, now=FIRST_CANDLE_OPEN + 5 * FOUR_HOURS, actor="scanner")
    attempts: list[httpx.Request] = []

    assert mark_decided_signal_messages(session_factory, unreachable_telegram(attempts)) == 0

    assert len(attempts) == 1
    assert [marked_outcome(session_factory, signal_id) for signal_id in signal_ids] == [None] * 3
    edits: list[dict[str, Any]] = []
    assert mark_decided_signal_messages(session_factory, recording_telegram(edits), limit=2) == 2
    assert mark_decided_signal_messages(session_factory, recording_telegram(edits), limit=2) == 1
    assert sorted(edit["message_id"] for edit in edits) == [200, 201, 202]


def test_a_message_telegram_will_not_edit_is_recorded_as_marked_and_not_asked_again(
    session_factory: sessionmaker[Session],
) -> None:
    strategy_id = paper_strategy(session_factory, "deleted message")
    signal_id = announced_signal(session_factory, strategy_id, 0, message_id=300)
    with session_factory.begin() as session:
        skip_signal(session, signal_id, now=FIRST_CANDLE_OPEN + FOUR_HOURS, actor="user")
    attempts: list[httpx.Request] = []

    def message_gone(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        return httpx.Response(
            400, json={"ok": False, "description": "Bad Request: message to edit not found"}
        )

    assert mark_signal_message(session_factory, telegram(message_gone), signal_id) is True
    assert mark_decided_signal_messages(session_factory, telegram(message_gone)) == 0

    assert len(attempts) == 1
    assert marked_outcome(session_factory, signal_id) == "skipped"


def test_a_recorded_message_id_is_never_overwritten(
    session_factory: sessionmaker[Session],
) -> None:
    strategy_id = paper_strategy(session_factory, "message id once")
    signal_id = announced_signal(session_factory, strategy_id, 50, message_id=400)

    record_signal_message_ids(session_factory, {signal_id: 401})

    with session_factory() as session:
        assert session.get_one(Signal, signal_id).telegram_message_id == 400
