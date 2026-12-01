"""Engine HTTP API against the scratch krok_test database (skips when Postgres is down).

The Binance price lookup and the clock are dependency overrides: no network, no real time.
"""

import json
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, get_args

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session, sessionmaker

from engine.api.app import create_app
from engine.api.dependencies import (
    get_clock,
    get_exchange_adapter,
    get_price_lookup,
    get_risk_limits_loader,
)
from engine.api.schemas import PositionStatus, SignalStatus, TradingMode
from engine.db.live import active_live_halts, clear_live_halts, enable_live_trading
from engine.db.models import (
    HYPOTHESIS_STATUSES,
    POSITION_STATUSES,
    SIGNAL_STATUSES,
    TRADING_MODES,
    HotCandle,
    ScannerRun,
    Signal,
    Strategy,
)
from engine.db.research import add_strategy, create_hypothesis, set_hypothesis_status
from engine.db.shadow import SHADOW_ELIGIBLE_REJECTION_REASON, enroll_shadow
from engine.db.strategies import set_strategy_status
from engine.exchange.adapter import ExchangeError, OrderResult, SymbolFilters
from engine.notify.signal_messages import record_signal_message_ids
from engine.notify.telegram import TelegramNotifier
from engine.risk.limits import RiskLimits
from engine.settings import Settings
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import create_signal, open_paper_account, signal_expires_at

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
FOUR_HOURS = timedelta(hours=4)
SIGNAL_CANDLE_OPEN = datetime(2026, 11, 2, 0, tzinfo=UTC)
SIGNAL_EXPIRES_AT = signal_expires_at(SIGNAL_CANDLE_OPEN, "4h")
CONFIRMED_AT = SIGNAL_CANDLE_OPEN + FOUR_HOURS + timedelta(minutes=3)
MARKET_PRICE = Decimal("101.5")
# Exactly what 0.35 units cost at the 101.55075 fill (101.5 + 0.05% slippage) with the 0.1%
# entry fee: 0.35 * 101.55075 * 1.001. The spec trades equity_fraction 1.0 of it.
STARTING_CASH = Decimal("35.5783052625")

SIGNAL_MONEY_FIELDS = (
    "reference_price",
    "proposed_quantity",
    "proposed_notional",
    "stop_price",
    "take_profit_price",
)
POSITION_MONEY_FIELDS = (
    "quantity",
    "average_entry_price",
    "stop_price",
    "take_profit_price",
    "realized_pnl",
    "fees_total",
    "last_price",
    "unrealized_pnl",
)


class FakePrices:
    def __init__(self, price: Decimal) -> None:
        self.price = price
        self.requested_symbols: list[str] = []

    def __call__(self, symbol: str) -> Decimal:
        self.requested_symbols.append(symbol)
        return self.price


@pytest.fixture
def app(database_engine: Engine, tmp_path: Path) -> FastAPI:
    settings = Settings(
        _env_file=None,
        database_url=database_engine.url.render_as_string(hide_password=False),
        ai_monthly_budget_usd=Decimal("30"),
        release_file=tmp_path / "RELEASE",
    )
    return create_app(settings)


@pytest.fixture
def fake_prices(app: FastAPI) -> FakePrices:
    prices = FakePrices(MARKET_PRICE)
    app.dependency_overrides[get_price_lookup] = lambda: prices
    return prices


@pytest.fixture
def client(app: FastAPI, fake_prices: FakePrices) -> Iterator[TestClient]:
    set_clock(app, CONFIRMED_AT)
    with TestClient(app) as test_client:
        yield test_client


def set_clock(app: FastAPI, moment: datetime) -> None:
    app.dependency_overrides[get_clock] = lambda: lambda: moment


def assert_money_fields_are_strings(item: dict[str, Any], fields: tuple[str, ...]) -> None:
    """JSON numbers would be parsed as floats by any client; money must arrive as text."""
    for field in fields:
        value = item[field]
        if value is None:
            continue
        assert isinstance(value, str), f"{field} is {type(value).__name__}, not a string"
        assert "e" not in value.lower(), f"{field} uses exponent notation: {value}"
        Decimal(value)


