"""Funnel calibration: the validation suite measured on strategies whose truth is known.

Specified by docs/decisions.md, "2026-11-08 (funnel calibration design, maintainer-approved)".
One calibration run is one synthetic strategy: a cohort of mid-caps, an exit geometry and
a train trade count sampled from the specs the project actually tested, with entry
signals placed on the real research candles without any spec interpretation. Null runs
place entries at random (they carry no information, so every full-funnel pass is a false
positive). Oracle runs tilt the random entries toward bars whose holding-window outcome
is profitable: a deliberate look-ahead that plants a true edge of known size, so every
full-funnel failure is a false negative. Each run goes through the production suite
(validate_spec) by its injected signals loader, so the gates, their order and the gating
of the validation period are exactly production's. Nothing touches the database.
"""

import json
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np
import pandas as pd
import structlog
from pydantic import BaseModel

from engine.research.execution.lifecycle import (
    BarPrices,
    ExitRules,
    entry_fill_price,
    position_exit,
    return_after_fees,
)
from engine.research.loader import ResearchDataNotFoundError, load_research_candles
from engine.research.validation.checks import (
    CROSS_ASSET,
    NULL_BASELINE,
    PARAMETER_NEIGHBORHOOD,
    PROFIT_CONCENTRATION,
    REGIME_SPLIT,
    TRAIN_BACKTEST,
    VALIDATION_PERIOD,
    WALK_FORWARD,
    CheckResult,
    MetricValue,
    ValidationThresholds,
)
from engine.research.validation.null_baseline import random_entry_matrix
from engine.research.validation.suite import (
    STANDARD_FEE_RATE,
    STANDARD_SLIPPAGE_FRACTION,
    CandlesLoader,
    SpecSignalsLoader,
    validate_spec,
)
from engine.settings import MarketConfig
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.interpreter import SpecEntrySignals
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

CALIBRATION_TIMEFRAME: Final = "4h"
# The eight day-one names of apps/engine/config/market.toml; every other universe symbol
# belongs to the 2026-11-07 mid-cap expansion the cohorts are drawn from. The majors still
# take part where production uses them: cross_asset and the BTC regime split.
MAJOR_SYMBOLS: Final = frozenset(
    {
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "XRPUSDT",
        "ADAUSDT",
        "DOGEUSDT",
        "LINKUSDT",
    }
)
MINIMUM_TARGET_TRAIN_TRADE_COUNT: Final = 60
MAXIMUM_TARGET_TRAIN_TRADE_COUNT: Final = 400
# Every rotation spec of batches 9-12 trades equity_fraction 1.0.
CALIBRATION_EQUITY_FRACTION: Final = 1.0
DEFAULT_EDGE_LEVELS: Final = (0.002, 0.004, 0.008)
DEFAULT_NULL_RUN_COUNT: Final = 200
DEFAULT_ORACLE_RUN_COUNT_PER_LEVEL: Final = 50
QUICK_NULL_RUN_COUNT: Final = 10
QUICK_ORACLE_RUN_COUNT_PER_LEVEL: Final = 5
DEFAULT_PROGRESS_EVERY: Final = 10
TILT_BISECTION_STEPS: Final = 100
CONFIDENCE_LEVEL: Final = 0.95
BINOMIAL_BISECTION_STEPS: Final = 200
CALIBRATION_SUBDIRECTORY: Final = "calibration"
REPORT_JSON_NAME: Final = "calibration.json"
REPORT_MARKDOWN_NAME: Final = "summary.md"
# Seeds are recorded in JSON and may be stored as signed bigints, like research_runs seeds.
SEED_BITS: Final = 63
NULL_STREAM_NUMBER: Final = 0
BASIS_POINTS_PER_UNIT: Final = 10_000
# The production gate order of validate_spec; validation_period only runs after all others pass.
GATE_ORDER: Final = (
    TRAIN_BACKTEST,
    NULL_BASELINE,
    PROFIT_CONCENTRATION,
    WALK_FORWARD,
    PARAMETER_NEIGHBORHOOD,
    CROSS_ASSET,
    REGIME_SPLIT,
    VALIDATION_PERIOD,
)
TRAIN_SIDE_GATES: Final = GATE_ORDER[:-1]

RunKind = Literal["null", "oracle"]
Segment = Literal["train", "validation"]
IntArray = np.ndarray[Any, np.dtype[np.int64]]
FloatArray = np.ndarray[Any, np.dtype[np.float64]]
Clock = Callable[[], datetime]

logger = structlog.get_logger()


@dataclass(frozen=True)
class ExitGeometry:
    stop_loss_fraction: float
    take_profit_fraction: float | None
    max_hold_candles: int

    @property
    def minimum_entry_spacing(self) -> int:
        """As in the null baseline: signals this far apart always find their symbol flat."""
        return self.max_hold_candles + 1

    def rules(self) -> ExitRules:
        return ExitRules(self.stop_loss_fraction, self.take_profit_fraction, self.max_hold_candles)


@dataclass(frozen=True)
class SpecShape:
    exit_geometry: ExitGeometry
    cohort_size: int


