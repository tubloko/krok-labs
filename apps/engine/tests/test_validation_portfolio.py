"""The shared account the checks judge and the random-entry baseline, on the contract executor."""

from typing import Any

import numpy as np
import pandas as pd
import pytest

from engine.research.execution import simulate_symbol_trades
from engine.research.validation.checks import (
    ValidationThresholds,
    check_null_baseline,
    check_train_backtest,
)
from engine.research.validation.null_baseline import (
    NullBaselineSymbol,
    null_entry_matrices,
    null_profit_factors,
    random_entry_matrix,
)
from engine.research.validation.shared_account import simulate_shared_account
from engine.research.validation.suite import validation_random_seed
from engine.strategyspec.interpreter import SpecEntrySignals
from engine.strategyspec.spec import StrategySpec

FOUR_HOURS = 4 * 3_600_000
JANUARY_FIRST_2024 = 1_704_067_200_000
FEE_RATE = 0.001
SLIPPAGE_FRACTION = 0.0005
HOLD_CANDLES = 12
SPEC = StrategySpec.model_validate(
    {
        "name": "planted",
        "symbols": ["AAAUSDT", "BBBUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": 6,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": HOLD_CANDLES,
        "equity_fraction": 0.5,
    }
)
BAR_COUNT = 3000
FIRST_PLANTED_BAR = 400
PLANT_EVERY = 60
NULL_SIMULATION_COUNT = 100


def candles_from(opens: list[float], closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open_time": [JANUARY_FIRST_2024 + bar * FOUR_HOURS for bar in range(len(opens))],
            "open": opens,
            "high": [max(pair) for pair in zip(opens, closes, strict=True)],
            "low": [min(pair) for pair in zip(opens, closes, strict=True)],
            "close": closes,
            "volume": [1.0] * len(opens),
        }
    )


def signals_on(candles: pd.DataFrame, signal_bars: list[int]) -> SpecEntrySignals:
    return SpecEntrySignals(
        candles=candles,
        raw_entry_signals=pd.Series(np.isin(np.arange(len(candles)), signal_bars)),
        data_ready=pd.Series(True, index=candles.index, dtype=bool),
    )


def test_an_entry_the_shared_cash_cannot_fund_is_skipped_and_reported() -> None:
    # Both symbols signal on bar 0 at equity_fraction 1.0. AAAUSDT is first in spec order
    # and commits the whole 10,000 at bar 1's open (100); BBBUSDT finds no free cash and
    # is skipped. Without costs AAAUSDT's 100 units leave at bar 3's open (110): +1,000.
    # Under v2-audit pooling BBBUSDT would have traded its own second 10,000.
    spec = SPEC.model_copy(update={"equity_fraction": 1.0, "max_hold_candles": 2})
    rising = candles_from([100, 100, 100, 110, 110], [100, 100, 110, 110, 110])
    flat = candles_from([50] * 5, [50] * 5)

    run = simulate_shared_account(
        spec,
        [("AAAUSDT", signals_on(rising, [0])), ("BBBUSDT", signals_on(flat, [0]))],
        {},
        fee_rate=0.0,
        slippage_fraction=0.0,
        equity_fraction=spec.equity_fraction,
    )
    train = check_train_backtest(run, ValidationThresholds())

    assert train.metrics["trade_count"] == 1
    assert train.metrics["total_return_fraction"] == pytest.approx(0.1)
    assert train.metrics["skipped_entry_count"] == 1
    assert train.metrics["skipped_entries_by_symbol"] == {"AAAUSDT": 0, "BBBUSDT": 1}
    assert train.metrics["per_symbol_trade_count_AAAUSDT"] == 1
    assert train.metrics["per_symbol_net_pnl_AAAUSDT"] == pytest.approx(1000.0)
    assert train.metrics["per_symbol_trade_count_BBBUSDT"] == 0
    assert train.metrics["per_symbol_profit_factor_BBBUSDT"] is None
    assert "entries skipped for lack of free cash: 1" in train.detail


def candles_from_log_returns(log_returns: "np.ndarray[Any, np.dtype[np.float64]]") -> pd.DataFrame:
    close = 100.0 * np.exp(np.cumsum(log_returns))
    open_ = np.concatenate([[100.0], close[:-1]])
    return pd.DataFrame(
        {
            "open_time": [bar * FOUR_HOURS for bar in range(len(close))],
            "open": open_,
            "high": np.maximum(open_, close) * 1.002,
            "low": np.minimum(open_, close) * 0.998,
            "close": close,
            "volume": np.ones(len(close)),
        }
    )


