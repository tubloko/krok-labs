"""Funnel calibration: reproducible synthetic strategies, the oracle's tilt, the suite path."""

import dataclasses
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from engine.research.calibration import (
    GATE_ORDER,
    REPORT_JSON_NAME,
    REPORT_MARKDOWN_NAME,
    TRAIN_SIDE_GATES,
    ExitGeometry,
    RunKind,
    SymbolCandles,
    allocate_entry_counts,
    calibration_run_plan,
    candidate_entry_returns,
    clopper_pearson_interval,
    cohort_pool_of,
    draw_run_entries,
    null_signal_bars,
    run_calibration,
    run_calibration_run,
    save_calibration_report,
    solve_tilt,
    tilted_signal_bars,
    tilted_weights,
    weighted_mean_return,
)
from engine.research.validation.checks import VALIDATION_PERIOD, ValidationThresholds
from engine.settings import MarketConfig

FOUR_HOURS = 4 * 3_600_000
JANUARY_FIRST_2023 = int(datetime(2023, 1, 1, tzinfo=UTC).timestamp() * 1000)
MID_CAPS = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT"]
UNIVERSE = ["BTCUSDT", *MID_CAPS]
MASTER_SEED = 20261108


def random_walk_candles(seed: int, bar_count: int, first_open_time: int) -> pd.DataFrame:
    close = 100.0 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0.0, 0.015, bar_count)))
    open_ = np.concatenate([[100.0], close[:-1]])
    return pd.DataFrame(
        {
            "open_time": first_open_time + FOUR_HOURS * np.arange(bar_count, dtype=np.int64),
            "open": open_,
            "high": np.maximum(open_, close) * 1.004,
            "low": np.minimum(open_, close) * 0.996,
            "close": close,
            "volume": np.ones(bar_count),
        }
    )


def synthetic_universe(train_bar_count: int, validation_bar_count: int) -> dict[str, SymbolCandles]:
    validation_start = JANUARY_FIRST_2023 + train_bar_count * FOUR_HOURS
    return {
        symbol: SymbolCandles(
            train=random_walk_candles(seed, train_bar_count, JANUARY_FIRST_2023),
            validation=random_walk_candles(seed + 100, validation_bar_count, validation_start),
        )
        for seed, symbol in enumerate(UNIVERSE)
    }


def hand_built_candles() -> pd.DataFrame:
    """Opens on a 4% sine of period 24 bars over a slight downtrend: three-bar holds win on
    the rising half of each wave and lose on the falling half."""
    bars = np.arange(400)
    open_ = 100.0 * (1.0 + 0.04 * np.sin(2 * np.pi * bars / 24)) * (1.0 - 0.0002 * bars)
    close = np.concatenate([open_[1:], [open_[-1]]])
    return pd.DataFrame(
        {
            "open_time": JANUARY_FIRST_2023 + FOUR_HOURS * bars,
            "open": open_,
            "high": np.maximum(open_, close),
            "low": np.minimum(open_, close),
            "close": close,
            "volume": np.ones(len(bars)),
        }
    )


# No level can trigger on the hand-built wave (it never moves 25% within a hold), so every
# position is a three-bar time exit.
TIME_EXIT_GEOMETRY = ExitGeometry(0.25, 0.5, 3)


RUN_STREAMS: list[tuple[RunKind, float | None]] = [("null", None), ("oracle", 0.004)]
WAVE_PERIOD = 24


def test_the_same_master_seed_and_index_rebuild_the_same_run() -> None:
    candles = synthetic_universe(train_bar_count=3000, validation_bar_count=600)
    for kind, edge in RUN_STREAMS:
        first = calibration_run_plan(kind, 7, MASTER_SEED, MID_CAPS, edge)
        again = calibration_run_plan(kind, 7, MASTER_SEED, MID_CAPS, edge)
        neighbor = calibration_run_plan(kind, 8, MASTER_SEED, MID_CAPS, edge)
        first_entries = draw_run_entries(first, candles, UNIVERSE)
        again_entries = draw_run_entries(again, candles, UNIVERSE)

        assert first == again
        assert neighbor.run_seed != first.run_seed
        assert first_entries.keys() == again_entries.keys() == set(UNIVERSE)
        for symbol, entries in first_entries.items():
            again_symbol = again_entries[symbol]
            np.testing.assert_array_equal(entries.train.signal_bars, again_symbol.train.signal_bars)
            assert entries.validation is not None and again_symbol.validation is not None
            np.testing.assert_array_equal(
                entries.validation.signal_bars, again_symbol.validation.signal_bars
            )


def phase_shares(inclusions: "np.ndarray[Any, np.dtype[np.float64]]") -> "np.ndarray[Any, Any]":
    """Share of all drawn entries on each phase of the hand-built wave."""
    by_phase = np.array([inclusions[phase::WAVE_PERIOD].sum() for phase in range(WAVE_PERIOD)])
    shares: np.ndarray[Any, Any] = by_phase / by_phase.sum()
    return shares