# The distinct 4h exit geometries and symbol counts of the rotation specs actually tested
# in rotation batches 009..012 (batch/spec numbers per row; spec files not published).
# Left out: 1h specs, and the 12- and 16-symbol specs (outside the journal's 3-11 cohorts;
# 16 is the whole mid-cap list, nothing to draw).
TESTED_SPEC_SHAPES: Final = (
    SpecShape(ExitGeometry(0.05, 0.07, 12), 11),  # 010/01, 011/04
    SpecShape(ExitGeometry(0.04, 0.06, 12), 7),  # 010/02
    SpecShape(ExitGeometry(0.06, 0.06, 12), 6),  # 010/07
    SpecShape(ExitGeometry(0.05, 0.08, 12), 11),  # 009/04, 011/01-05,07,09,10, 012/01-05
    SpecShape(ExitGeometry(0.06, 0.09, 18), 11),  # 011/06
    SpecShape(ExitGeometry(0.06, 0.05, 12), 6),  # 009/02
    SpecShape(ExitGeometry(0.05, 0.06, 18), 5),  # 009/03
    SpecShape(ExitGeometry(0.05, 0.10, 18), 9),  # 009/05
    SpecShape(ExitGeometry(0.07, 0.06, 12), 11),  # 009/07
    SpecShape(ExitGeometry(0.07, 0.07, 18), 7),  # 009/09
)


@dataclass(frozen=True)
class CalibrationRunPlan:
    """Everything that defines one run; calibration_run_plan rebuilds it from its seeds."""

    kind: RunKind
    run_index: int
    target_edge: float | None
    master_seed: int
    run_seed: int
    entry_seed: int
    suite_seed: int
    cohort: tuple[str, ...]
    exit_geometry: ExitGeometry
    target_train_trade_count: int

    @property
    def stream(self) -> str:
        return "null" if self.target_edge is None else f"oracle-{self.target_edge:g}"


@dataclass(frozen=True)
class SymbolCandles:
    """Research candles of one symbol: train up to train_end, validation up to the
    final-test cutoff (None when the symbol has none there)."""

    train: pd.DataFrame
    validation: pd.DataFrame | None


@dataclass(frozen=True)
class SegmentEntries:
    """Signal bars of one symbol in one segment, with each signal's after-cost return as
    the executor would fill it alone (NaN when the position is still open at the end).
    tilt is the oracle's k, None for random entries."""

    signal_bars: IntArray
    entry_returns: FloatArray
    tilt: float | None


@dataclass(frozen=True)
class SymbolEntries:
    train: SegmentEntries
    validation: SegmentEntries | None


CandidateCache = dict[tuple[str, Segment, ExitGeometry], tuple[IntArray, FloatArray]]
MetricJson = int | float | str | dict[str, int] | None


class CheckOutcome(BaseModel):
    name: str
    passed: bool
    ran: bool
    metrics: dict[str, MetricJson]


class CalibrationRunRecord(BaseModel):
    kind: RunKind
    stream: str
    run_index: int
    master_seed: int
    run_seed: int
    entry_seed: int
    suite_seed: int
    cohort: list[str]
    stop_loss_fraction: float
    take_profit_fraction: float | None
    max_hold_candles: int
    target_train_trade_count: int
    train_signal_counts: dict[str, int]
    target_edge: float | None
    # Oracle runs: k of each cohort symbol's train entries.
    train_tilts: dict[str, float]
    # Mean after-cost return of the cohort's train (validation) signals, each filled alone:
    # the realized planted edge of an oracle run, the no-information baseline of a null run.
    train_entry_mean_return: float | None
    validation_entry_mean_return: float | None
    train_profit_factor: MetricJson
    train_trade_count: int | None
    checks: list[CheckOutcome]
    first_failed_check: str | None
    passed: bool
    seconds: float


class CalibrationReport(BaseModel):
    master_seed: int
    thresholds_version: str
    null_baseline_simulation_count: int
    timeframe: str
    edge_levels: list[float]
    null_run_count: int
    oracle_run_count_per_level: int
    started_at: datetime
    finished_at: datetime
    runs: list[CalibrationRunRecord]


def calibration_run_plan(
    kind: RunKind,
    run_index: int,
    master_seed: int,
    cohort_pool: Sequence[str],
    target_edge: float | None = None,
) -> CalibrationRunPlan:
    """The run's seed comes from (master seed, stream, run index) alone, so any run can be
    reproduced without the others. cohort_pool in universe order; cohorts keep that order."""
    if (kind == "oracle") != (target_edge is not None):
        raise ValueError("oracle runs need a target edge and null runs must not have one")
    if not cohort_pool:
        raise ValueError("the cohort pool is empty")
    stream_number = (
        NULL_STREAM_NUMBER
        if target_edge is None
        else NULL_STREAM_NUMBER + 1 + round(target_edge * BASIS_POINTS_PER_UNIT)
    )
    run_seed = _seed_from(np.random.SeedSequence(master_seed, spawn_key=(stream_number, run_index)))
    plan_sequence, entry_sequence, suite_sequence = np.random.SeedSequence(run_seed).spawn(3)
    plan_generator = np.random.default_rng(plan_sequence)
    shape = TESTED_SPEC_SHAPES[int(plan_generator.integers(len(TESTED_SPEC_SHAPES)))]
    cohort_size = min(shape.cohort_size, len(cohort_pool))
    cohort_positions = np.sort(
        plan_generator.choice(len(cohort_pool), size=cohort_size, replace=False)
    )
    target_train_trade_count = int(
        plan_generator.integers(
            MINIMUM_TARGET_TRAIN_TRADE_COUNT, MAXIMUM_TARGET_TRAIN_TRADE_COUNT, endpoint=True
        )
    )
    return CalibrationRunPlan(
        kind=kind,
        run_index=run_index,
        target_edge=target_edge,
        master_seed=master_seed,
        run_seed=run_seed,
        entry_seed=_seed_from(entry_sequence),
        suite_seed=_seed_from(suite_sequence),
        cohort=tuple(cohort_pool[int(position)] for position in cohort_positions),
        exit_geometry=shape.exit_geometry,
        target_train_trade_count=target_train_trade_count,
    )


