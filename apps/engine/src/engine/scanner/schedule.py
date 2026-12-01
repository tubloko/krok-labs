"""The long-running scanner: a pass one minute after every hourly close, a daily prune.

Minute 1 of every UTC hour follows each 1h close and, every fourth hour, each 4h close;
a 4h strategy scanned at an off hour simply finds no new closed bar. A failed pass is
already recorded in scanner_runs by run_scan; the scheduler logs it and waits for the
next close instead of retrying, because the next pass re-reads everything it needs.
"""

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session, sessionmaker

from engine.exchange.adapter import ExchangeAdapter
from engine.scanner.hotcandles import prune_hot_candles
from engine.scanner.run import run_scan
from engine.settings import MarketConfig, Settings

logger = structlog.get_logger()

SCAN_MINUTE_PAST_HOUR = 1
PRUNE_HOUR_UTC = 0
PRUNE_MINUTE = 30
# A pass delayed past this (process suspended, laptop asleep) is dropped, not run late
# and stacked; the next hourly pass catches up because it reads from the stored tail.
MISFIRE_GRACE_SECONDS = 15 * 60


def start_scanner(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    market_config: MarketConfig,
    settings: Settings,
    exchange_adapter: ExchangeAdapter | None = None,
) -> None:
    scheduler = BlockingScheduler(timezone=UTC)
    job_defaults = {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": MISFIRE_GRACE_SECONDS,
    }
    scheduler.add_job(
        _logged(
            "scan",
            lambda: run_scan(
                session_factory,
                client,
                market_config,
                settings,
                now=_now(),
                exchange_adapter=exchange_adapter,
            ),
        ),
        CronTrigger(minute=SCAN_MINUTE_PAST_HOUR, timezone=UTC),
        id="scan",
        **job_defaults,
    )
    scheduler.add_job(
        _logged("prune", lambda: _prune(session_factory)),
        CronTrigger(hour=PRUNE_HOUR_UTC, minute=PRUNE_MINUTE, timezone=UTC),
        id="prune",
        **job_defaults,
    )
    logger.info(
        "scanner_started",
        scan_schedule=f"minute {SCAN_MINUTE_PAST_HOUR} of every hour UTC",
        prune_schedule=f"{PRUNE_HOUR_UTC:02d}:{PRUNE_MINUTE:02d} UTC daily",
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("scanner_stopped")


def _prune(session_factory: sessionmaker[Session]) -> int:
    with session_factory.begin() as session:
        return prune_hot_candles(session, now=_now())


def _logged(job_name: str, job: Callable[[], object]) -> Callable[[], None]:
    def run_and_log() -> None:
        try:
            result = job()
        except Exception as error:
            # The scheduler must outlive one failed pass; run_scan has recorded it already.
            logger.error(
                "scanner_job_failed", job=job_name, error=f"{type(error).__name__}: {error}"
            )
            return
        logger.info("scanner_job_finished", job=job_name, result=str(result))

    return run_and_log


def _now() -> datetime:
    return datetime.now(UTC)
