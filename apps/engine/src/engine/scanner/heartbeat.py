"""Dead-man check of the scanner (fix wave 2): `engine scanner heartbeat-check`.

Every scanner pass records a scanner_runs row, failed passes included; this check reads the
newest one from OUTSIDE the scanner (a one-shot container started by host cron), so a
scanner that died, hangs or keeps failing is noticed even though it can no longer say so
itself. The problem is sent to Telegram when configured and the command exits non-zero.
"""

from datetime import UTC, datetime, timedelta
from typing import Final

import structlog
from sqlalchemy.orm import Session, sessionmaker

from engine.db.models import ScannerRun
from engine.db.trading import latest_scanner_run
from engine.notify.telegram import TelegramNotifier, scanner_heartbeat_message

logger = structlog.get_logger()

DEFAULT_MAXIMUM_AGE: Final = timedelta(minutes=90)
# Telegram messages are short; a pass error can be a long traceback-like text.
ERROR_CHARACTERS_IN_ALERT: Final = 300


def scanner_heartbeat_problem(
    newest_run: ScannerRun | None, *, now: datetime, maximum_age: timedelta
) -> str | None:
    """None when the newest pass is recent enough and succeeded; otherwise what is wrong.
    Silence wins over a failure: a stale failed pass is reported as silence."""
    if newest_run is None:
        return "no scanner pass has ever been recorded"
    age = now - newest_run.started_at
    if age > maximum_age:
        return (
            f"scanner silent since {_utc_text(newest_run.started_at)}"
            f" ({_minutes(age)} min ago, limit {_minutes(maximum_age)} min)"
        )
    if newest_run.status != "ok":
        error = (newest_run.error or "no error recorded")[:ERROR_CHARACTERS_IN_ALERT]
        return f"the scanner's last pass ({_utc_text(newest_run.started_at)}) failed: {error}"
    return None


def check_scanner_heartbeat(
    session_factory: sessionmaker[Session],
    notifier: TelegramNotifier | None,
    *,
    now: datetime,
    maximum_age: timedelta,
) -> str | None:
    """The problem found (already alerted when Telegram is configured), or None."""
    with session_factory() as session:
        newest_run = latest_scanner_run(session)
    problem = scanner_heartbeat_problem(newest_run, now=now, maximum_age=maximum_age)
    if problem is None:
        logger.info(
            "scanner_heartbeat_ok",
            newest_pass=None if newest_run is None else newest_run.started_at.isoformat(),
        )
        return None
    alert_scanner_heartbeat(notifier, problem)
    return problem


def alert_scanner_heartbeat(notifier: TelegramNotifier | None, problem: str) -> None:
    logger.error("scanner_heartbeat_failed", problem=problem)
    if notifier is None:
        logger.warning("scanner_heartbeat_alert_not_sent", reason="telegram not configured")
        return
    notifier.send(scanner_heartbeat_message(problem))


def _utc_text(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _minutes(duration: timedelta) -> int:
    return int(duration.total_seconds() // 60)