def cohort_pool_of(market_config: MarketConfig) -> list[str]:
    return [symbol for symbol in market_config.symbols if symbol not in MAJOR_SYMBOLS]


def calibration_spec(plan: CalibrationRunPlan) -> StrategySpec:
    """The spec the suite judges. Its entry is never interpreted (the signals are injected);
    day_of_week has no numeric parameter, so the parameter neighborhood perturbs the exit
    geometry only, and it needs no candle history beyond the interpreter's 300-bar floor."""
    geometry = plan.exit_geometry
    return StrategySpec.model_validate(
        {
            "name": f"calibration {plan.stream} #{plan.run_index}",
            "symbols": list(plan.cohort),
            "timeframe": CALIBRATION_TIMEFRAME,
            "entry": {"all": [{"block": "day_of_week", "days": [0, 1, 2, 3, 4, 5]}]},
            "stop_loss_fraction": geometry.stop_loss_fraction,
            "take_profit_fraction": geometry.take_profit_fraction,
            "max_hold_candles": geometry.max_hold_candles,
            "equity_fraction": CALIBRATION_EQUITY_FRACTION,
        }
    )


def eligible_signal_bar_count(bar_count: int, first_eligible_bar: int) -> int:
    """Signal bars from first_eligible_bar to the second-to-last (the last never fills)."""
    return max(bar_count - 1 - first_eligible_bar, 0)


def allocate_entry_counts(eligible_bar_counts: Mapping[str, int], total: int) -> dict[str, int]:
    """total split proportionally to the bar counts, summing to total exactly.

    Largest remainder: everyone gets the floor of their quota, the leftover units go to
    the largest fractional parts (ties to the earlier symbol).
    """
    bar_total = sum(eligible_bar_counts.values())
    if bar_total == 0:
        return dict.fromkeys(eligible_bar_counts, 0)
    quotas = {symbol: total * bars / bar_total for symbol, bars in eligible_bar_counts.items()}
    counts = {symbol: math.floor(quota) for symbol, quota in quotas.items()}
    leftover = total - sum(counts.values())
    by_remainder = sorted(quotas, key=lambda symbol: counts[symbol] - quotas[symbol])
    for symbol in by_remainder[:leftover]:
        counts[symbol] += 1
    return counts


def null_signal_bars(
    bar_count: int,
    count: int,
    first_eligible_bar: int,
    minimum_spacing: int,
    generator: np.random.Generator,
) -> IntArray:
    """The null baseline's own draw: uniform over placements minimum_spacing apart."""
    matrix = random_entry_matrix(
        bar_count=bar_count,
        entry_count=count,
        first_eligible_bar=first_eligible_bar,
        minimum_spacing=minimum_spacing,
        simulation_count=1,
        generator=generator,
    )
    bars: IntArray = np.flatnonzero(matrix[:, 0]).astype(np.int64)
    return bars


def entry_returns_of(
    candles: pd.DataFrame, exit_geometry: ExitGeometry, signal_bars: IntArray
) -> FloatArray:
    """After-cost return of each signal's position filled alone by the contract lifecycle;
    NaN when it is still open at the end of the candles."""
    prices = BarPrices.from_candles(candles)
    rules = exit_geometry.rules()
    return np.array(
        [_signal_return(prices, int(bar), rules) for bar in signal_bars], dtype=np.float64
    )


def candidate_entry_returns(
    candles: pd.DataFrame, exit_geometry: ExitGeometry, first_eligible_bar: int
) -> tuple[IntArray, FloatArray]:
    """Every eligible signal bar whose position closes inside the candles, with its return.

    This is the oracle's look-ahead: the return is the future outcome of the holding window.
    """
    bars = np.arange(first_eligible_bar, len(candles) - 1, dtype=np.int64)
    returns = entry_returns_of(candles, exit_geometry, bars)
    closes = ~np.isnan(returns)
    return bars[closes], returns[closes]


def tilted_weights(candidate_returns: FloatArray, tilt: float) -> FloatArray:
    weights: FloatArray = 1.0 + tilt * np.sign(candidate_returns)
    return weights


def weighted_mean_return(candidate_returns: FloatArray, tilt: float) -> float:
    weights = tilted_weights(candidate_returns, tilt)
    return float((weights * candidate_returns).sum() / weights.sum())


