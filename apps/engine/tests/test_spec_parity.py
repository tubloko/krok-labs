"""The spec interpreter must reproduce the phase 1 learning strategy exactly."""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.research.learning_strategy import mean_reversion_entries
from engine.research.loader import load_research_candles
from engine.strategyspec.interpreter import entries_from_spec
from engine.strategyspec.spec import StrategySpec

LOOKBACK_CANDLES = 6
DROP_FRACTION = 0.05
HOLD_CANDLES = 12
STOP_LOSS_FRACTION = 0.03

REPOSITORY_DATA_DIR = Path(__file__).resolve().parents[3] / "data"
REAL_DATA_START = datetime(2021, 1, 1, tzinfo=UTC)
REAL_DATA_END = datetime(2023, 1, 1, tzinfo=UTC)
requires_real_data = pytest.mark.skipif(
    not (REPOSITORY_DATA_DIR / "candles" / "BTCUSDT" / "4h").is_dir(),
    reason="research candles are not downloaded on this machine",
)

LEARNING_STRATEGY_SPEC = StrategySpec.model_validate(
    {
        "name": "learning mean reversion",
        "symbols": ["BTCUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": LOOKBACK_CANDLES,
                    "operator": "<=",
                    "threshold_fraction": -DROP_FRACTION,
                }
            ]
        },
        "stop_loss_fraction": STOP_LOSS_FRACTION,
        "max_hold_candles": HOLD_CANDLES,
        "equity_fraction": 1.0,
    }
)


def assert_same_entries(candles: pd.DataFrame) -> None:
    from_spec = entries_from_spec(LEARNING_STRATEGY_SPEC, candles, None)
    phase_one = mean_reversion_entries(candles, LOOKBACK_CANDLES, DROP_FRACTION)

    assert phase_one.any(), "the comparison is vacuous without any entry"
    pd.testing.assert_series_equal(from_spec, phase_one, check_names=False)


def test_spec_entries_match_the_learning_strategy_on_a_random_walk() -> None:
    log_returns = np.random.default_rng(seed=7).normal(0.0, 0.03, size=2_000)
    close = 100.0 * np.exp(np.cumsum(log_returns))

    assert_same_entries(pd.DataFrame({"close": close}))


@requires_real_data
def test_spec_entries_match_the_learning_strategy_on_research_data() -> None:
    candles = load_research_candles(
        REPOSITORY_DATA_DIR, "BTCUSDT", "4h", REAL_DATA_START, REAL_DATA_END
    )

    assert_same_entries(candles)
