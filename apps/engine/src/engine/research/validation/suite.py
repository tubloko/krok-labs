"""The validation gauntlet: runs every check on a spec, in the pre-registered order.

Entry signals arrive through an injected loader, so the suite's logic is testable on
small synthetic candles; every fill comes from the contract executor
(engine.research.execution). Every check except cross_asset judges the spec symbols on
one shared account (validation.shared_account), because that is what the scanner trades.
"""

import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd
import structlog

from engine.research.loader import ResearchDataNotFoundError, load_research_candles
from engine.research.validation.checks import (
    WALK_FORWARD,
    CheckResult,
    JudgedOutcome,
    RunFailure,
    ValidationThresholds,
    WindowNotEvaluable,
    check_cross_asset,
    check_null_baseline,
    check_parameter_neighborhood,
    check_profit_concentration,
    check_regime_split,
    check_train_backtest,
    check_validation_period,
    check_walk_forward,
    validation_period_not_run,
)
from engine.research.validation.null_baseline import NullBaselineSymbol, null_profit_factors
from engine.research.validation.perturbation import parameter_variants
from engine.research.validation.regime import classify_btc_regime, regime_window_candles
from engine.research.validation.shared_account import SharedAccountRun, simulate_shared_account
from engine.research.validation.windows import DateRange, walk_forward_windows
from engine.settings import MarketConfig
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.interpreter import (
    BTC_SYMBOL,
    SpecEntrySignals,
    required_entry_data_sources,
    spec_entry_signals,
)
from engine.strategyspec.spec import StrategySpec

STANDARD_FEE_RATE: Final = 0.001
STANDARD_SLIPPAGE_FRACTION: Final = 0.0005
# research_runs.random_seed is a signed bigint.
RANDOM_SEED_BITS: Final = 63
# cross_asset asks whether the rule works on a coin, so each coin trades the whole account
# alone: the spec's equity_fraction is sized for its own symbol count and would shrink a
# lone symbol's drawdown below what the catastrophe gate is meant to see.
CROSS_ASSET_EQUITY_FRACTION: Final = 1.0

# start None means from the first candle of the data.
SpecSignalsLoader = Callable[[StrategySpec, str, datetime | None, datetime], SpecEntrySignals]
# (symbol, timeframe, end) -> research candles from the first one up to end.
CandlesLoader = Callable[[str, str, datetime], pd.DataFrame]
Clock = Callable[[], datetime]
SymbolSignals = tuple[str, SpecEntrySignals | RunFailure]

logger = structlog.get_logger()


@dataclass(frozen=True)
class ValidationReport:
    spec: StrategySpec
    spec_symbols: tuple[str, ...]
    universe_symbols: tuple[str, ...]
    train_start: datetime | None
    train_end: datetime
    validation_end: datetime
    checks: tuple[CheckResult, ...]
    thresholds: ValidationThresholds
    started_at: datetime
    finished_at: datetime
    # Seeds the bootstrap interval and the null-baseline simulations.
    random_seed: int | None = None

    @property
    def spec_name(self) -> str:
        return self.spec.name

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)


def validation_random_seed(dataset_fingerprint: str, strategy_identity: str) -> int:
    """Same data and same strategy, same seed: reruns reproduce the random checks exactly."""
    digest = hashlib.sha256(f"{dataset_fingerprint}{strategy_identity}".encode()).digest()
    return int.from_bytes(digest[:8], "big") >> (64 - RANDOM_SEED_BITS)


def production_signals_loader(data_dir: Path) -> SpecSignalsLoader:
    def load(
        spec: StrategySpec, symbol: str, start: datetime | None, end: datetime
    ) -> SpecEntrySignals:
        return spec_entry_signals(spec, symbol, data_dir, start, end)

    return load


def research_candles_loader(data_dir: Path) -> CandlesLoader:
    def load(symbol: str, timeframe: str, end: datetime) -> pd.DataFrame:
        return load_research_candles(data_dir, symbol, timeframe, None, end)

    return load