def solve_tilt(candidate_returns: FloatArray, target_edge: float) -> float:
    """k in [-1, 1] whose weights 1 + k * sign(r) give the candidates a weighted mean
    return of target_edge, by bisection (the weighted mean rises with k).

    Clamped to the bound when the target lies beyond what the candidates can reach; 0 when
    they are all on one side of zero (no tilt can move their mean).
    """
    if not len(candidate_returns):
        raise ValueError("no candidate entries to tilt")
    has_winners = bool((candidate_returns > 0).any())
    has_losers = bool((candidate_returns < 0).any())
    if not (has_winners and has_losers):
        return 0.0
    low, high = -1.0, 1.0
    if weighted_mean_return(candidate_returns, high) <= target_edge:
        return high
    if weighted_mean_return(candidate_returns, low) >= target_edge:
        return low
    for _ in range(TILT_BISECTION_STEPS):
        middle = (low + high) / 2
        if weighted_mean_return(candidate_returns, middle) < target_edge:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def tilted_signal_bars(
    candidate_bars: IntArray,
    weights: FloatArray,
    count: int,
    minimum_spacing: int,
    generator: np.random.Generator,
) -> IntArray:
    """Up to count candidate bars, minimum_spacing apart, drawn with probability
    proportional to weight.

    Method: weighted sampling without replacement by exponential keys (Efraimidis-Spirakis:
    key log(u) / w, largest first, is a draw proportional to w), then a greedy pass in key
    order that accepts a bar unless an accepted bar lies within minimum_spacing of it.
    Zero-weight candidates are never drawn. With a small count against many candidates the
    accepted set's expected mean return is close to the weighted mean; spacing rejection
    shifts it a little, which is why the run records the realized mean, not the target.
    """
    if not len(candidate_bars):
        return np.array([], dtype=np.int64)
    eligible = weights > 0
    keys = np.full(len(candidate_bars), -np.inf)
    uniforms = generator.random(len(candidate_bars))
    keys[eligible] = np.log(uniforms[eligible]) / weights[eligible]
    order = np.argsort(-keys, kind="stable")
    blocked = np.zeros(int(candidate_bars.max()) + minimum_spacing + 1, dtype=bool)
    accepted: list[int] = []
    for position in order:
        if len(accepted) >= count or not eligible[position]:
            break
        bar = int(candidate_bars[position])
        if blocked[bar]:
            continue
        accepted.append(bar)
        blocked[max(bar - minimum_spacing + 1, 0) : bar + minimum_spacing] = True
    return np.sort(np.array(accepted, dtype=np.int64))


def draw_run_entries(
    plan: CalibrationRunPlan,
    candles: Mapping[str, SymbolCandles],
    universe: Sequence[str],
    candidate_cache: CandidateCache | None = None,
) -> dict[str, SymbolEntries]:
    """Signals of every universe symbol with research candles, train and validation.

    The cohort's train signals total the plan's target, split by eligible bar count; every
    other segment (non-cohort symbols for cross_asset, every validation segment) signals at
    the same per-bar rate. Train signals start at the interpreter's 300-bar warm-up floor,
    the first bar the suite's null baseline draws from, so null runs are exchangeable with
    the null gate's own simulations; validation signals start at its first bar (production
    indicators see history before a window). Symbols are drawn in universe order, train
    before validation, from the plan's entry seed alone.
    """
    cache: CandidateCache = {} if candidate_cache is None else candidate_cache
    first_train_bar = required_history_bars(calibration_spec(plan))
    available = [symbol for symbol in universe if symbol in candles]
    cohort_eligible = {
        symbol: eligible_signal_bar_count(len(candles[symbol].train), first_train_bar)
        for symbol in plan.cohort
        if symbol in candles
    }
    cohort_bar_total = sum(cohort_eligible.values())
    if cohort_bar_total == 0:
        raise ValueError(f"no cohort symbol of {plan.stream} #{plan.run_index} has train bars")
    entries_per_bar = plan.target_train_trade_count / cohort_bar_total
    cohort_train_counts = allocate_entry_counts(cohort_eligible, plan.target_train_trade_count)
    generator = np.random.default_rng(plan.entry_seed)
    entries: dict[str, SymbolEntries] = {}
    for symbol in available:
        symbol_candles = candles[symbol]
        train_count = cohort_train_counts.get(
            symbol,
            round(
                entries_per_bar
                * eligible_signal_bar_count(len(symbol_candles.train), first_train_bar)
            ),
        )
        train = _segment_entries(
            plan,
            symbol,
            "train",
            symbol_candles.train,
            train_count,
            first_train_bar,
            generator,
            cache,
        )
        validation = None
        if symbol_candles.validation is not None:
            validation_count = round(
                entries_per_bar * eligible_signal_bar_count(len(symbol_candles.validation), 0)
            )
            validation = _segment_entries(
                plan,
                symbol,
                "validation",
                symbol_candles.validation,
                validation_count,
                0,
                generator,
                cache,
            )
        entries[symbol] = SymbolEntries(train=train, validation=validation)
    return entries


