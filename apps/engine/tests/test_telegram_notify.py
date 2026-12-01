"""Telegram notifier: exact message texts, the disabled default, sends and edits that fail
without raising or leaking the token, and which scanner signals are announced.

Telegram is an httpx.MockTransport throughout; nothing reaches the network.
"""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr
from structlog.testing import capture_logs

from engine.notify.telegram import (
    TelegramNotifier,
    live_externally_reduced_message,
    live_halt_message,
    live_unknown_order_message,
    signal_created_message,
    signal_marked_message,
    telegram_notifier_from_settings,
)
from engine.scanner.evaluate import SignalDraft
from engine.scanner.run import notify_signals_created
from engine.settings import Settings
from engine.trading.paper import TradingMode

BOT_TOKEN = "123456:bot-token-that-must-never-be-logged"
PUBLIC_URL = "https://161-35-83-87.sslip.io"
EXPIRES_AT = datetime(2026, 11, 10, 14, 5, tzinfo=UTC)


def recording_notifier(sent: list[httpx.Request]) -> TelegramNotifier:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 700 + len(sent)}})

    return TelegramNotifier(
        bot_token=SecretStr(BOT_TOKEN),
        chat_id="42",
        public_url=PUBLIC_URL,
        transport=httpx.MockTransport(handle),
    )


def failing_notifier(handle: httpx.MockTransport) -> TelegramNotifier:
    return TelegramNotifier(
        bot_token=SecretStr(BOT_TOKEN), chat_id="42", public_url=None, transport=handle
    )


def draft(symbol: str) -> SignalDraft:
    return SignalDraft(
        symbol=symbol,
        timeframe="4h",
        signal_candle_open_time=datetime(2026, 11, 10, 8, tzinfo=UTC),
        reference_price=Decimal("1880"),
        proposed_quantity=Decimal("0.1"),
        proposed_notional=Decimal("188"),
        stop_price=Decimal("1823.60"),
        take_profit_price=None,
        expires_at=EXPIRES_AT,
    )


def test_a_paper_signal_message_links_to_the_signals_page() -> None:
    message = signal_created_message("BTCUSDT", "mean reversion", "paper", EXPIRES_AT, PUBLIC_URL)

    assert message == (
        "📝 <b>BTCUSDT</b> · paper\n"
        "Strategy: mean reversion\n"
        "Valid until 14:05 UTC\n"
        "https://161-35-83-87.sslip.io/signals"
    )


def test_a_live_signal_message_escapes_html_and_has_no_link_without_a_public_url() -> None:
    message = signal_created_message("ETHUSDT", "dip <4h> & bounce", "live", EXPIRES_AT, None)

    assert message == (
        "🔴 <b>ETHUSDT</b> · live\nStrategy: dip &lt;4h&gt; &amp; bounce\nValid until 14:05 UTC"
    )


def test_a_live_halt_message_carries_the_escaped_reason() -> None:
    assert live_halt_message("exit: <timeout> & retry") == (
        "⚠️ <b>Live trading halted</b>\n"
        "exit: &lt;timeout&gt; &amp; retry\n"
        "Check the exchange and the audit trail, then: engine live resume-after-halt"
    )


def test_account_findings_messages_escape_what_came_from_the_exchange() -> None:
    unknown = live_unknown_order_message("BTCUSDT", "<web>", "sell", "LIMIT", Decimal("0.0001"))
    assert "BTCUSDT sell LIMIT 0.0001 (client id &lt;web&gt;)" in unknown
    assert "leaves it alone" in unknown
    shrunk = live_externally_reduced_message(
        "BTCUSDT", Decimal("0.0003"), Decimal("0.00031"), False
    )
    assert "0.0003 sold on the exchange; 0.00031 remain, re-protected" in shrunk
    closed = live_externally_reduced_message("BTCUSDT", Decimal("0.00031"), Decimal(0), True)
    assert "the position is closed" in closed


@pytest.mark.parametrize(
    ("bot_token", "chat_id"),
    [(None, None), (BOT_TOKEN, None), (None, "42"), ("", "42"), (BOT_TOKEN, "")],
)
def test_the_notifier_is_disabled_unless_both_token_and_chat_id_are_set(
    bot_token: str | None, chat_id: str | None
) -> None:
    settings = Settings(
        _env_file=None,
        telegram_bot_token=None if bot_token is None else SecretStr(bot_token),
        telegram_chat_id=chat_id,
        public_url=PUBLIC_URL,
    )

    assert telegram_notifier_from_settings(settings) is None


def test_the_notifier_is_enabled_by_token_and_chat_id_and_drops_a_trailing_slash() -> None:
    settings = Settings(
        _env_file=None,
        telegram_bot_token=SecretStr(BOT_TOKEN),
        telegram_chat_id="42",
        public_url=f"{PUBLIC_URL}/",
    )

    notifier = telegram_notifier_from_settings(settings)

    assert notifier is not None
    assert (notifier.chat_id, notifier.public_url) == ("42", PUBLIC_URL)


