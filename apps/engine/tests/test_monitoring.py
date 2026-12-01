"""Monitoring and operations (fix wave 2): live deposits and the deposit-adjusted peak, the
live dashboard's availability, the scanner dead-man check.

The database tests use the scratch krok_test database from tests/conftest.py (skipped when
Postgres is not up); each starts from empty deposit, snapshot and scanner-run tables. Telegram
is a recording mock transport; no network anywhere.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from engine import cli
from engine.api.app import create_app
from engine.db.models import AccountSnapshot, AuditEvent, LiveDeposit, ScannerRun
from engine.notify.telegram import TelegramNotifier
from engine.release import read_release_file
from engine.scanner.heartbeat import check_scanner_heartbeat, scanner_heartbeat_problem
from engine.settings import Settings
from engine.trading.live import deposit_adjusted_peak_equity

NOW = datetime(2026, 11, 10, 12, 30, tzinfo=UTC)
NINETY_MINUTES = timedelta(minutes=90)


@pytest.fixture
def monitoring_db(session_factory: sessionmaker[Session]) -> sessionmaker[Session]:
    with session_factory.begin() as session:
        for table in (LiveDeposit, AccountSnapshot, ScannerRun):
            session.execute(delete(table))
    return session_factory


def recording_notifier(sent: list[str]) -> TelegramNotifier:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    return TelegramNotifier(
        bot_token=SecretStr("123:token"),
        chat_id="42",
        public_url=None,
        transport=httpx.MockTransport(handle),
    )


def scanner_run(started_at: datetime, status: str = "ok", error: str | None = None) -> ScannerRun:
    return ScannerRun(
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=40),
        candle_open_time=started_at - timedelta(hours=1, minutes=1),
        status=status,
        strategies_evaluated=1,
        signals_created=0,
        error=error,
    )


def live_snapshot(taken_at: datetime, equity: str) -> AccountSnapshot:
    return AccountSnapshot(
        mode="live",
        taken_at=taken_at,
        balances={"USDT": {"free": equity, "locked": "0"}},
        total_value_usdt=Decimal(equity),
    )


def test_heartbeat_problem_names_silence_before_failure() -> None:
    fresh = NOW - timedelta(minutes=29)
    stale = NOW - timedelta(minutes=91)

    assert scanner_heartbeat_problem(None, now=NOW, maximum_age=NINETY_MINUTES) == (
        "no scanner pass has ever been recorded"
    )
    assert (
        scanner_heartbeat_problem(scanner_run(fresh), now=NOW, maximum_age=NINETY_MINUTES) is None
    )
    assert scanner_heartbeat_problem(
        scanner_run(stale, "failed", "boom"), now=NOW, maximum_age=NINETY_MINUTES
    ) == ("scanner silent since 2026-11-10 10:59 UTC (91 min ago, limit 90 min)")
    assert scanner_heartbeat_problem(
        scanner_run(fresh, "failed", "RuntimeError: Binance gave up"),
        now=NOW,
        maximum_age=NINETY_MINUTES,
    ) == ("the scanner's last pass (2026-11-10 12:01 UTC) failed: RuntimeError: Binance gave up")
    # Exactly at the limit is still alive.
    at_limit = scanner_run(NOW - NINETY_MINUTES)
    assert scanner_heartbeat_problem(at_limit, now=NOW, maximum_age=NINETY_MINUTES) is None


def test_heartbeat_reads_the_newest_pass_and_alerts_only_when_it_is_stale(
    monitoring_db: sessionmaker[Session],
) -> None:
    sent: list[str] = []
    notifier = recording_notifier(sent)
    with monitoring_db.begin() as session:
        session.add(scanner_run(NOW - timedelta(hours=3), "failed", "old failure"))
        session.add(scanner_run(NOW - timedelta(minutes=29)))

    assert (
        check_scanner_heartbeat(monitoring_db, notifier, now=NOW, maximum_age=NINETY_MINUTES)
        is None
    )
    assert sent == []

    problem = check_scanner_heartbeat(
        monitoring_db, notifier, now=NOW + timedelta(hours=2), maximum_age=NINETY_MINUTES
    )

    assert problem is not None and problem.startswith("scanner silent since 2026-11-10 12:01 UTC")
    (message,) = sent
    assert "Scanner heartbeat failed" in message and "12:01 UTC" in message


def test_heartbeat_command_alerts_and_exits_1_when_the_database_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead database is a dead scanner: the dead-man must not die with it."""
    sent: list[str] = []
    monkeypatch.setenv("KROK_DATABASE_URL", "postgresql+psycopg://krok:krok@127.0.0.1:1/krok")
    monkeypatch.setattr(
        cli, "telegram_notifier_from_settings", lambda settings: recording_notifier(sent)
    )

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["scanner", "heartbeat-check", "--max-age-minutes", "90"])

    assert exit_info.value.code == 1
    (message,) = sent
    assert "cannot read the database: OperationalError" in message