def synthetic_signals(
    candles: Mapping[str, SymbolCandles], entries: Mapping[str, SymbolEntries]
) -> dict[str, SpecEntrySignals]:
    """Train and validation candles of each symbol joined, signals on their bars."""
    signals: dict[str, SpecEntrySignals] = {}
    for symbol, symbol_entries in entries.items():
        symbol_candles = candles[symbol]
        frames = [symbol_candles.train]
        signal_bars = [symbol_entries.train.signal_bars]
        if symbol_candles.validation is not None and symbol_entries.validation is not None:
            frames.append(symbol_candles.validation)
            signal_bars.append(symbol_entries.validation.signal_bars + len(symbol_candles.train))
        joined = pd.concat(frames, ignore_index=True)
        raw_entry_signals = np.zeros(len(joined), dtype=bool)
        raw_entry_signals[np.concatenate(signal_bars)] = True
        signals[symbol] = SpecEntrySignals(
            candles=joined,
            raw_entry_signals=pd.Series(raw_entry_signals, index=joined.index, dtype=bool),
            data_ready=pd.Series(True, index=joined.index, dtype=bool),
        )
    return signals


def synthetic_signals_loader(signals: Mapping[str, SpecEntrySignals]) -> SpecSignalsLoader:
    """The suite's signals loader over precomputed signals: [start, end) slices, raising
    ResearchDataNotFoundError where production would find no candles."""

    def load(
        spec: StrategySpec, symbol: str, start: datetime | None, end: datetime
    ) -> SpecEntrySignals:
        if symbol not in signals:
            raise ResearchDataNotFoundError(f"no research candles for {symbol}")
        symbol_signals = signals[symbol]
        in_range = _open_time_in_range(symbol_signals.candles, start, end)
        if not in_range.any():
            raise ResearchDataNotFoundError(
                f"no research candles for {symbol} between {start} and {end}"
            )
        return SpecEntrySignals(
            candles=symbol_signals.candles[in_range].reset_index(drop=True),
            raw_entry_signals=symbol_signals.raw_entry_signals[in_range].reset_index(drop=True),
            data_ready=symbol_signals.data_ready[in_range].reset_index(drop=True),
        )

    return load


def synthetic_candles_loader(candles: Mapping[str, SymbolCandles]) -> CandlesLoader:
    def load(symbol: str, timeframe: str, end: datetime) -> pd.DataFrame:
        if symbol not in candles or timeframe != CALIBRATION_TIMEFRAME:
            raise ResearchDataNotFoundError(f"no research candles for {symbol} {timeframe}")
        symbol_candles = candles[symbol]
        frames = [symbol_candles.train]
        if symbol_candles.validation is not None:
            frames.append(symbol_candles.validation)
        joined = pd.concat(frames, ignore_index=True)
        return joined[_open_time_in_range(joined, None, end)].reset_index(drop=True)

    return load


def run_calibration_run(
    plan: CalibrationRunPlan,
    candles: Mapping[str, SymbolCandles],
    market_config: MarketConfig,
    thresholds: ValidationThresholds | None = None,
    candidate_cache: CandidateCache | None = None,
) -> CalibrationRunRecord:
    started = time.perf_counter()
    spec = calibration_spec(plan)
    entries = draw_run_entries(plan, candles, market_config.symbols, candidate_cache)
    report = validate_spec(
        spec,
        synthetic_signals_loader(synthetic_signals(candles, entries)),
        market_config,
        random_seed=plan.suite_seed,
        candles_loader=synthetic_candles_loader(candles),
        thresholds=thresholds,
    )
    cohort_entries = [entries[symbol] for symbol in plan.cohort if symbol in entries]
    train_check = next(check for check in report.checks if check.name == TRAIN_BACKTEST)
    train_trade_count = train_check.metrics.get("trade_count")
    geometry = plan.exit_geometry
    return CalibrationRunRecord(
        kind=plan.kind,
        stream=plan.stream,
        run_index=plan.run_index,
        master_seed=plan.master_seed,
        run_seed=plan.run_seed,
        entry_seed=plan.entry_seed,
        suite_seed=plan.suite_seed,
        cohort=list(plan.cohort),
        stop_loss_fraction=geometry.stop_loss_fraction,
        take_profit_fraction=geometry.take_profit_fraction,
        max_hold_candles=geometry.max_hold_candles,
        target_train_trade_count=plan.target_train_trade_count,
        train_signal_counts={
            symbol: len(entries[symbol].train.signal_bars)
            for symbol in plan.cohort
            if symbol in entries
        },
        target_edge=plan.target_edge,
        train_tilts={
            symbol: tilt
            for symbol in plan.cohort
            if symbol in entries and (tilt := entries[symbol].train.tilt) is not None
        },
        train_entry_mean_return=_pooled_mean_return(entry.train for entry in cohort_entries),
        validation_entry_mean_return=_pooled_mean_return(
            entry.validation for entry in cohort_entries if entry.validation is not None
        ),
        train_profit_factor=_metric_json(train_check.metrics.get("profit_factor")),
        train_trade_count=train_trade_count if isinstance(train_trade_count, int) else None,
        checks=[_check_outcome(check) for check in report.checks],
        first_failed_check=first_failed_check(report.checks),
        passed=report.passed,
        seconds=round(time.perf_counter() - started, 2),
    )


