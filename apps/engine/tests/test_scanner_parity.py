"""Scanner parity: the live evaluation path marks exactly the bars the backtest path marks.

Both paths run the same interpreter, so this does not test blocks; it catches what the
scanner adds on top: a hot window too short for a block's warm-up or convergence (RSI's
seed), misaligned BTC rows, float -> numeric -> float drift, and off-by-one windows.
"""

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from engine.research.loader import load_research_candles
from engine.scanner.evaluate import evaluate_last_bar
from engine.scanner.hotcandles import bootstrap_hot_candles
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.interpreter import BTC_SYMBOL, entries_from_spec
from engine.strategyspec.spec import StrategySpec
from engine.utc import datetime_from_milliseconds

REPOSITORY_DATA_DIR = Path(__file__).resolve().parents[3] / "data"
requires_real_data = pytest.mark.skipif(
    not (REPOSITORY_DATA_DIR / "candles" / BTC_SYMBOL / "4h").is_dir(),
    reason="research candles are not downloaded on this machine",
)

TIMEFRAME = "4h"
# Inside the research area, ending after the Nov 2022 crash so the window holds entries.
WINDOW_END = datetime(2022, 12, 1, tzinfo=UTC)
LOOKBACK_DAYS = 120
COMPARED_BARS = 200

PARITY_SPEC = StrategySpec.model_validate(
    {
        "name": "scanner parity",
        "symbols": [BTC_SYMBOL, "ETHUSDT"],
        "timeframe": TIMEFRAME,
        "entry": {
            "all": [
                {"block": "rsi", "period": 14, "operator": "<=", "threshold": 45.0},
                {
                    "block": "price_change",
                    "lookback_candles": 3,
                    "operator": "<=",
                    "threshold_fraction": -0.01,
                },
                {"block": "btc_regime", "window_candles": 100, "relation": "below"},
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 1.0,
    }
)


@pytest.fixture(scope="module")
def seeded_session_factory(database_engine: Engine) -> sessionmaker[Session]:
    factory = sessionmaker(bind=database_engine, expire_on_commit=False)
    with factory.begin() as session:
        bootstrap_hot_candles(
            session,
            REPOSITORY_DATA_DIR,
            PARITY_SPEC.symbols,
            [TIMEFRAME],
            lookback_days=LOOKBACK_DAYS,
            now=WINDOW_END,
        )
    return factory


@requires_real_data
@pytest.mark.parametrize("symbol", PARITY_SPEC.symbols)
def test_scanner_marks_the_same_bars_as_the_backtest(
    seeded_session_factory: sessionmaker[Session], symbol: str
) -> None:
    full_history = load_research_candles(REPOSITORY_DATA_DIR, symbol, TIMEFRAME, end=WINDOW_END)
    btc_full_history = (
        full_history
        if symbol == BTC_SYMBOL
        else load_research_candles(REPOSITORY_DATA_DIR, BTC_SYMBOL, TIMEFRAME, end=WINDOW_END)
    )
    backtest_entries = pd.Series(
        entries_from_spec(PARITY_SPEC, full_history, btc_full_history).to_numpy(),
        index=full_history["open_time"].to_numpy(),
    )
    compared_open_times = full_history["open_time"].iloc[-COMPARED_BARS:].tolist()
    assert len(full_history) - COMPARED_BARS > required_history_bars(PARITY_SPEC)

    mismatches: list[str] = []
    with seeded_session_factory.begin() as session:
        for open_time in compared_open_times:
            evaluation = evaluate_last_bar(
                session,
                PARITY_SPEC,
                symbol,
                last_open_time=datetime_from_milliseconds(int(open_time)),
            )
            assert evaluation is not None, f"hot window too short at {open_time}"
            assert evaluation.open_time == datetime_from_milliseconds(int(open_time))
            if evaluation.entry != bool(backtest_entries[open_time]):
                mismatches.append(
                    f"{evaluation.open_time.isoformat()}: scanner={evaluation.entry}"
                    f" backtest={not evaluation.entry}"
                )

    compared = backtest_entries.loc[compared_open_times]
    assert compared.any() and not compared.all(), "the comparison is vacuous"
    assert mismatches == []
