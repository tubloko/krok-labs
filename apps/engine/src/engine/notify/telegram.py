"""Telegram messages to the user: new paper and live signals, live halts, what the live
pass found on the account outside the engine (unknown orders, outside sales), and the
scanner dead-man alert (engine.scanner.heartbeat). A signal's announcement is later
edited in place to show its outcome (engine.notify.signal_messages).

Fire-and-forget (docs/decisions.md, 2026-11-10): one attempt, no retries, and a failure
is logged and swallowed, so a notification can never fail a scanner pass. Domain rule 11
governs trading, not this side channel. Disabled unless both the bot token and the chat
id are set, so development machines stay silent.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from html import escape
from typing import Final, Literal

import httpx
import structlog
from pydantic import SecretStr

from engine.settings import Settings

logger = structlog.get_logger()

TELEGRAM_API_BASE_URL: Final = "https://api.telegram.org"
SEND_TIMEOUT_SECONDS: Final = 10.0
# Telegram's own error descriptions are short; this only bounds a misbehaving proxy page.
LOGGED_RESPONSE_CHARACTERS: Final = 300
REDACTED_TOKEN: Final = "<redacted>"

NotifiedSignalMode = Literal["paper", "live"]
SIGNAL_MODE_EMOJI: Final[dict[NotifiedSignalMode, str]] = {"paper": "📝", "live": "🔴"}

# uneditable: Telegram will never accept an edit of that message (deleted, or too old to
# edit), so asking again is pointless.
EditOutcome = Literal["edited", "uneditable", "failed"]
# Telegram's 400 descriptions. An identical edit (two writers marking the same outcome)
# is refused as "not modified": the message already says what was meant.
NOT_MODIFIED_DESCRIPTION: Final = "message is not modified"
UNEDITABLE_DESCRIPTIONS: Final = ("message to edit not found", "message can't be edited")

SignalOutcome = Literal[
    "confirmed", "skipped", "expired", "skipped_insufficient_cash", "rejected_by_risk"
]
SIGNAL_OUTCOME_LABELS: Final[dict[SignalOutcome, str]] = {
    "confirmed": "✅ BOUGHT",
    "skipped": "✖ SKIPPED",
    "expired": "⌛ EXPIRED",
    "skipped_insufficient_cash": "✖ NOT BOUGHT (insufficient cash)",
    "rejected_by_risk": "✖ NOT BOUGHT (denied by risk limits)",
}


@dataclass(frozen=True)
class _TelegramReply:
    # The response's "result" field on success; failure is the redacted reason otherwise.
    result: object
    failure: str | None


@dataclass(frozen=True)
class TelegramNotifier:
    bot_token: SecretStr
    chat_id: str
    # The web app's public origin without a trailing slash; None sends no links.
    public_url: str | None
    transport: httpx.BaseTransport | None = None

    def send(self, text: str) -> None:
        self.send_returning_message_id(text)

    def send_returning_message_id(self, text: str) -> int | None:
        """The sent message's Telegram id, or None when the send failed (logged)."""
        reply = self._call("sendMessage", {"chat_id": self.chat_id, "text": text})
        if reply.failure is not None:
            logger.error("telegram_send_failed", error=reply.failure)
            return None
        logger.info("telegram_message_sent")
        message_id = reply.result.get("message_id") if isinstance(reply.result, dict) else None
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            logger.warning("telegram_message_id_missing")
            return None
        return message_id

    def edit(self, message_id: int, text: str) -> EditOutcome:
        reply = self._call(
            "editMessageText",
            {"chat_id": self.chat_id, "message_id": message_id, "text": text},
        )
        if reply.failure is None or NOT_MODIFIED_DESCRIPTION in reply.failure:
            logger.info("telegram_message_edited", message_id=message_id)
            return "edited"
        if any(description in reply.failure for description in UNEDITABLE_DESCRIPTIONS):
            logger.warning(
                "telegram_message_uneditable", message_id=message_id, error=reply.failure
            )
            return "uneditable"
        logger.error("telegram_edit_failed", message_id=message_id, error=reply.failure)
        return "failed"

    def _call(self, method: str, body: dict[str, object]) -> _TelegramReply:
        try:
            with httpx.Client(transport=self.transport, timeout=SEND_TIMEOUT_SECONDS) as client:
                response = client.post(
                    f"{TELEGRAM_API_BASE_URL}/bot{self.bot_token.get_secret_value()}/{method}",
                    json={**body, "parse_mode": "HTML", "disable_web_page_preview": True},
                )
                if not response.is_success:
                    return _TelegramReply(
                        result=None,
                        failure=self._without_token(
                            f"HTTP {response.status_code}: "
                            f"{response.text[:LOGGED_RESPONSE_CHARACTERS]}"
                        ),
                    )
                payload: object = response.json()
        # Deliberately broad: whatever goes wrong here must not reach the scanner pass or
        # the API request that triggered the message.
        except Exception as error:
            # httpx puts the request URL, and so the token, into some error messages.
            return _TelegramReply(
                result=None, failure=self._without_token(f"{type(error).__name__}: {error}")
            )
        return _TelegramReply(
            result=payload.get("result") if isinstance(payload, dict) else None, failure=None
        )

    def _without_token(self, text: str) -> str:
        token = self.bot_token.get_secret_value()
        return text.replace(token, REDACTED_TOKEN) if token else text