def run_calibration(
    candles: Mapping[str, SymbolCandles],
    market_config: MarketConfig,
    *,
    master_seed: int,
    null_run_count: int = DEFAULT_NULL_RUN_COUNT,
    oracle_run_count_per_level: int = DEFAULT_ORACLE_RUN_COUNT_PER_LEVEL,
    edge_levels: Sequence[float] = DEFAULT_EDGE_LEVELS,
    thresholds: ValidationThresholds | None = None,
    progress_every: int = DEFAULT_PROGRESS_EVERY,
    clock: Clock | None = None,
) -> CalibrationReport:
    """Null runs first, then each edge level's oracle runs."""
    clock = clock or _utc_now
    thresholds = thresholds or ValidationThresholds()
    started_at = clock()
    cohort_pool = cohort_pool_of(market_config)
    plans = [
        calibration_run_plan("null", index, master_seed, cohort_pool)
        for index in range(null_run_count)
    ] + [
        calibration_run_plan("oracle", index, master_seed, cohort_pool, edge)
        for edge in edge_levels
        for index in range(oracle_run_count_per_level)
    ]
    log = logger.bind(master_seed=master_seed, total_runs=len(plans))
    log.info(
        "calibration_started",
        null_runs=null_run_count,
        oracle_runs_per_level=oracle_run_count_per_level,
        edge_levels=list(edge_levels),
        thresholds_version=thresholds.version,
    )
    candidate_cache: CandidateCache = {}
    records: list[CalibrationRunRecord] = []
    for plan in plans:
        records.append(
            run_calibration_run(plan, candles, market_config, thresholds, candidate_cache)
        )
        if len(records) % progress_every == 0 or len(records) == len(plans):
            log.info(
                "calibration_progress",
                completed=len(records),
                last_stream=plan.stream,
                full_funnel_passes=sum(record.passed for record in records),
                last_run_seconds=records[-1].seconds,
            )
    return CalibrationReport(
        master_seed=master_seed,
        thresholds_version=thresholds.version,
        null_baseline_simulation_count=thresholds.null_baseline_simulation_count,
        timeframe=CALIBRATION_TIMEFRAME,
        edge_levels=list(edge_levels),
        null_run_count=null_run_count,
        oracle_run_count_per_level=oracle_run_count_per_level,
        started_at=started_at,
        finished_at=clock(),
        runs=records,
    )


def load_calibration_candles(
    data_dir: Path, market_config: MarketConfig
) -> dict[str, SymbolCandles]:
    """Research candles of every universe symbol; the loader never reads data/final-test."""
    train_end = _utc_midnight(market_config.train_end)
    validation_end = _utc_midnight(market_config.final_test_cutoff)
    candles: dict[str, SymbolCandles] = {}
    for symbol in market_config.symbols:
        try:
            train = load_research_candles(data_dir, symbol, CALIBRATION_TIMEFRAME, None, train_end)
        except ResearchDataNotFoundError as error:
            logger.warning("calibration_symbol_without_train_data", symbol=symbol, error=str(error))
            continue
        try:
            validation: pd.DataFrame | None = load_research_candles(
                data_dir, symbol, CALIBRATION_TIMEFRAME, train_end, validation_end
            )
        except ResearchDataNotFoundError:
            validation = None
        candles[symbol] = SymbolCandles(train=train, validation=validation)
    return candles


def first_failed_check(checks: Sequence[CheckResult]) -> str | None:
    """The gate a run died at: the first failure in production order (validation_period
    is only not-run after an earlier failure, so the first failure always ran)."""
    return next((check.name for check in checks if not check.passed), None)


def clopper_pearson_interval(
    successes: int, trials: int, confidence: float = CONFIDENCE_LEVEL
) -> tuple[float, float]:
    """Exact binomial confidence interval for the success probability."""
    if trials <= 0 or not 0 <= successes <= trials:
        raise ValueError(f"need 0 <= successes <= trials and trials > 0, got {successes}/{trials}")
    tail = (1.0 - confidence) / 2
    lower = (
        0.0
        if successes == 0
        else _bisect_probability(
            lambda probability: 1.0 - _binomial_cdf(successes - 1, trials, probability),
            tail,
            rising=True,
        )
    )
    upper = (
        1.0
        if successes == trials
        else _bisect_probability(
            lambda probability: _binomial_cdf(successes, trials, probability), tail, rising=False
        )
    )
    return lower, upper