def live_strategy(session: Session, title: str) -> Strategy:
    hypothesis = create_hypothesis(
        session, source="human", title=title, rationale="api", success_criteria={}
    )
    strategy = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
    live = set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
    open_paper_account(
        session, live, starting_cash=STARTING_CASH, now=SIGNAL_CANDLE_OPEN, actor="scanner"
    )
    return live


def seeded_signal(
    session_factory: sessionmaker[Session],
    title: str,
    *,
    strategy_id: uuid.UUID | None = None,
    symbol: str = "BTCUSDT",
) -> uuid.UUID:
    with session_factory.begin() as session:
        strategy = (
            live_strategy(session, title)
            if strategy_id is None
            else session.get_one(Strategy, strategy_id)
        )
        signal = create_signal(
            session,
            strategy=strategy,
            mode="paper",
            symbol=symbol,
            timeframe="4h",
            signal_candle_open_time=SIGNAL_CANDLE_OPEN,
            reference_price=Decimal("100"),
            proposed_quantity=Decimal("0.35"),
            proposed_notional=Decimal("35"),
            stop_price=Decimal("97"),
            take_profit_price=Decimal("106"),
            expires_at=SIGNAL_EXPIRES_AT,
            actor="scanner",
        )
        assert signal is not None
        return signal.id


def signal_json(client: TestClient, signal_id: uuid.UUID) -> dict[str, Any]:
    response = client.get("/v1/signals", params={"limit": 500})
    assert response.status_code == 200
    matches = [item for item in response.json() if item["id"] == str(signal_id)]
    assert len(matches) == 1
    match: dict[str, Any] = matches[0]
    return match


def test_api_status_literals_match_the_database_constraints() -> None:
    assert set(get_args(SignalStatus)) == set(SIGNAL_STATUSES)
    assert set(get_args(PositionStatus)) == set(POSITION_STATUSES)
    assert set(get_args(TradingMode)) == set(TRADING_MODES)


def test_health_reports_the_latest_scanner_run(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    with session_factory.begin() as session:
        for hour, signals_created in ((1, 0), (2, 3)):
            started = datetime(2026, 11, 3, hour, 1, tzinfo=UTC)
            session.add(
                ScannerRun(
                    started_at=started,
                    finished_at=started + timedelta(seconds=5),
                    candle_open_time=started - timedelta(hours=1, minutes=1),
                    status="ok",
                    strategies_evaluated=1,
                    signals_created=signals_created,
                )
            )
    response = client.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "ok",
        "last_scan": {"started_at": "2026-11-03T02:01:00Z", "status": "ok", "signals_created": 3},
        "release": None,
    }


def test_health_names_the_deployed_release_and_ignores_a_malformed_file(
    app: FastAPI, client: TestClient
) -> None:
    release_file: Path = app.state.settings.release_file
    release_file.write_text("commit=3c6b1d3e\ndirty=true\ndeployed_at=2026-11-10T12:30:00Z\n")

    assert client.get("/v1/health").json()["release"] == {
        "commit": "3c6b1d3e",
        "dirty": True,
        "deployed_at": "2026-11-10T12:30:00Z",
    }

    release_file.write_text("commit=3c6b1d3e\ndirty=maybe\ndeployed_at=2026-11-10T12:30:00\n")
    assert client.get("/v1/health").json()["release"] is None


def test_signal_list_shape_with_string_decimals(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "signal list")
    item = signal_json(client, signal_id)
    assert_money_fields_are_strings(item, SIGNAL_MONEY_FIELDS)
    assert Decimal(item["reference_price"]) == Decimal("100")
    assert Decimal(item["proposed_quantity"]) == Decimal("0.35")
    assert Decimal(item["take_profit_price"]) == Decimal("106")
    assert item["status"] == "pending"
    assert item["actionable"] is True
    assert item["symbol"] == "BTCUSDT"
    assert item["timeframe"] == "4h"
    assert item["mode"] == "paper"
    assert item["strategy_name"] == SPEC.name
    assert item["signal_candle_open_time"] == "2026-11-02T00:00:00Z"
    assert item["expires_at"] == "2026-11-02T08:00:00Z"
    assert item["created_at"] is not None
    assert item["decided_at"] is None

    pending_only = client.get("/v1/signals", params={"status": "pending"}).json()
    assert all(entry["status"] == "pending" for entry in pending_only)
    assert client.get("/v1/signals", params={"status": "maybe"}).status_code == 422