def planted_candles(seed: int) -> pd.DataFrame:
    """A noisy walk with a +0.5%-per-bar rally over the 12 bars after every planted signal bar."""
    log_returns = np.random.default_rng(seed).normal(0.0, 0.01, BAR_COUNT)
    for signal_bar in planted_signal_bars():
        log_returns[signal_bar + 1 : signal_bar + 1 + HOLD_CANDLES] += 0.005
    return candles_from_log_returns(log_returns)


def planted_signal_bars() -> list[int]:
    return list(range(FIRST_PLANTED_BAR, BAR_COUNT - HOLD_CANDLES - 2, PLANT_EVERY))


def null_check_for(signal_bars_by_symbol: dict[str, list[int]], seed: int) -> dict[str, object]:
    candles_by_symbol = {"AAAUSDT": planted_candles(1), "BBBUSDT": planted_candles(2)}
    run = simulate_shared_account(
        SPEC,
        [
            (symbol, signals_on(candles_by_symbol[symbol], bars))
            for symbol, bars in signal_bars_by_symbol.items()
        ],
        {},
        FEE_RATE,
        SLIPPAGE_FRACTION,
        SPEC.equity_fraction,
    )
    profit_factors = null_profit_factors(
        [
            NullBaselineSymbol(
                symbol,
                candles_by_symbol[symbol],
                run.symbol_summaries[symbol].accepted_entry_count,
                first_eligible_bar=300,
            )
            for symbol in signal_bars_by_symbol
        ],
        SPEC,
        FEE_RATE,
        SLIPPAGE_FRACTION,
        NULL_SIMULATION_COUNT,
        np.random.default_rng(seed),
    )
    check = check_null_baseline(run, profit_factors, ValidationThresholds())
    return {"passed": check.passed, **check.metrics}


def test_informative_entries_beat_random_timing_and_random_entries_do_not() -> None:
    informative = null_check_for(
        {"AAAUSDT": planted_signal_bars(), "BBBUSDT": planted_signal_bars()}, seed=3
    )
    picked_at_random = sorted(
        np.random.default_rng(99).choice(np.arange(300, BAR_COUNT - 2), 40, replace=False).tolist()
    )
    uninformative = null_check_for(
        {"AAAUSDT": picked_at_random, "BBBUSDT": picked_at_random}, seed=3
    )

    assert informative["passed"]
    assert informative["percentile_rank"] == 1.0
    assert not uninformative["passed"]
    rank = uninformative["percentile_rank"]
    assert isinstance(rank, float) and 0.05 < rank < 0.95


def test_null_entries_match_each_symbol_count_and_replay_under_the_seed() -> None:
    # BBBUSDT's entry data starts later (as a funding history does): no draw before bar 1000.
    symbols = [
        NullBaselineSymbol("AAAUSDT", planted_candles(1), entry_count=5, first_eligible_bar=300),
        NullBaselineSymbol("BBBUSDT", planted_candles(2), entry_count=2, first_eligible_bar=1000),
    ]

    first, second = null_entry_matrices(symbols, SPEC, 2, np.random.default_rng(5))

    assert first.sum(axis=0).tolist() == [5, 5]
    assert second.sum(axis=0).tolist() == [2, 2]
    assert not first[:300].any() and not second[:1000].any()
    replayed = null_profit_factors(
        symbols, SPEC, FEE_RATE, SLIPPAGE_FRACTION, 2, np.random.default_rng(5)
    )
    assert len(replayed) == 2
    assert replayed == null_profit_factors(
        symbols, SPEC, FEE_RATE, SLIPPAGE_FRACTION, 2, np.random.default_rng(5)
    )
    assert replayed != null_profit_factors(
        symbols, SPEC, FEE_RATE, SLIPPAGE_FRACTION, 2, np.random.default_rng(6)
    )


def test_spaced_random_entries_all_find_their_symbol_flat() -> None:
    entries = random_entry_matrix(
        bar_count=1000,
        entry_count=40,
        first_eligible_bar=300,
        minimum_spacing=HOLD_CANDLES + 1,
        simulation_count=50,
        generator=np.random.default_rng(0),
    )
    candles = planted_candles(4).iloc[:1000].reset_index(drop=True)

    assert (entries.sum(axis=0) == 40).all()
    assert not entries[:300].any() and not entries[-1].any()
    for column in range(entries.shape[1]):
        simulation = simulate_symbol_trades(
            candles,
            pd.Series(entries[:, column]),
            SPEC.stop_loss_fraction,
            SPEC.take_profit_fraction,
            HOLD_CANDLES,
            FEE_RATE,
            SLIPPAGE_FRACTION,
        )
        assert len(simulation.trades) == 40


def test_seed_is_reproducible_and_fits_a_signed_bigint() -> None:
    seed = validation_random_seed("abc123", "strategy-id")

    assert seed == validation_random_seed("abc123", "strategy-id")
    assert seed != validation_random_seed("abc124", "strategy-id")
    assert 0 <= seed < 2**63