def render_calibration_summary(report: CalibrationReport) -> str:
    null_runs = [run for run in report.runs if run.kind == "null"]
    oracle_runs = [run for run in report.runs if run.kind == "oracle"]
    lines = [
        "# Funnel calibration",
        "",
        f"Master seed {report.master_seed}; thresholds {report.thresholds_version}"
        f" ({report.null_baseline_simulation_count} null-baseline simulations per run);"
        f" timeframe {report.timeframe}; {report.started_at.isoformat()} to"
        f" {report.finished_at.isoformat()}.",
        "",
        "Synthetic strategies through the production suite (docs/decisions.md, 2026-11-08"
        " funnel calibration). A null run has random entries, so a full-funnel pass is a false"
        " positive; an oracle run has entries tilted toward profitable holding windows, so a"
        " full-funnel failure is a false negative.",
        "",
        "## Null runs (false positives)",
        "",
    ]
    if null_runs:
        passes = sum(run.passed for run in null_runs)
        lower, upper = clopper_pearson_interval(passes, len(null_runs))
        train_side_passes = sum(_passed_train_side(run) for run in null_runs)
        lines += [
            f"{len(null_runs)} runs. Full-funnel passes: {passes}"
            f" (false-positive rate {_percent(passes / len(null_runs))}, exact 95% CI"
            f" {_percent(lower)} .. {_percent(upper)}). Train side passed (validation period"
            f" ran): {train_side_passes}. Mean entry return of the train signals, each filled"
            f" alone: {_percent(_mean_or_none(run.train_entry_mean_return for run in null_runs))}.",
            "",
            *_gate_depth_table(null_runs),
        ]
    else:
        lines.append("No null runs.")
    lines += ["", "## Oracle runs (power)", ""]
    if oracle_runs:
        levels = sorted({run.target_edge for run in oracle_runs if run.target_edge is not None})
        lines += [
            "Planted edge: target and realized mean after-cost return per train signal, each"
            " filled alone by the contract lifecycle.",
            "",
            "| Planted edge (target) | Runs | Mean realized edge | Train-side passes"
            " | Full-funnel passes | Power | Exact 95% CI |",
            "|---|---|---|---|---|---|---|",
        ]
        for level in levels:
            level_runs = [run for run in oracle_runs if run.target_edge == level]
            passes = sum(run.passed for run in level_runs)
            lower, upper = clopper_pearson_interval(passes, len(level_runs))
            realized = _mean_or_none(run.train_entry_mean_return for run in level_runs)
            lines.append(
                f"| {_percent(level)} | {len(level_runs)} | {_percent(realized)}"
                f" | {sum(_passed_train_side(run) for run in level_runs)} | {passes}"
                f" | {_percent(passes / len(level_runs))}"
                f" | {_percent(lower)} .. {_percent(upper)} |"
            )
        lines += [
            "",
            "Survivors after each gate (share of the level's runs still alive):",
            "",
            "| Gate | " + " | ".join(_percent(level) for level in levels) + " |",
            "|---|" + "---|" * len(levels),
        ]
        for gate_position, gate in enumerate(GATE_ORDER):
            shares = []
            for level in levels:
                level_runs = [run for run in oracle_runs if run.target_edge == level]
                survivors = sum(_survived_through(run, gate_position) for run in level_runs)
                shares.append(_percent(survivors / len(level_runs)))
            lines.append(f"| {gate} | " + " | ".join(shares) + " |")
        for level in levels:
            level_runs = [run for run in oracle_runs if run.target_edge == level]
            lines += ["", f"### Planted edge {_percent(level)}", "", *_gate_depth_table(level_runs)]
    else:
        lines.append("No oracle runs.")
    lines += ["", "## Which gates kill", ""]
    lines.append(_top_killer_line("nulls (false positives stopped)", null_runs))
    lines.append(_top_killer_line("true edges (oracle runs lost)", oracle_runs))
    return "\n".join(lines) + "\n"