def test_signal_past_expiry_is_not_actionable_even_while_still_pending(
    app: FastAPI, client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "stale pending")
    set_clock(app, SIGNAL_EXPIRES_AT)
    item = signal_json(client, signal_id)
    assert item["status"] == "pending"
    assert item["actionable"] is False


def test_confirm_opens_a_position_at_the_live_price_and_a_second_confirm_conflicts(
    client: TestClient, fake_prices: FakePrices, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "confirm")
    response = client.post(f"/v1/signals/{signal_id}/confirm")
    assert response.status_code == 200
    position = response.json()
    assert fake_prices.requested_symbols == ["BTCUSDT"]
    assert_money_fields_are_strings(position, POSITION_MONEY_FIELDS)
    assert position["signal_id"] == str(signal_id)
    assert position["status"] == "open"
    # 101.5 market price * (1 + 0.0005 slippage).
    assert Decimal(position["average_entry_price"]) == Decimal("101.55075")
    assert Decimal(position["quantity"]) == Decimal("0.35")
    # 101.55075 * 0.35 * 0.001 taker fee.
    assert Decimal(position["fees_total"]) == Decimal("0.0355427625")
    # Signal candle open + (12 max-hold candles + 1) * 4h.
    assert position["max_holding_until"] == "2026-11-04T04:00:00Z"
    assert position["opened_at"] == "2026-11-02T04:03:00Z"
    assert signal_json(client, signal_id)["status"] == "confirmed"

    again = client.post(f"/v1/signals/{signal_id}/confirm")
    assert again.status_code == 409
    assert again.json()["error"]["type"] == "invalid_state"
    assert "already 'confirmed'" in again.json()["error"]["message"]

    missing = client.post(f"/v1/signals/{uuid.uuid4()}/confirm")
    assert missing.status_code == 404
    assert missing.json()["error"]["type"] == "not_found"


def test_confirming_an_expired_signal_conflicts_and_opens_nothing(
    app: FastAPI, client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "expired confirm")
    set_clock(app, SIGNAL_EXPIRES_AT + timedelta(minutes=1))
    response = client.post(f"/v1/signals/{signal_id}/confirm")
    assert response.status_code == 409
    assert "expired at 2026-11-02T08:00:00" in response.json()["error"]["message"]
    positions = client.get("/v1/positions", params={"limit": 500}).json()
    assert str(signal_id) not in {position["signal_id"] for position in positions}


def test_a_confirm_the_account_cannot_fund_is_recorded_and_conflicts(
    client: TestClient, fake_prices: FakePrices, session_factory: sessionmaker[Session]
) -> None:
    first_id = seeded_signal(session_factory, "two signals, one account")
    with session_factory.begin() as session:
        first = session.get_one(Signal, first_id)
        strategy_id = first.strategy_id
    second_id = seeded_signal(session_factory, "", strategy_id=strategy_id, symbol="ETHUSDT")
    assert client.post(f"/v1/signals/{first_id}/confirm").status_code == 200

    response = client.post(f"/v1/signals/{second_id}/confirm")
    assert response.status_code == 409
    assert "cannot fund" in response.json()["error"]["message"]
    # Both signals share one fill candle, so the BTCUSDT position counts at the cost it
    # committed (equity = 0 cash + 35.578...), not at a fetched mark.
    assert fake_prices.requested_symbols == ["BTCUSDT", "ETHUSDT"]
    skipped = signal_json(client, second_id)
    assert (skipped["status"], skipped["actionable"]) == ("skipped_insufficient_cash", False)
    assert skipped["decided_at"] == "2026-11-02T04:03:00Z"