def test_deposits_are_recorded_by_the_cli_audited_and_net_of_withdrawals(
    monitoring_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_connect_to_database", lambda database_url: monitoring_db)

    cli.main(["live", "deposit", "--amount", "300", "--note", "initial funding"])
    cli.main(["live", "deposit", "--amount", "-50.5", "--note", "profit taken"])
    with pytest.raises(SystemExit):
        cli.main(["live", "deposit", "--amount", "0"])

    with monitoring_db.begin() as session:
        deposits = session.scalars(select(LiveDeposit).order_by(LiveDeposit.amount)).all()
        assert [(deposit.amount, deposit.note) for deposit in deposits] == [
            (Decimal("-50.5"), "profit taken"),
            (Decimal("300"), "initial funding"),
        ]
        audited = session.scalars(
            select(AuditEvent.payload).where(
                AuditEvent.entity_id.in_([deposit.id for deposit in deposits]),
                AuditEvent.event_type == "live_deposit_recorded",
            )
        ).all()
        assert sorted(payload["amount"] for payload in audited) == ["-50.5", "300"]


def test_peak_equity_is_restated_by_the_deposits_recorded_after_each_snapshot(
    monitoring_db: sessionmaker[Session],
) -> None:
    """Snapshots 300 then 250 (a loss); +100 deposited, then 50 withdrawn. Restated in
    today's money: 300 + 100 - 50 = 350 and 250 + 100 - 50 = 300, so the peak is 350, not
    the raw 300 that the deposit would hide a drawdown behind."""
    t0 = NOW - timedelta(days=3)
    with monitoring_db.begin() as session:
        assert deposit_adjusted_peak_equity(session) is None
        session.add(LiveDeposit(amount=Decimal(300), recorded_at=t0, note="funding"))
        session.add(live_snapshot(t0 + timedelta(hours=1), "300"))
        session.add(live_snapshot(t0 + timedelta(hours=2), "250"))
        session.add(
            LiveDeposit(amount=Decimal(100), recorded_at=t0 + timedelta(hours=3), note=None)
        )
        session.add(
            LiveDeposit(amount=Decimal(-50), recorded_at=t0 + timedelta(hours=4), note=None)
        )

    with monitoring_db.begin() as session:
        assert deposit_adjusted_peak_equity(session) == Decimal(350)


@pytest.fixture
def api_client(monitoring_db: sessionmaker[Session], tmp_path: Path) -> Iterator[TestClient]:
    bind = monitoring_db.kw["bind"]
    settings = Settings(
        _env_file=None,
        database_url=bind.url.render_as_string(hide_password=False),
        release_file=tmp_path / "RELEASE",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def test_the_live_tab_appears_with_the_first_deposit_and_shows_no_invented_equity(
    monitoring_db: sessionmaker[Session], api_client: TestClient
) -> None:
    assert api_client.get("/v1/dashboard/modes").json() == {"modes": ["paper", "shadow"]}
    with monitoring_db.begin() as session:
        session.add(LiveDeposit(amount=Decimal(300), recorded_at=NOW, note="funding"))

    assert api_client.get("/v1/dashboard/modes").json()["modes"][-1] == "live"
    summary = api_client.get("/v1/dashboard/summary", params={"mode": "live"}).json()
    assert summary["deposits_total"] == "300"
    # No snapshot yet: the equity is unknown, so is the trading PnL built on it.
    for unknown in ("as_of", "equity", "free_cash", "committed", "trading_pnl"):
        assert summary[unknown] is None


def test_release_file_parsing(tmp_path: Path) -> None:
    release_file = tmp_path / "RELEASE"
    assert read_release_file(release_file) is None

    release_file.write_text("commit=abc123\ndirty=false\ndeployed_at=2026-11-10T12:30:00Z\n")
    record = read_release_file(release_file)
    assert record is not None
    assert (record.commit, record.dirty, record.deployed_at) == ("abc123", False, NOW)

    release_file.write_text("commit=abc123\n")
    assert read_release_file(release_file) is None