def save_calibration_report(artifacts_dir: Path, report: CalibrationReport) -> Path:
    directory = (
        artifacts_dir
        / CALIBRATION_SUBDIRECTORY
        / report.finished_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    directory.mkdir(parents=True, exist_ok=True)
    (directory / REPORT_JSON_NAME).write_text(
        json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
    )
    (directory / REPORT_MARKDOWN_NAME).write_text(render_calibration_summary(report))
    return directory


def _segment_entries(
    plan: CalibrationRunPlan,
    symbol: str,
    segment: Segment,
    candles: pd.DataFrame,
    count: int,
    first_eligible_bar: int,
    generator: np.random.Generator,
    cache: CandidateCache,
) -> SegmentEntries:
    geometry = plan.exit_geometry
    if plan.target_edge is None:
        bars = null_signal_bars(
            len(candles), count, first_eligible_bar, geometry.minimum_entry_spacing, generator
        )
        return SegmentEntries(bars, entry_returns_of(candles, geometry, bars), tilt=None)
    key = (symbol, segment, geometry)
    if key not in cache:
        cache[key] = candidate_entry_returns(candles, geometry, first_eligible_bar)
    candidate_bars, candidate_returns = cache[key]
    if not len(candidate_bars) or count <= 0:
        return SegmentEntries(
            np.array([], dtype=np.int64), np.array([], dtype=np.float64), tilt=0.0
        )
    tilt = solve_tilt(candidate_returns, plan.target_edge)
    bars = tilted_signal_bars(
        candidate_bars,
        tilted_weights(candidate_returns, tilt),
        count,
        geometry.minimum_entry_spacing,
        generator,
    )
    returns_by_bar = dict(zip(candidate_bars.tolist(), candidate_returns.tolist(), strict=True))
    returns = np.array([returns_by_bar[int(bar)] for bar in bars], dtype=np.float64)
    return SegmentEntries(bars, returns, tilt=tilt)


def _signal_return(prices: BarPrices, signal_bar: int, rules: ExitRules) -> float:
    entry_bar = signal_bar + 1
    if entry_bar >= len(prices):
        return math.nan
    entry_price = entry_fill_price(prices, entry_bar, STANDARD_SLIPPAGE_FRACTION)
    closing = position_exit(prices, entry_bar, entry_price, rules, STANDARD_SLIPPAGE_FRACTION)
    if closing is None:
        return math.nan
    return return_after_fees(entry_price, closing.price, STANDARD_FEE_RATE)


def _pooled_mean_return(segments: Iterable[SegmentEntries]) -> float | None:
    returns = np.concatenate(
        [np.asarray(segment.entry_returns, dtype=np.float64) for segment in segments]
        or [np.array([], dtype=np.float64)]
    )
    closed = returns[~np.isnan(returns)]
    return float(closed.mean()) if len(closed) else None


def _open_time_in_range(
    candles: pd.DataFrame, start: datetime | None, end: datetime
) -> "np.ndarray[Any, np.dtype[np.bool_]]":
    open_times = candles["open_time"].to_numpy(dtype=np.int64)
    in_range = open_times < milliseconds_from_datetime(end)
    if start is not None:
        in_range &= open_times >= milliseconds_from_datetime(start)
    return in_range


def _check_outcome(check: CheckResult) -> CheckOutcome:
    return CheckOutcome(
        name=check.name,
        passed=check.passed,
        ran=check.ran,
        metrics={name: _metric_json(value) for name, value in check.metrics.items()},
    )


def _metric_json(value: MetricValue | None) -> MetricJson:
    """JSON-safe metric: numpy scalars to Python, non-finite floats to their names."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return {str(key): int(item) for key, item in value.items()}
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        number = float(value)
        return number if math.isfinite(number) else str(number)
    raise TypeError(f"unexpected metric value {value!r}")


def _seed_from(sequence: np.random.SeedSequence) -> int:
    state = int(sequence.generate_state(1, np.uint64)[0])
    return state >> (64 - SEED_BITS)


def _binomial_cdf(successes: int, trials: int, probability: float) -> float:
    """P(X <= successes) for X ~ Binomial(trials, probability), summed in log space."""
    if probability <= 0.0:
        return 1.0
    if probability >= 1.0:
        return 1.0 if successes >= trials else 0.0
    log_probability = math.log(probability)
    log_complement = math.log1p(-probability)
    log_terms = [
        math.lgamma(trials + 1)
        - math.lgamma(count + 1)
        - math.lgamma(trials - count + 1)
        + count * log_probability
        + (trials - count) * log_complement
        for count in range(successes + 1)
    ]
    largest = max(log_terms)
    return min(1.0, math.exp(largest) * sum(math.exp(term - largest) for term in log_terms))


def _bisect_probability(
    tail_probability: Callable[[float], float], target: float, *, rising: bool
) -> float:
    low, high = 0.0, 1.0
    for _ in range(BINOMIAL_BISECTION_STEPS):
        middle = (low + high) / 2
        below_target = tail_probability(middle) < target
        if below_target == rising:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _passed_train_side(run: CalibrationRunRecord) -> bool:
    return all(check.passed for check in run.checks if check.name in TRAIN_SIDE_GATES)


def _survived_through(run: CalibrationRunRecord, gate_position: int) -> bool:
    if run.first_failed_check is None:
        return True
    return GATE_ORDER.index(run.first_failed_check) > gate_position


def _gate_depth_table(runs: Sequence[CalibrationRunRecord]) -> list[str]:
    lines = [
        "| Gate | Died here (first failure) | Survivors after gate | Passed where run |",
        "|---|---|---|---|",
    ]
    for gate_position, gate in enumerate(GATE_ORDER):
        died_here = sum(run.first_failed_check == gate for run in runs)
        survivors = sum(_survived_through(run, gate_position) for run in runs)
        ran = [check for run in runs for check in run.checks if check.name == gate and check.ran]
        passed_where_run = (
            f"{sum(check.passed for check in ran)} of {len(ran)}" if ran else "never ran"
        )
        lines.append(f"| {gate} | {died_here} | {survivors} | {passed_where_run} |")
    lines.append(f"| full funnel | | {sum(run.passed for run in runs)} | |")
    return lines


def _top_killer_line(label: str, runs: Sequence[CalibrationRunRecord]) -> str:
    deaths = {gate: sum(run.first_failed_check == gate for run in runs) for gate in GATE_ORDER}
    if not runs or not any(deaths.values()):
        return f"- Most {label}: none."
    killer = max(GATE_ORDER, key=lambda gate: deaths[gate])
    marginal_failures = {
        gate: sum(
            not check.passed
            for run in runs
            for check in run.checks
            if check.name == gate and check.ran
        )
        for gate in TRAIN_SIDE_GATES
    }
    marginal_killer = max(TRAIN_SIDE_GATES, key=lambda gate: marginal_failures[gate])
    return (
        f"- Most {label}: {killer} is the first failure of {deaths[killer]} of {len(runs)}"
        f" runs; the train-side gate failed most often regardless of order is"
        f" {marginal_killer} ({marginal_failures[marginal_killer]} of {len(runs)})."
    )


def _mean_or_none(values: Iterable[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def _utc_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)