def test_a_pending_shadow_signal_cannot_be_decided_by_hand(
    client: TestClient, fake_prices: FakePrices, session_factory: sessionmaker[Session]
) -> None:
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="shadow by hand", rationale="api", success_criteria={}
        )
        add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        set_hypothesis_status(session, hypothesis.id, "testing")
        set_hypothesis_status(session, hypothesis.id, "rejected", SHADOW_ELIGIBLE_REJECTION_REASON)
        signal = create_signal(
            session, strategy=enroll_shadow(session, hypothesis.id, actor="user"),
            mode="shadow", symbol="ETHUSDT", timeframe="4h",
            signal_candle_open_time=SIGNAL_CANDLE_OPEN, reference_price=Decimal("100"),
            proposed_quantity=Decimal("0.35"), proposed_notional=Decimal("35"),
            stop_price=Decimal("97"), take_profit_price=None, expires_at=SIGNAL_EXPIRES_AT,
            actor="scanner",
        )  # fmt: skip
        assert signal is not None
        signal_id = signal.id

    item = signal_json(client, signal_id)
    assert (item["mode"], item["status"], item["actionable"]) == ("shadow", "pending", False)
    for action in ("confirm", "skip"):
        response = client.post(f"/v1/signals/{signal_id}/{action}")
        assert response.status_code == 409
        assert "confirmed by the scanner" in response.json()["error"]["message"]
    assert fake_prices.requested_symbols == []
    assert signal_json(client, signal_id)["status"] == "pending"


class ExchangeThatTakesNoOrders:
    """Answers the reads a live risk check makes; any order would fail the test."""

    def symbol_filters(self, symbol: str) -> SymbolFilters:
        return SymbolFilters(
            symbol, "BTC", "USDT", Decimal("5"), Decimal("0.00001"), Decimal("0.01")
        )

    def free_balance(self, asset: str) -> Decimal:
        return Decimal("100")

    def ticker_price(self, symbol: str) -> Decimal:
        return Decimal("100")

    def fetch_order(self, symbol: str, client_order_id: str) -> OrderResult | None:
        return None

    def place_market_buy(self, *arguments: object) -> OrderResult:
        raise AssertionError("no order may reach the exchange")

    place_market_sell = place_stop_loss_sell = place_stop_loss_limit_sell = place_market_buy

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        raise AssertionError("no order may reach the exchange")