def test_tilt_plants_the_target_edge_and_zero_tilt_is_the_null_draw() -> None:
    candles = hand_built_candles()
    candidate_bars, candidate_returns = candidate_entry_returns(candles, TIME_EXIT_GEOMETRY, 0)
    returns_by_bar = dict(zip(candidate_bars.tolist(), candidate_returns.tolist(), strict=True))
    untilted_mean = float(candidate_returns.mean())
    target_edge = untilted_mean + 0.01
    count = 6
    spacing = TIME_EXIT_GEOMETRY.minimum_entry_spacing
    draws = 2000
    generator = np.random.default_rng(1)

    tilt = solve_tilt(candidate_returns, target_edge)
    tilted_inclusions = np.zeros(len(candles))
    tilted_means = []
    for _ in range(draws):
        bars = tilted_signal_bars(
            candidate_bars, tilted_weights(candidate_returns, tilt), count, spacing, generator
        )
        tilted_inclusions[bars] += 1
        tilted_means.append(np.mean([returns_by_bar[int(bar)] for bar in bars]))

    assert (candidate_returns > 0).any() and (candidate_returns < 0).any()
    assert 0 < tilt < 1
    assert weighted_mean_return(candidate_returns, tilt) == pytest.approx(target_edge, abs=1e-9)
    assert np.mean(tilted_means) == pytest.approx(target_edge, abs=0.0015)

    assert solve_tilt(candidate_returns, untilted_mean) == pytest.approx(0.0, abs=1e-9)
    untilted_inclusions = np.zeros(len(candles))
    null_inclusions = np.zeros(len(candles))
    for _ in range(draws):
        untilted_inclusions[
            tilted_signal_bars(
                candidate_bars, tilted_weights(candidate_returns, 0.0), count, spacing, generator
            )
        ] += 1
        null_inclusions[null_signal_bars(len(candles), count, 0, spacing, generator)] += 1
    uniform_share = 1 / WAVE_PERIOD
    assert np.abs(phase_shares(null_inclusions) - uniform_share).max() < 0.01
    assert np.abs(phase_shares(untilted_inclusions) - phase_shares(null_inclusions)).max() < 0.01
    assert np.abs(phase_shares(tilted_inclusions) - uniform_share).max() > 0.015


def test_entry_counts_follow_bar_counts_and_entries_keep_the_null_spacing() -> None:
    counts = allocate_entry_counts({"AAAUSDT": 1000, "BBBUSDT": 2999, "CCCUSDT": 1}, 101)
    candles = synthetic_universe(train_bar_count=3000, validation_bar_count=600)
    candles["BBBUSDT"] = dataclasses.replace(
        candles["BBBUSDT"], train=candles["BBBUSDT"].train.iloc[1500:].reset_index(drop=True)
    )

    assert sum(counts.values()) == 101
    assert counts == {"AAAUSDT": 25, "BBBUSDT": 76, "CCCUSDT": 0}
    for kind, edge in RUN_STREAMS:
        plan = calibration_run_plan(kind, 3, MASTER_SEED, MID_CAPS, edge)
        entries = draw_run_entries(plan, candles, UNIVERSE)
        eligible = {symbol: len(candles[symbol].train) - 1 - 300 for symbol in plan.cohort}
        expected_counts = allocate_entry_counts(eligible, plan.target_train_trade_count)
        spacing = plan.exit_geometry.minimum_entry_spacing

        assert {
            symbol: len(entries[symbol].train.signal_bars) for symbol in plan.cohort
        } == expected_counts
        for symbol_entries in entries.values():
            for segment in (symbol_entries.train, symbol_entries.validation):
                assert segment is not None
                assert (np.diff(segment.signal_bars) >= spacing).all()
            assert symbol_entries.train.signal_bars.min() >= 300


def test_a_calibration_run_goes_through_the_whole_production_suite(tmp_path: Path) -> None:
    # 2023-01-01 .. 2023-05-01 is 120 days of 4h train bars, then two months of validation.
    candles = synthetic_universe(train_bar_count=720, validation_bar_count=366)
    market_config = MarketConfig(
        symbols=UNIVERSE,
        aggregated_timeframes=["4h"],
        train_end=date(2023, 5, 1),
        final_test_cutoff=date(2023, 7, 1),
    )
    thresholds = dataclasses.replace(ValidationThresholds(), null_baseline_simulation_count=20)

    record = run_calibration_run(
        calibration_run_plan("oracle", 0, MASTER_SEED, cohort_pool_of(market_config), 0.008),
        candles,
        market_config,
        thresholds,
    )
    report = run_calibration(
        candles,
        market_config,
        master_seed=MASTER_SEED,
        null_run_count=2,
        oracle_run_count_per_level=1,
        edge_levels=(0.008,),
        thresholds=thresholds,
    )
    directory = save_calibration_report(tmp_path, report)
    saved = json.loads((directory / REPORT_JSON_NAME).read_text())

    assert [check.name for check in record.checks] == list(GATE_ORDER)
    assert record.train_trade_count is not None and record.train_trade_count > 0
    assert record.train_entry_mean_return is not None
    validation = record.checks[-1]
    assert validation.name == VALIDATION_PERIOD
    assert validation.ran == all(
        check.passed for check in record.checks if check.name in TRAIN_SIDE_GATES
    )
    assert [run["stream"] for run in saved["runs"]] == ["null", "null", "oracle-0.008"]
    assert record.model_dump(exclude={"seconds"}) == report.runs[2].model_dump(exclude={"seconds"})
    assert "## Null runs (false positives)" in (directory / REPORT_MARKDOWN_NAME).read_text()


def test_clopper_pearson_matches_the_closed_forms_and_a_reference_value() -> None:
    lower, upper = clopper_pearson_interval(0, 200)
    assert lower == 0.0
    assert upper == pytest.approx(1 - 0.025 ** (1 / 200), abs=1e-9)
    lower, upper = clopper_pearson_interval(200, 200)
    assert lower == pytest.approx(0.025 ** (1 / 200), abs=1e-9)
    assert upper == 1.0
    lower, upper = clopper_pearson_interval(1, 10)
    assert (lower, upper) == pytest.approx((0.002529, 0.445016), abs=1e-6)