def validate_spec(
    spec: StrategySpec,
    signals_loader: SpecSignalsLoader,
    market_config: MarketConfig,
    data_dir: Path | None = None,
    *,
    random_seed: int,
    candles_loader: CandlesLoader | None = None,
    thresholds: ValidationThresholds | None = None,
    clock: Clock | None = None,
) -> ValidationReport:
    """Runs the train-side checks, then the validation period only if all of them passed.

    BTC candles for the regime split come from candles_loader, or from the research data
    under data_dir when no loader is given; they must be the candles signals_loader reads
    on train. random_seed drives the bootstrap interval and the null-baseline simulations
    (validation_random_seed); thresholds.null_baseline_simulation_count sets how many.
    """
    thresholds = thresholds or ValidationThresholds()
    clock = clock or _utc_now
    if candles_loader is None:
        if data_dir is None:
            raise ValueError("pass data_dir or candles_loader for the regime split")
        candles_loader = research_candles_loader(data_dir)
    started_at = clock()
    spec_symbols = tuple(spec.symbols)
    train_end = _utc_midnight(market_config.train_end)
    validation_end = _utc_midnight(market_config.final_test_cutoff)
    bootstrap_generator, null_generator = (
        np.random.default_rng(child) for child in np.random.SeedSequence(random_seed).spawn(2)
    )
    log = logger.bind(strategy=spec.name, symbols=list(spec_symbols), timeframe=spec.timeframe)

    def load(
        variant: StrategySpec, symbol: str, start: datetime | None, end: datetime
    ) -> SpecEntrySignals | RunFailure:
        try:
            return signals_loader(variant, symbol, start, end)
        except ResearchDataNotFoundError as error:
            log.warning("validation_signals_no_data", run_symbol=symbol, error=str(error))
            return RunFailure(str(error))

    def load_spec_symbols(
        variant: StrategySpec, start: datetime | None, end: datetime
    ) -> list[SymbolSignals]:
        return [(symbol, load(variant, symbol, start, end)) for symbol in variant.symbols]

    def shared_account(
        variant: StrategySpec, start: datetime | None, end: datetime
    ) -> JudgedOutcome:
        return shared_account_outcome(variant, load_spec_symbols(variant, start, end))

    def walk_forward_window(window: DateRange) -> JudgedOutcome | WindowNotEvaluable:
        symbol_signals = load_spec_symbols(spec, window.start, window.end)
        reason = _not_evaluable_reason(spec, symbol_signals)
        if reason is not None:
            return WindowNotEvaluable(reason)
        return shared_account_outcome(spec, symbol_signals)

    def cross_asset_run(symbol: str, signals: SpecEntrySignals | RunFailure) -> JudgedOutcome:
        if isinstance(signals, RunFailure):
            return signals
        return simulate_shared_account(
            spec,
            [(symbol, signals)],
            {},
            STANDARD_FEE_RATE,
            STANDARD_SLIPPAGE_FRACTION,
            CROSS_ASSET_EQUITY_FRACTION,
        )

    train_signals = load_spec_symbols(spec, None, train_end)
    train_outcome = shared_account_outcome(spec, train_signals)
    train_start = _first_bar_time(train_outcome)
    checks = [check_train_backtest(train_outcome, thresholds, bootstrap_generator)]

    null_started = time.perf_counter()
    null_outcome = _null_baseline_profit_factors(
        spec, train_signals, train_outcome, thresholds, null_generator
    )
    log.info(
        "null_baseline_simulated",
        seconds=round(time.perf_counter() - null_started, 2),
        simulations=None if isinstance(null_outcome, RunFailure) else len(null_outcome),
    )
    checks.append(check_null_baseline(train_outcome, null_outcome, thresholds))
    checks.append(check_profit_concentration(train_outcome, thresholds))

    if train_start is None:
        checks.append(
            CheckResult(WALK_FORWARD, False, "Train backtest has no data range to split.")
        )
    else:
        windows = walk_forward_windows(train_start, train_end)
        checks.append(
            check_walk_forward(
                [(window, walk_forward_window(window)) for window in windows], thresholds
            )
        )

    checks.append(
        check_parameter_neighborhood(
            [
                (variant, shared_account(variant.spec, None, train_end))
                for variant in parameter_variants(spec)
            ],
            thresholds,
        )
    )

    train_signals_by_symbol = dict(train_signals)
    checks.append(
        check_cross_asset(
            [
                (
                    symbol,
                    cross_asset_run(
                        symbol,
                        train_signals_by_symbol[symbol]
                        if symbol in train_signals_by_symbol
                        else load(_with_only_symbol(spec, symbol), symbol, None, train_end),
                    ),
                )
                for symbol in market_config.symbols
            ],
            thresholds,
        )
    )

    checks.append(
        check_regime_split(
            train_outcome,
            _btc_regime(candles_loader, spec.timeframe, train_end),
            spec.timeframe,
            thresholds,
        )
    )
    for check in checks:
        log.info("validation_check_finished", check=check.name, passed=check.passed)

    failed_check_names = [check.name for check in checks if not check.passed]
    if failed_check_names:
        checks.append(validation_period_not_run(failed_check_names))
    else:
        log.info(
            "validation_period_touched",
            start=train_end.isoformat(),
            end=validation_end.isoformat(),
        )
        checks.append(
            check_validation_period(shared_account(spec, train_end, validation_end), thresholds)
        )
        log.info("validation_check_finished", check=checks[-1].name, passed=checks[-1].passed)

    return ValidationReport(
        spec=spec,
        spec_symbols=spec_symbols,
        universe_symbols=tuple(market_config.symbols),
        train_start=train_start,
        train_end=train_end,
        validation_end=validation_end,
        checks=tuple(checks),
        thresholds=thresholds,
        started_at=started_at,
        finished_at=clock(),
        random_seed=random_seed,
    )