def test_a_live_buy_goes_through_the_risk_engine_and_a_denial_is_recorded(
    app: FastAPI,
    client: TestClient,
    fake_prices: FakePrices,
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory.begin() as session:
        strategy = live_strategy(session, "live by hand")
        enable_live_trading(session, strategy.id, actor="user")
        signal = create_signal(
            session, strategy=strategy, mode="live", symbol="BTCUSDT", timeframe="4h",
            signal_candle_open_time=SIGNAL_CANDLE_OPEN, reference_price=Decimal("100"),
            proposed_quantity=Decimal("0.35"), proposed_notional=Decimal("35"),
            stop_price=Decimal("97"), take_profit_price=None, expires_at=SIGNAL_EXPIRES_AT,
            actor="scanner",
        )  # fmt: skip
        assert signal is not None
        signal_id = signal.id
    assert signal_json(client, signal_id)["actionable"] is True

    without_keys = client.post(f"/v1/signals/{signal_id}/confirm")
    assert without_keys.status_code == 409
    assert "KROK_BINANCE_API_KEY" in without_keys.json()["error"]["message"]

    app.dependency_overrides[get_exchange_adapter] = ExchangeThatTakesNoOrders
    # The shipped limits keep the kill switch on.
    app.dependency_overrides[get_risk_limits_loader] = lambda: RiskLimits
    denied = client.post(f"/v1/signals/{signal_id}/confirm")

    assert denied.status_code == 409
    assert denied.json()["error"]["type"] == "risk_denied"
    assert "kill_switch" in denied.json()["error"]["message"]
    assert fake_prices.requested_symbols == []
    item = signal_json(client, signal_id)
    assert (item["status"], item["actionable"]) == ("rejected_by_risk", False)


class ExchangeThatTimesOut(ExchangeThatTakesNoOrders):
    def fetch_order(self, symbol: str, client_order_id: str) -> OrderResult | None:
        raise ExchangeError("fetch_order", {"symbol": symbol}, "request timed out")


def telegram_answering(handle: Callable[[httpx.Request], httpx.Response]) -> TelegramNotifier:
    return TelegramNotifier(
        bot_token=SecretStr("123:token"),
        chat_id="42",
        public_url=None,
        transport=httpx.MockTransport(handle),
    )


def test_a_halt_set_by_a_live_buy_is_alerted_and_a_failed_alert_changes_no_response(
    app: FastAPI, client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    with session_factory.begin() as session:
        session.execute(update(Strategy).values(live_enabled=False))
        strategy = live_strategy(session, "live halt alert")
        enable_live_trading(session, strategy.id, actor="user")
        signal = create_signal(
            session, strategy=strategy, mode="live", symbol="BTCUSDT", timeframe="4h",
            signal_candle_open_time=SIGNAL_CANDLE_OPEN + FOUR_HOURS,
            reference_price=Decimal("100"), proposed_quantity=Decimal("0.35"),
            proposed_notional=Decimal("35"), stop_price=Decimal("97"), take_profit_price=None,
            expires_at=SIGNAL_EXPIRES_AT + FOUR_HOURS, actor="scanner",
        )  # fmt: skip
        assert signal is not None
        signal_id = signal.id
    set_clock(app, CONFIRMED_AT + FOUR_HOURS)
    app.dependency_overrides[get_exchange_adapter] = ExchangeThatTimesOut
    app.dependency_overrides[get_risk_limits_loader] = lambda: RiskLimits
    sent: list[str] = []

    def deliver(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("telegram unreachable", request=request)

    try:
        app.state.notifier = telegram_answering(deliver)
        alerted = client.post(f"/v1/signals/{signal_id}/confirm")
        with session_factory.begin() as session:
            assert len(active_live_halts(session)) == 1
            clear_live_halts(session, now=CONFIRMED_AT, actor="test")
        app.state.notifier = telegram_answering(refuse)
        unalerted = client.post(f"/v1/signals/{signal_id}/confirm")
    finally:
        app.state.notifier = None
        with session_factory.begin() as session:
            clear_live_halts(session, now=CONFIRMED_AT, actor="test")

    assert alerted.status_code == unalerted.status_code == 502
    assert alerted.json()["error"]["type"] == unalerted.json()["error"]["type"] == "live_halt_set"
    (message,) = sent
    assert "Live trading halted" in message
    assert "request timed out" in message


def test_skip_records_the_decision(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "skip")
    response = client.post(f"/v1/signals/{signal_id}/skip")
    assert response.status_code == 200
    skipped = response.json()
    assert skipped["status"] == "skipped"
    assert skipped["decided_at"] == "2026-11-02T04:03:00Z"
    assert skipped["actionable"] is False
    assert client.post(f"/v1/signals/{signal_id}/skip").status_code == 409


def announced_signal(session_factory: sessionmaker[Session], title: str) -> uuid.UUID:
    signal_id = seeded_signal(session_factory, title)
    record_signal_message_ids(session_factory, {signal_id: 9001})
    return signal_id


def telegram_outcome(session_factory: sessionmaker[Session], signal_id: uuid.UUID) -> str | None:
    with session_factory() as session:
        return session.get_one(Signal, signal_id).telegram_marked_outcome


def test_a_buy_marks_the_signals_telegram_message_as_bought(
    app: FastAPI, client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = announced_signal(session_factory, "buy marks telegram")
    edits: list[dict[str, Any]] = []

    def deliver(request: httpx.Request) -> httpx.Response:
        edits.append({"method": request.url.path.rsplit("/", 1)[1], **json.loads(request.content)})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 9001}})

    try:
        app.state.notifier = telegram_answering(deliver)
        response = client.post(f"/v1/signals/{signal_id}/confirm")
    finally:
        app.state.notifier = None

    assert response.status_code == 200
    (edit,) = edits
    assert (edit["method"], edit["message_id"]) == ("editMessageText", 9001)
    assert edit["text"] == (
        "✅ BOUGHT · 04:03 UTC\n📝 <b>BTCUSDT</b> · paper\nStrategy: learning mean reversion\n"
        "Valid until 08:00 UTC"
    )
    assert telegram_outcome(session_factory, signal_id) == "confirmed"


def test_a_skip_whose_telegram_edit_fails_still_succeeds_and_stays_unmarked(
    app: FastAPI, client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = announced_signal(session_factory, "skip with telegram down")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("telegram unreachable", request=request)

    try:
        app.state.notifier = telegram_answering(refuse)
        response = client.post(f"/v1/signals/{signal_id}/skip")
    finally:
        app.state.notifier = None

    assert response.status_code == 200
    assert response.json()["status"] == "skipped"
    # Left for the scanner's next marking pass (tests/test_signal_messages.py).
    assert telegram_outcome(session_factory, signal_id) is None


def test_open_position_is_marked_at_the_latest_hot_candle_close(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "unrealized")
    with session_factory.begin() as session:
        for open_time, close in ((SIGNAL_CANDLE_OPEN, "99"), (CONFIRMED_AT, "103")):
            candle_open = open_time.replace(minute=0)
            session.merge(
                HotCandle(
                    symbol="BTCUSDT",
                    timeframe="4h",
                    open_time=candle_open,
                    open=Decimal("100"),
                    high=Decimal("104"),
                    low=Decimal("98"),
                    close=Decimal(close),
                    volume=Decimal("10"),
                )
            )
    position_id = client.post(f"/v1/signals/{signal_id}/confirm").json()["id"]

    open_positions = client.get("/v1/positions", params={"status": "open"}).json()
    position = next(item for item in open_positions if item["id"] == position_id)
    assert_money_fields_are_strings(position, POSITION_MONEY_FIELDS)
    assert Decimal(position["last_price"]) == Decimal("103")
    # (103 - 101.55075) * 0.35 - 0.0355427625 entry fee = 0.5072375 - 0.0355427625.
    assert Decimal(position["unrealized_pnl"]) == Decimal("0.4716947375")
    assert position["realized_pnl"] is None
    assert position["strategy_name"] == SPEC.name
    assert client.get("/v1/positions", params={"status": "closed"}).json() == []


def test_strategy_list_and_status_changes(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    signal_id = seeded_signal(session_factory, "strategy endpoints")
    assert client.post(f"/v1/signals/{signal_id}/confirm").status_code == 200
    strategies = client.get("/v1/strategies").json()
    by_title = {item["hypothesis_title"]: item for item in strategies}
    item = by_title["strategy endpoints"]
    strategy_id = item["id"]
    assert item["status"] == "live"
    assert item["timeframe"] == "4h"
    assert item["symbols"] == ["BTCUSDT"]
    assert item["hypothesis_status"] == "specced"
    assert item["open_position_count"] == 1
    assert item["closed_position_count"] == 0
    assert_money_fields_are_strings(item, ("realized_pnl_total",))
    assert Decimal(item["realized_pnl_total"]) == 0

    paused = client.post(f"/v1/strategies/{strategy_id}/status", json={"to": "paused"})
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    retired = client.post(f"/v1/strategies/{strategy_id}/status", json={"to": "retired"})
    assert retired.status_code == 200
    forbidden = client.post(f"/v1/strategies/{strategy_id}/status", json={"to": "live"})
    assert forbidden.status_code == 409
    assert "cannot go from 'retired' to 'live'" in forbidden.json()["error"]["message"]

    invalid = client.post(f"/v1/strategies/{strategy_id}/status", json={"to": "approved"})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["type"] == "validation_error"
    unknown = client.post(f"/v1/strategies/{uuid.uuid4()}/status", json={"to": "paused"})
    assert unknown.status_code == 404


def test_research_funnel_counts_and_ai_budget(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    seeded_signal(session_factory, "funnel")
    funnel = client.get("/v1/research/funnel").json()
    assert list(funnel["counts"]) == list(HYPOTHESIS_STATUSES)
    assert funnel["counts"]["specced"] >= 1
    assert funnel["total"] == sum(funnel["counts"].values())
    spend = funnel["ai_spend"]
    assert_money_fields_are_strings(
        spend, ("month_to_date_usd", "monthly_cap_usd", "remaining_usd")
    )
    assert Decimal(spend["monthly_cap_usd"]) == Decimal("30")
    assert Decimal(spend["remaining_usd"]) == Decimal("30") - Decimal(spend["month_to_date_usd"])


def test_unknown_route_uses_the_error_envelope(client: TestClient) -> None:
    response = client.get("/v1/nothing-here")
    assert response.status_code == 404
    assert response.json()["error"]["type"] == "http_error"
