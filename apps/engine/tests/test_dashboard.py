"""Dashboard endpoints against the scratch krok_test database (skips when Postgres is down).

One hand-computed book, the clock fixed at NOW = T0 + 72h:

paper "alpha" (opened T0, starting 200): closed 1 x 100 held 24h, +9.8; closed 2 x 50 held
12h, -3; open 0.5 ETHUSDT 1h at 40 with fee 0.02 since T0+48h, marked at 44 -> market 22,
cost 20.02, unrealized +1.98; cash 200 + 9.8 - 3 - 20.02 = 186.78. A live and a shadow
position of alpha carry absurd PnL that must never show up in paper.
paper "beta" (opened T0+60h, starting 100): no positions.
shadow "gamma" (opened T0, starting 200): closed +50; open SOLUSDT 1h without any hot candle,
so the shadow marked figures are unknown; cash 200 + 50 - 10.01 = 239.99.

live (alpha's real-money positions): closed XRPUSDT 1 x 100 held 1h, +1000; open 1 ETHUSDT at
40 with fee 0.04 since T0+50h (cost 40.04, at 44 unrealized +3.96); open 0.5 ETHUSDT at 40
since T0+60h left over from a partial sale that realized +1.5 so far (fees inside it, cost
20, unrealized +2). Newest live snapshot T0+70h: equity 1050.5, free cash 1000.5. Deposits
+1000 and -10 (a withdrawal): 990, so trading PnL 60.5.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from engine.api.app import create_app
from engine.api.dependencies import get_clock
from engine.api.schemas import DashboardMode
from engine.db.dashboard import downsample
from engine.db.models import (
    TRADING_MODES,
    AccountSnapshot,
    HotCandle,
    LiveDeposit,
    PaperAccount,
    Position,
    ResearchRun,
    Signal,
    Strategy,
)
from engine.db.research import add_strategy, create_hypothesis
from engine.settings import Settings
from engine.strategyspec.spec import StrategySpec

SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"
SPEC = StrategySpec.model_validate_json(SPEC_FILE.read_text())
T0 = datetime(2026, 11, 1, tzinfo=UTC)
NOW = T0 + timedelta(hours=72)


def hours(count: int) -> timedelta:
    return timedelta(hours=count)


def add_strategy_with_account(
    session: Session,
    name: str,
    *,
    status: str,
    mode: str,
    starting_cash: str,
    cash: str,
    opened_at: datetime,
) -> Strategy:
    hypothesis = create_hypothesis(
        session, source="human", title=name, rationale="dashboard", success_criteria={}
    )
    strategy = add_strategy(session, hypothesis.id, name, SPEC)
    strategy.status = status
    session.flush()
    session.add(
        PaperAccount(
            strategy_id=strategy.id,
            mode=mode,
            starting_cash=Decimal(starting_cash),
            cash=Decimal(cash),
            opened_at=opened_at,
            updated_at=opened_at,
        )
    )
    return strategy


def add_position(
    session: Session,
    strategy: Strategy,
    *,
    mode: str,
    symbol: str,
    quantity: str,
    entry_price: str,
    fees_total: str,
    opened_at: datetime,
    closed_at: datetime | None = None,
    realized_pnl: str | None = None,
) -> None:
    signal = Signal(
        id=uuid.uuid4(),
        strategy_id=strategy.id,
        mode=mode,
        symbol=symbol,
        timeframe="1h",
        signal_candle_open_time=opened_at - hours(1),
        reference_price=Decimal(entry_price),
        proposed_quantity=Decimal(quantity),
        proposed_notional=Decimal(quantity) * Decimal(entry_price),
        stop_price=Decimal(entry_price) * Decimal("0.9"),
        take_profit_price=None,
        expires_at=opened_at,
        status="confirmed",
        decided_at=opened_at,
    )
    session.add(signal)
    session.flush()
    session.add(
        Position(
            strategy_id=strategy.id,
            signal_id=signal.id,
            mode=mode,
            symbol=symbol,
            status="open" if closed_at is None else "closed",
            quantity=Decimal(quantity),
            average_entry_price=Decimal(entry_price),
            stop_price=Decimal(entry_price) * Decimal("0.9"),
            take_profit_price=None,
            max_holding_until=opened_at + hours(500),
            entry_candle_open_time=opened_at,
            opened_at=opened_at,
            closed_at=closed_at,
            exit_candle_open_time=closed_at,
            exit_reason=None if closed_at is None else "time",
            realized_pnl=None if realized_pnl is None else Decimal(realized_pnl),
            fees_total=Decimal(fees_total),
        )
    )


def add_train_run(
    session: Session, strategy: Strategy, *, check: str, pf: float, at: datetime
) -> None:
    session.add(
        ResearchRun(
            strategy_id=strategy.id,
            kind="backtest",
            data_split="train" if check == "train_backtest" else "validation",
            data_range={"symbols": ["ETHUSDT"], "timeframe": "1h"},
            dataset_fingerprint="fixture",
            engine_versions={},
            metrics={"check": check, "profit_factor": pf},
            passed=True,
            created_at=at,
        )
    )


@pytest.fixture(scope="module")
def seeded_engine(database_engine: Engine) -> Engine:
    session_factory = sessionmaker(bind=database_engine, expire_on_commit=False)
    with session_factory.begin() as session:
        alpha = add_strategy_with_account(
            session,
            "alpha",
            status="live",
            mode="paper",
            starting_cash="200",
            cash="186.78",
            opened_at=T0,
        )
        add_position(
            session,
            alpha,
            mode="paper",
            symbol="BTCUSDT",
            quantity="1",
            entry_price="100",
            fees_total="0.2",
            opened_at=T0,
            closed_at=T0 + hours(24),
            realized_pnl="9.8",
        )
        add_position(
            session,
            alpha,
            mode="paper",
            symbol="BTCUSDT",
            quantity="2",
            entry_price="50",
            fees_total="0.1",
            opened_at=T0 + hours(24),
            closed_at=T0 + hours(36),
            realized_pnl="-3",
        )
        add_position(
            session,
            alpha,
            mode="paper",
            symbol="ETHUSDT",
            quantity="0.5",
            entry_price="40",
            fees_total="0.02",
            opened_at=T0 + hours(48),
        )
        add_position(
            session,
            alpha,
            mode="live",
            symbol="XRPUSDT",
            quantity="1",
            entry_price="100",
            fees_total="0",
            opened_at=T0,
            closed_at=T0 + hours(1),
            realized_pnl="1000",
        )
        add_position(
            session,
            alpha,
            mode="shadow",
            symbol="ADAUSDT",
            quantity="1",
            entry_price="100",
            fees_total="0",
            opened_at=T0,
            closed_at=T0 + hours(1),
            realized_pnl="5000",
        )
        add_position(
            session,
            alpha,
            mode="live",
            symbol="ETHUSDT",
            quantity="1",
            entry_price="40",
            fees_total="0.04",
            opened_at=T0 + hours(50),
        )
        add_position(
            session,
            alpha,
            mode="live",
            symbol="ETHUSDT",
            quantity="0.5",
            entry_price="40",
            fees_total="0.06",
            opened_at=T0 + hours(60),
            realized_pnl="1.5",
        )
        add_train_run(session, alpha, check="train_backtest", pf=1.5, at=T0 - hours(48))
        add_train_run(session, alpha, check="train_backtest", pf=1.62, at=T0 - hours(24))
        add_train_run(session, alpha, check="validation_period", pf=0.9, at=T0 - hours(12))

        add_strategy_with_account(
            session,
            "beta",
            status="live",
            mode="paper",
            starting_cash="100",
            cash="100",
            opened_at=T0 + hours(60),
        )

        gamma = add_strategy_with_account(
            session,
            "gamma",
            status="shadow",
            mode="shadow",
            starting_cash="200",
            cash="239.99",
            opened_at=T0,
        )
        add_position(
            session,
            gamma,
            mode="shadow",
            symbol="BTCUSDT",
            quantity="1",
            entry_price="100",
            fees_total="0.2",
            opened_at=T0,
            closed_at=T0 + hours(24),
            realized_pnl="50",
        )
        add_position(
            session,
            gamma,
            mode="shadow",
            symbol="SOLUSDT",
            quantity="1",
            entry_price="10",
            fees_total="0.01",
            opened_at=T0 + hours(30),
        )

        for open_hour, close in ((70, "43"), (71, "44")):
            session.add(
                HotCandle(
                    symbol="ETHUSDT",
                    timeframe="1h",
                    open_time=T0 + hours(open_hour),
                    open=Decimal(close),
                    high=Decimal(close),
                    low=Decimal(close),
                    close=Decimal(close),
                    volume=Decimal(1),
                )
            )
        for mode, hour, value in (
            ("paper", 2, "300"),
            ("paper", 1, "299.5"),
            ("shadow", 1, "9999"),
            ("paper", 3, "301.25"),
        ):
            session.add(
                AccountSnapshot(
                    mode=mode,
                    taken_at=T0 + hours(hour),
                    balances={},
                    total_value_usdt=Decimal(value),
                )
            )
        for hour, equity, free_cash in ((70, "1050.5", "1000.5"), (1, "1100", "1100")):
            session.add(
                AccountSnapshot(
                    mode="live",
                    taken_at=T0 + hours(hour),
                    balances={"USDT": {"free": free_cash, "locked": "0"}},
                    total_value_usdt=Decimal(equity),
                )
            )
        for hour, amount in ((0, "1000"), (60, "-10")):
            session.add(
                LiveDeposit(amount=Decimal(amount), recorded_at=T0 + hours(hour), note=None)
            )
    return database_engine


@pytest.fixture
def client(seeded_engine: Engine) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None, database_url=seeded_engine.url.render_as_string(hide_password=False)
    )
    app = create_app(settings)
    app.dependency_overrides[get_clock] = lambda: lambda: NOW
    with TestClient(app) as test_client:
        yield test_client


def get_json(client: TestClient, path: str, **params: str) -> dict[str, Any]:
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def assert_decimal(value: object, expected: Decimal) -> None:
    """Money and ratios cross the API as fixed-point text; compared exactly as Decimal."""
    assert isinstance(value, str), f"{value!r} is not a decimal string"
    assert "e" not in value.lower()
    assert Decimal(value) == expected


def test_dashboard_modes_are_the_trading_modes() -> None:
    assert set(get_args(DashboardMode)) == set(TRADING_MODES)


def test_summary_splits_realized_and_unrealized_and_measures_deposits(client: TestClient) -> None:
    summary = get_json(client, "/v1/dashboard/summary")

    assert summary["mode"] == "paper"
    assert_decimal(summary["free_cash"], Decimal("286.78"))
    assert_decimal(summary["committed"], Decimal("22"))
    assert_decimal(summary["committed_at_cost"], Decimal("20.02"))
    assert_decimal(summary["equity"], Decimal("308.78"))
    assert_decimal(summary["realized_pnl"], Decimal("6.8"))
    assert_decimal(summary["unrealized_pnl"], Decimal("1.98"))
    assert_decimal(summary["deposits_total"], Decimal("300"))
    assert_decimal(summary["trading_pnl"], Decimal("8.78"))

    alpha, beta = summary["accounts"]
    assert (alpha["strategy_name"], alpha["status"], alpha["closed_trade_count"]) == (
        "alpha",
        "live",
        2,
    )
    assert_decimal(alpha["cash"], Decimal("186.78"))
    assert_decimal(alpha["equity"], Decimal("208.78"))
    assert_decimal(alpha["realized_pnl"], Decimal("6.8"))
    assert_decimal(alpha["unrealized_pnl"], Decimal("1.98"))
    assert beta["strategy_name"] == "beta"
    assert_decimal(beta["equity"], Decimal("100"))


def test_strategy_efficiency_arithmetic(client: TestClient) -> None:
    alpha, beta = get_json(client, "/v1/dashboard/strategies")["strategies"]

    assert alpha["closed_trade_count"] == 2
    assert_decimal(alpha["win_rate"], Decimal("0.5"))
    assert_decimal(alpha["average_hold_hours"], Decimal(18))
    # 24h + 12h closed + 24h still open, over the 72h since the account opened.
    assert_decimal(alpha["utilization_fraction"], Decimal(60) / Decimal(72))
    # 6.8 realized / (100 dollars x 1 day + 100 dollars x 0.5 day).
    assert_decimal(alpha["actual_return_per_dollar_day"], Decimal("6.8") / Decimal(150))
    # The newest TRAIN backtest, not the newer validation run.
    assert_decimal(alpha["train_profit_factor"], Decimal("1.62"))

    assert beta["closed_trade_count"] == 0
    assert beta["win_rate"] is None
    assert beta["average_hold_hours"] is None
    assert beta["actual_return_per_dollar_day"] is None
    assert beta["train_profit_factor"] is None
    assert_decimal(beta["utilization_fraction"], Decimal(0))


def test_shadow_never_leaks_into_paper_and_unmarkable_shadow_stays_unknown(
    client: TestClient,
) -> None:
    paper_names = [
        account["strategy_name"]
        for account in get_json(client, "/v1/dashboard/summary")["accounts"]
    ]
    shadow = get_json(client, "/v1/dashboard/summary", mode="shadow")
    shadow_strategies = get_json(client, "/v1/dashboard/strategies", mode="shadow")

    assert "gamma" not in paper_names
    assert [account["strategy_name"] for account in shadow["accounts"]] == ["gamma"]
    assert [row["strategy_name"] for row in shadow_strategies["strategies"]] == ["gamma"]
    assert_decimal(shadow["free_cash"], Decimal("239.99"))
    assert_decimal(shadow["committed_at_cost"], Decimal("10.01"))
    assert_decimal(shadow["realized_pnl"], Decimal("50"))
    assert_decimal(shadow["deposits_total"], Decimal("200"))
    # SOLUSDT has no hot candle: no guessed mark, so nothing built on it is known.
    for unknown in ("equity", "committed", "unrealized_pnl", "trading_pnl"):
        assert shadow[unknown] is None


def test_live_summary_takes_cash_from_the_exchange_snapshot_and_pnl_net_of_deposits(
    client: TestClient,
) -> None:
    live = get_json(client, "/v1/dashboard/summary", mode="live")

    assert live["mode"] == "live"
    assert live["as_of"] == (T0 + hours(70)).isoformat().replace("+00:00", "Z")
    assert_decimal(live["equity"], Decimal("1050.5"))
    assert_decimal(live["free_cash"], Decimal("1000.5"))
    assert_decimal(live["committed"], Decimal("50"))
    assert_decimal(live["committed_at_cost"], Decimal("60.04"))
    assert_decimal(live["realized_pnl"], Decimal("1001.5"))
    assert_decimal(live["unrealized_pnl"], Decimal("5.96"))
    assert_decimal(live["deposits_total"], Decimal("990"))
    assert_decimal(live["trading_pnl"], Decimal("60.5"))
    # No per-strategy accounts exist for real money; none are invented.
    assert live["accounts"] == []
    assert get_json(client, "/v1/dashboard/summary")["as_of"] is None


def test_live_strategy_rows_come_from_the_live_positions_alone(client: TestClient) -> None:
    (alpha,) = get_json(client, "/v1/dashboard/strategies", mode="live")["strategies"]

    assert (alpha["strategy_name"], alpha["closed_trade_count"]) == ("alpha", 1)
    assert_decimal(alpha["win_rate"], Decimal(1))
    assert_decimal(alpha["realized_pnl"], Decimal("1001.5"))
    assert_decimal(alpha["unrealized_pnl"], Decimal("5.96"))
    assert_decimal(alpha["average_hold_hours"], Decimal(1))
    # 1h closed + 22h open since T0+50h, over the 72h since the first live position.
    assert_decimal(alpha["utilization_fraction"], Decimal(23) / Decimal(72))
    # 1000 realized by the closed trade / (100 dollars x 1/24 day).
    assert_decimal(alpha["actual_return_per_dollar_day"], Decimal(240))


def test_live_equity_curve_and_mode_list(client: TestClient) -> None:
    curve = get_json(client, "/v1/dashboard/equity-curve", mode="live")

    assert [point["equity"] for point in curve["points"]] == ["1100", "1050.5"]
    assert get_json(client, "/v1/dashboard/modes") == {"modes": ["paper", "shadow", "live"]}


def test_equity_curve_is_the_modes_snapshots_in_time_order(client: TestClient) -> None:
    curve = get_json(client, "/v1/dashboard/equity-curve")

    assert curve["mode"] == "paper"
    assert [point["equity"] for point in curve["points"]] == ["299.5", "300", "301.25"]
    assert [point["taken_at"] for point in curve["points"]] == [
        (T0 + hours(hour)).isoformat().replace("+00:00", "Z") for hour in (1, 2, 3)
    ]
    shadow_curve = get_json(client, "/v1/dashboard/equity-curve", mode="shadow")
    assert [point["equity"] for point in shadow_curve["points"]] == ["9999"]


def test_downsample_keeps_the_ends_and_at_most_the_limit() -> None:
    points = list(range(1001))

    sampled = downsample(points, 500)

    assert len(sampled) == 500
    assert (sampled[0], sampled[-1]) == (0, 1000)
    assert sampled == sorted(set(sampled))
    assert downsample(points[:500], 500) == points[:500]