def telegram_notifier_from_settings(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> TelegramNotifier | None:
    """None (notifications disabled) unless both the bot token and the chat id are set."""
    bot_token = settings.telegram_bot_token
    if bot_token is None or not bot_token.get_secret_value() or not settings.telegram_chat_id:
        return None
    public_url = (settings.public_url or "").rstrip("/") or None
    return TelegramNotifier(
        bot_token=bot_token,
        chat_id=settings.telegram_chat_id,
        public_url=public_url,
        transport=transport,
    )


def signal_created_message(
    symbol: str,
    strategy_name: str,
    mode: NotifiedSignalMode,
    expires_at: datetime,
    public_url: str | None,
) -> str:
    lines = [
        f"{SIGNAL_MODE_EMOJI[mode]} <b>{escape(symbol)}</b> · {mode}",
        f"Strategy: {escape(strategy_name)}",
        f"Valid until {expires_at.astimezone(UTC):%H:%M} UTC",
    ]
    if public_url is not None:
        lines.append(escape(f"{public_url}/signals"))
    return "\n".join(lines)


def signal_marked_message(
    created_message: str, outcome: SignalOutcome, decided_at: datetime
) -> str:
    """The announcement under a first line with the outcome, so a handled signal is told
    apart in the chat list's one-line preview. An expiry has no decision time worth
    showing: the message already says until when the signal was valid."""
    label = SIGNAL_OUTCOME_LABELS[outcome]
    status_line = (
        label if outcome == "expired" else f"{label} · {decided_at.astimezone(UTC):%H:%M} UTC"
    )
    return f"{status_line}\n{created_message}"


def live_halt_message(reason: str) -> str:
    return "\n".join(
        [
            "⚠️ <b>Live trading halted</b>",
            escape(reason),
            "Check the exchange and the audit trail, then: engine live resume-after-halt",
        ]
    )


def live_unknown_order_message(
    symbol: str, client_order_id: str, side: str, order_type: str, quantity: Decimal
) -> str:
    return "\n".join(
        [
            "⚠️ <b>Unknown order on the live account</b>",
            escape(f"{symbol} {side} {order_type} {quantity} (client id {client_order_id})"),
            "The engine did not place it and leaves it alone; cancel it on Binance if unwanted.",
        ]
    )


def live_externally_reduced_message(
    symbol: str, reduced_quantity: Decimal, remaining_quantity: Decimal, closed: bool
) -> str:
    outcome = "the position is closed" if closed else f"{remaining_quantity} remain, re-protected"
    return "\n".join(
        [
            "⚠️ <b>Live position sold outside the engine</b>",
            escape(f"{symbol}: {reduced_quantity} sold on the exchange; {outcome}"),
        ]
    )


def scanner_heartbeat_message(problem: str) -> str:
    return "\n".join(
        [
            "🚨 <b>Scanner heartbeat failed</b>",
            escape(problem),
            "On the server: docker compose ... ps, then logs --tail=200 scanner",
        ]
    )