def test_send_posts_an_html_message_without_link_previews() -> None:
    sent: list[httpx.Request] = []

    recording_notifier(sent).send("<b>hello</b>")

    (request,) = sent
    assert str(request.url) == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    assert json.loads(request.content) == {
        "chat_id": "42",
        "text": "<b>hello</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


def test_a_transport_failure_is_logged_without_the_token_and_never_raised() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    with capture_logs() as logs:
        failing_notifier(httpx.MockTransport(refuse)).send("text")

    (failure,) = [entry for entry in logs if entry["event"] == "telegram_send_failed"]
    assert failure["error"] == (
        "ConnectError: cannot reach https://api.telegram.org/bot<redacted>/sendMessage"
    )
    assert BOT_TOKEN not in repr(logs)


def test_a_rejected_message_is_logged_with_telegrams_description_and_never_raised() -> None:
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    with capture_logs() as logs:
        failing_notifier(httpx.MockTransport(reject)).send("text")

    (failure,) = [entry for entry in logs if entry["event"] == "telegram_send_failed"]
    assert "HTTP 400" in failure["error"]
    assert "chat not found" in failure["error"]


@pytest.mark.parametrize(("mode", "expected_messages"), [("paper", 2), ("live", 2), ("shadow", 0)])
def test_the_scanner_announces_paper_and_live_signals_but_never_shadow_ones(
    mode: TradingMode, expected_messages: int
) -> None:
    sent: list[httpx.Request] = []

    first_id, second_id = uuid.uuid4(), uuid.uuid4()

    message_ids = notify_signals_created(
        recording_notifier(sent),
        "mean reversion",
        mode,
        [(first_id, draft("BTCUSDT")), (second_id, draft("ETHUSDT"))],
    )

    texts = [json.loads(request.content)["text"] for request in sent]
    assert len(texts) == expected_messages
    assert all(f"· {mode}" in text for text in texts)
    assert message_ids == ({} if mode == "shadow" else {first_id: 701, second_id: 702})


def test_send_returns_the_message_id_telegram_assigned() -> None:
    sent: list[httpx.Request] = []

    assert recording_notifier(sent).send_returning_message_id("text") == 701


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"}),
        httpx.Response(200, json={"ok": True}),
        httpx.Response(200, text="<html>proxy error</html>"),
    ],
)
def test_send_returns_no_message_id_when_telegram_gives_none(answer: httpx.Response) -> None:
    notifier = failing_notifier(httpx.MockTransport(lambda request: answer))

    assert notifier.send_returning_message_id("text") is None


def test_edit_rewrites_the_message_in_place_as_html() -> None:
    sent: list[httpx.Request] = []

    assert recording_notifier(sent).edit(55, "<b>done</b>") == "edited"

    (request,) = sent
    assert str(request.url) == f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
    assert json.loads(request.content) == {
        "chat_id": "42",
        "message_id": 55,
        "text": "<b>done</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (
            "Bad Request: message is not modified: specified new message content and reply"
            " markup are exactly the same as a current content and reply markup of the message",
            "edited",
        ),
        ("Bad Request: message to edit not found", "uneditable"),
        ("Bad Request: message can't be edited", "uneditable"),
        ("Too Many Requests: retry after 5", "failed"),
    ],
)
def test_edit_reads_telegrams_refusals(description: str, expected: str) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": description})

    assert failing_notifier(httpx.MockTransport(refuse)).edit(55, "text") == expected


def test_a_failed_edit_is_logged_without_the_token_and_never_raised() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    with capture_logs() as logs:
        outcome = failing_notifier(httpx.MockTransport(refuse)).edit(55, "text")

    assert outcome == "failed"
    (failure,) = [entry for entry in logs if entry["event"] == "telegram_edit_failed"]
    assert failure["error"] == (
        "ConnectError: cannot reach https://api.telegram.org/bot<redacted>/editMessageText"
    )
    assert BOT_TOKEN not in repr(logs)


def test_a_marked_signal_message_puts_the_outcome_and_decision_time_first() -> None:
    created = signal_created_message("BTCUSDT", "mean reversion", "live", EXPIRES_AT, None)
    decided_at = datetime(2026, 11, 10, 12, 7, 59, tzinfo=UTC)

    assert signal_marked_message(created, "confirmed", decided_at) == (
        "✅ BOUGHT · 12:07 UTC\n🔴 <b>BTCUSDT</b> · live\nStrategy: mean reversion\n"
        "Valid until 14:05 UTC"
    )
    assert signal_marked_message(created, "skipped", decided_at).startswith(
        "✖ SKIPPED · 12:07 UTC\n🔴"
    )
    assert signal_marked_message(created, "expired", decided_at).startswith("⌛ EXPIRED\n🔴")