def shared_account_outcome(
    spec: StrategySpec, symbol_signals: Sequence[SymbolSignals]
) -> SharedAccountRun | RunFailure:
    """The account of the symbols that ran; a failure only when none did."""
    ran: list[tuple[str, SpecEntrySignals]] = []
    missing: dict[str, str] = {}
    for symbol, signals in symbol_signals:
        if isinstance(signals, RunFailure):
            missing[symbol] = signals.reason
        else:
            ran.append((symbol, signals))
    if not ran:
        return RunFailure("; ".join(f"{symbol}: {reason}" for symbol, reason in missing.items()))
    return simulate_shared_account(
        spec, ran, missing, STANDARD_FEE_RATE, STANDARD_SLIPPAGE_FRACTION, spec.equity_fraction
    )


def _not_evaluable_reason(
    spec: StrategySpec, symbol_signals: Sequence[SymbolSignals]
) -> str | None:
    """Why no spec symbol can signal in a window for lack of data, or None when one can."""
    ran = [signals for _, signals in symbol_signals if not isinstance(signals, RunFailure)]
    if not ran:
        return "no spec symbol has research candles"
    if any(bool(signals.data_ready.any()) for signals in ran):
        return None
    sources = " and ".join(sorted(required_entry_data_sources(spec))) or "the entry's"
    return f"no spec symbol has {sources} data"


def _null_baseline_profit_factors(
    spec: StrategySpec,
    train_signals: Sequence[SymbolSignals],
    train_outcome: SharedAccountRun | RunFailure,
    thresholds: ValidationThresholds,
    generator: np.random.Generator,
) -> list[float | None] | RunFailure:
    """Symbols whose train signals could not load are left out, as in the strategy's account.

    Each symbol is drawn as many entries as the strategy's account accepted there (every
    position, the one open at the end included; entries skipped for cash do not count).
    """
    if isinstance(train_outcome, RunFailure):
        return train_outcome
    minimum_first_bar = required_history_bars(spec)
    symbols = [
        NullBaselineSymbol(
            symbol,
            signals.candles,
            entry_count=train_outcome.symbol_summaries[symbol].accepted_entry_count,
            first_eligible_bar=max(minimum_first_bar, _first_data_ready_bar(signals)),
        )
        for symbol, signals in train_signals
        if not isinstance(signals, RunFailure)
    ]
    return null_profit_factors(
        symbols,
        spec,
        STANDARD_FEE_RATE,
        STANDARD_SLIPPAGE_FRACTION,
        thresholds.null_baseline_simulation_count,
        generator,
    )


def _first_data_ready_bar(signals: SpecEntrySignals) -> int:
    ready_bars = np.flatnonzero(signals.data_ready.to_numpy(dtype=bool))
    return int(ready_bars[0]) if len(ready_bars) else len(signals.candles)


def _btc_regime(
    loader: CandlesLoader, timeframe: str, train_end: datetime
) -> "pd.Series[str] | RunFailure":
    try:
        btc_candles = loader(BTC_SYMBOL, timeframe, train_end)
    except ResearchDataNotFoundError as error:
        return RunFailure(str(error))
    return classify_btc_regime(btc_candles, regime_window_candles(timeframe))


def _with_only_symbol(spec: StrategySpec, symbol: str) -> StrategySpec:
    dumped = spec.model_dump()
    dumped["symbols"] = [symbol]
    return StrategySpec.model_validate(dumped)


def _first_bar_time(outcome: JudgedOutcome) -> datetime | None:
    if isinstance(outcome, RunFailure) or outcome.equity_curve.empty:
        return None
    first: datetime = pd.Timestamp(outcome.equity_curve.index[0]).to_pydatetime()
    return first


def _utc_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)
