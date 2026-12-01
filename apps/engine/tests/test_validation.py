"""Pass/fail logic of each validation check, and the suite's gating on a planted market."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from structlog.testing import capture_logs

from engine.cli import main
from engine.research.backtest import BacktestResult, PerformanceMetrics
from engine.research.loader import ResearchDataNotFoundError
from engine.research.validation.checks import (
    CheckResult,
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
)
from engine.research.validation.perturbation import ParameterVariant
from engine.research.validation.suite import (
    ValidationReport,
    production_signals_loader,
    validate_spec,
)
from engine.research.validation.windows import DateRange
from engine.settings import MarketConfig
from engine.strategyspec.interpreter import SpecEntrySignals
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

THRESHOLDS = ValidationThresholds()
FOUR_HOURS = 4 * 3_600_000
DATA_START = datetime(2017, 8, 17, 4, tzinfo=UTC)
TRAIN_END = datetime(2024, 11, 1, tzinfo=UTC)
FINAL_TEST_CUTOFF = datetime(2026, 5, 1, tzinfo=UTC)
MARKET_CONFIG = MarketConfig(
    symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"],
    aggregated_timeframes=["4h"],
    final_test_cutoff=FINAL_TEST_CUTOFF.date(),
    train_end=TRAIN_END.date(),
)
SPEC = StrategySpec.model_validate(
    {
        "name": "fake",
        "symbols": ["ETHUSDT"],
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
        "max_hold_candles": 12,
        "equity_fraction": 1.0,
    }
)
NO_TRADES = pd.DataFrame({"entry_time": pd.to_datetime([], utc=True), "pnl": [], "status": []})


def backtest_result(
    profit_factor: float | None,
    trade_count: int,
    max_drawdown_fraction: float = 0.1,
    trades: pd.DataFrame = NO_TRADES,
) -> BacktestResult:
    metrics = PerformanceMetrics(
        trade_count=trade_count,
        win_rate=None,
        average_win_fraction=None,
        average_loss_fraction=None,
        profit_factor=profit_factor,
        total_return_fraction=0.0,
        max_drawdown_fraction=max_drawdown_fraction,
        sharpe_ratio=None,
        total_fees_paid=0.0,
        position_open_at_end=False,
    )
    return BacktestResult(
        after_costs=metrics,
        before_costs=metrics,
        equity_curve=pd.Series([10_000.0], index=pd.DatetimeIndex([DATA_START])),
        trades=trades,
    )


@pytest.mark.parametrize(
    ("profit_factor", "trade_count", "max_drawdown_fraction", "passed"),
    [
        (1.05, 40, 0.50, True),
        (1.04, 40, 0.50, False),
        (1.05, 39, 0.50, False),
        (1.05, 40, 0.51, False),
        (None, 40, 0.1, False),
    ],
)
def test_train_backtest_thresholds_are_inclusive(
    profit_factor: float | None, trade_count: int, max_drawdown_fraction: float, passed: bool
) -> None:
    outcome = backtest_result(profit_factor, trade_count, max_drawdown_fraction)

    assert check_train_backtest(outcome, THRESHOLDS).passed is passed


def test_train_backtest_without_trades_or_data_fails_with_the_reason() -> None:
    no_trades = check_train_backtest(backtest_result(None, 0), THRESHOLDS)
    no_data = check_train_backtest(RunFailure("no research candles"), THRESHOLDS)

    assert not no_trades.passed
    assert "No closed trades" in no_trades.detail
    assert not no_data.passed
    assert "no research candles" in no_data.detail


@pytest.mark.parametrize(
    ("profit_factor", "trade_count", "max_drawdown_fraction", "passed"),
    [
        (1.05, 10, 0.35, True),
        (1.04, 10, 0.35, False),
        (1.05, 9, 0.35, False),
        (1.05, 10, 0.36, False),
    ],
)
def test_validation_period_thresholds(
    profit_factor: float, trade_count: int, max_drawdown_fraction: float, passed: bool
) -> None:
    outcome = backtest_result(profit_factor, trade_count, max_drawdown_fraction)

    assert check_validation_period(outcome, THRESHOLDS).passed is passed


def windows_with(
    outcomes: Sequence[BacktestResult | RunFailure | WindowNotEvaluable],
) -> list[tuple[DateRange, BacktestResult | RunFailure | WindowNotEvaluable]]:
    window = DateRange(DATA_START, TRAIN_END)
    return [(window, outcome) for outcome in outcomes]


PROFITABLE_WINDOW = backtest_result(1.2, 20)
UNPROFITABLE_WINDOW = backtest_result(0.9, 20)
NO_FUNDING_YET = WindowNotEvaluable("no spec symbol has funding data")


def test_walk_forward_passes_at_sixty_percent_of_windows_profitable() -> None:
    four_of_six = [PROFITABLE_WINDOW] * 4 + [UNPROFITABLE_WINDOW] * 2
    three_of_six = [PROFITABLE_WINDOW] * 3 + [UNPROFITABLE_WINDOW] * 3

    assert check_walk_forward(windows_with(four_of_six), THRESHOLDS).passed
    assert not check_walk_forward(windows_with(three_of_six), THRESHOLDS).passed


def test_walk_forward_window_needs_profit_factor_above_one_on_five_trades() -> None:
    break_even = backtest_result(1.0, 20)
    too_few_trades = backtest_result(5.0, 4)
    no_data = RunFailure("no candles")

    result = check_walk_forward(
        windows_with(
            [PROFITABLE_WINDOW, break_even, too_few_trades, no_data, PROFITABLE_WINDOW] * 2
        ),
        THRESHOLDS,
    )

    assert result.metrics["profitable_window_count"] == 4
    assert result.metrics["evaluable_window_count"] == 10
    assert not result.passed


def test_walk_forward_leaves_windows_without_the_entry_data_out_of_the_denominator() -> None:
    # 4 of 6 evaluable windows profitable (66.7%) passes; counting the excluded window as
    # not profitable, as v2-audit did, would make it 4 of 7 (57.1%) and fail.
    result = check_walk_forward(
        windows_with([NO_FUNDING_YET, *[PROFITABLE_WINDOW] * 4, *[UNPROFITABLE_WINDOW] * 2]),
        THRESHOLDS,
    )

    assert result.passed
    assert result.metrics["window_count"] == 7
    assert result.metrics["evaluable_window_count"] == 6
    assert result.metrics["excluded_window_count"] == 1
    assert result.metrics["profitable_window_fraction"] == pytest.approx(4 / 6)
    assert "no spec symbol has funding data" in str(result.metrics["excluded_window_reasons"])


def test_walk_forward_fails_with_fewer_than_six_evaluable_windows() -> None:
    result = check_walk_forward(
        windows_with([NO_FUNDING_YET] * 2 + [PROFITABLE_WINDOW] * 5), THRESHOLDS
    )

    assert not result.passed
    assert "insufficient evaluable windows" in result.detail
    assert result.metrics["evaluable_window_count"] == 5
    assert result.metrics["profitable_window_fraction"] == 1.0


def variant_outcomes(
    *profit_factors: float | None,
) -> list[tuple[ParameterVariant, BacktestResult | RunFailure]]:
    return [
        (
            ParameterVariant(f"variant {i}", "stop_loss_fraction", 0.03, 0.036, SPEC),
            backtest_result(profit_factor, 0 if profit_factor is None else 50),
        )
        for i, profit_factor in enumerate(profit_factors)
    ]


def test_parameter_neighborhood_fails_when_any_variant_collapses_below_one() -> None:
    assert check_parameter_neighborhood(variant_outcomes(1.0, 1.5), THRESHOLDS).passed
    assert not check_parameter_neighborhood(variant_outcomes(0.99, 1.5), THRESHOLDS).passed


def test_parameter_neighborhood_variant_without_trades_counts_as_collapsed() -> None:
    result = check_parameter_neighborhood(variant_outcomes(1.5, None), THRESHOLDS)

    assert not result.passed
    assert result.metrics["collapsed_variant_count"] == 1


def test_cross_asset_needs_forty_percent_profitable_symbols() -> None:
    profitable = backtest_result(1.0, 50)
    unprofitable = backtest_result(0.9, 50)
    symbols = ["A", "B", "C", "D", "E"]

    two_of_five = list(zip(symbols, [profitable] * 2 + [unprofitable] * 3, strict=True))
    one_of_five = list(zip(symbols, [profitable] + [unprofitable] * 4, strict=True))

    assert check_cross_asset(two_of_five, THRESHOLDS).passed
    assert not check_cross_asset(one_of_five, THRESHOLDS).passed


def test_cross_asset_fails_on_any_catastrophic_drawdown() -> None:
    profitable = backtest_result(2.0, 50, max_drawdown_fraction=0.60)
    catastrophic = backtest_result(2.0, 50, max_drawdown_fraction=0.61)
    others = [("A", profitable), ("C", profitable), ("D", profitable)]

    assert check_cross_asset([*others, ("B", profitable)], THRESHOLDS).passed
    result = check_cross_asset([*others, ("B", catastrophic)], THRESHOLDS)
    assert not result.passed
    assert "B" in result.detail


def test_cross_asset_skips_symbols_without_data_instead_of_counting_them_as_losses() -> None:
    profitable = backtest_result(1.5, 50)
    unprofitable = backtest_result(0.9, 50)
    no_data = RunFailure("no research candles")
    # 2 of 5 with data are profitable (40%): a pass. Counting the three symbols without
    # data as losses would make it 2 of 8 (25%) and fail.
    outcomes = list(
        zip(
            ["A", "B", "C", "D", "E", "F", "G", "H"],
            [profitable] * 2 + [unprofitable] * 3 + [no_data] * 3,
            strict=True,
        )
    )

    result = check_cross_asset(outcomes, THRESHOLDS)

    assert result.passed
    assert result.metrics["symbol_count"] == 5
    assert result.metrics["profitable_symbol_fraction"] == 0.4
    assert result.metrics["missing_symbols"] == "F, G, H"
    assert "Skipped 3 of 8 universe symbols without research data" in result.detail


def test_cross_asset_fails_with_fewer_than_four_symbols_with_data() -> None:
    profitable = backtest_result(2.0, 50)
    no_data = RunFailure("no research candles")

    three_with_data = check_cross_asset(
        [("A", profitable), ("B", profitable), ("C", profitable), ("D", no_data)], THRESHOLDS
    )
    four_with_data = check_cross_asset(
        [("A", profitable), ("B", profitable), ("C", profitable), ("D", profitable)], THRESHOLDS
    )

    assert not three_with_data.passed
    assert "too little evidence" in three_with_data.detail
    assert three_with_data.metrics["missing_symbols"] == "D"
    assert four_with_data.passed
    assert four_with_data.metrics["missing_symbols"] == ""


def trades_frame(entry_bars: list[int], pnl: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "entry_time": pd.to_datetime(
                [bar * FOUR_HOURS for bar in entry_bars], unit="ms", utc=True
            ),
            "pnl": pnl,
            "status": ["Closed"] * len(pnl),
        }
    )


REGIMES = pd.Series(
    ["above_sma"] * 20 + ["below_sma"] * 20, index=[bar * FOUR_HOURS for bar in range(40)]
)


def regime_outcome(above_pnl: list[float], below_pnl: list[float]) -> BacktestResult:
    # Entry bar k + 1 fills a signal on bar k.
    entry_bars = [1 + i for i in range(len(above_pnl))] + [21 + i for i in range(len(below_pnl))]
    trades = trades_frame(entry_bars, above_pnl + below_pnl)
    return backtest_result(1.0, len(trades), trades=trades)


def test_regime_with_ten_trades_needs_profit_factor_of_at_least_point_eight() -> None:
    # Gross profit 8 against gross loss 10: profit factor exactly 0.8.
    holds = regime_outcome([1.0] * 8 + [-5.0, -5.0], [])
    fails = regime_outcome([1.0] * 8 + [-5.0, -5.1], [])

    assert check_regime_split(holds, REGIMES, "4h", THRESHOLDS).passed
    assert not check_regime_split(fails, REGIMES, "4h", THRESHOLDS).passed


def test_regime_with_fewer_than_ten_trades_is_not_judged() -> None:
    outcome = regime_outcome([2.0] * 9 + [-1.0], [-1.0] * 9)

    assert check_regime_split(outcome, REGIMES, "4h", THRESHOLDS).passed


def test_regime_split_fails_when_no_regime_has_enough_trades() -> None:
    outcome = regime_outcome([2.0] * 9, [2.0] * 9)

    result = check_regime_split(outcome, REGIMES, "4h", THRESHOLDS)

    assert not result.passed
    assert "nothing to judge" in result.detail


# The suite runs the real executor on a planted market: every SIGNAL_EVERY bars a signal,
# followed by a RALLY_BARS rally that the entry catches and its time exit leaves; between
# rallies the price drifts down, so random timing mostly loses. Seven walk-forward windows
# fit between the data start and train_end, and the validation period has data too.
PLANTED_DATA_START = datetime(2021, 1, 1, tzinfo=UTC)
FIRST_SIGNAL_BAR = 300
SIGNAL_EVERY = 40
RALLY_BARS = 12
SUITE_THRESHOLDS = replace(THRESHOLDS, null_baseline_simulation_count=2)


def planted_bar_count() -> int:
    return int((FINAL_TEST_CUTOFF - PLANTED_DATA_START).total_seconds() * 1000) // FOUR_HOURS


def candles_from_closes(
    first_open_time: int, close: "np.ndarray[Any, np.dtype[np.float64]]"
) -> pd.DataFrame:
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame(
        {
            "open_time": first_open_time + FOUR_HOURS * np.arange(len(close), dtype=np.int64),
            "open": open_,
            "high": np.maximum(open_, close),
            "low": np.minimum(open_, close),
            "close": close,
            "volume": np.ones(len(close)),
        }
    )


def planted_market() -> tuple[pd.DataFrame, "np.ndarray[Any, np.dtype[np.bool_]]"]:
    bar_count = planted_bar_count()
    signals = np.zeros(bar_count, dtype=bool)
    signals[FIRST_SIGNAL_BAR : bar_count - RALLY_BARS - 2 : SIGNAL_EVERY] = True
    log_returns = np.full(bar_count, np.log(0.997))
    for signal_bar in np.flatnonzero(signals):
        log_returns[signal_bar + 1 : signal_bar + 1 + RALLY_BARS] = np.log(1.006)
    close = 1000.0 * np.exp(np.cumsum(log_returns))
    return candles_from_closes(milliseconds_from_datetime(PLANTED_DATA_START), close), signals


PLANTED_CANDLES, PLANTED_SIGNALS = planted_market()


class PlantedMarketLoader:
    """Every symbol trades the planted market; records every signal request.

    Bars before data_from have no data for the entry (as before a funding history
    starts): no signal fires there and data_ready is False.
    """

    def __init__(
        self,
        candles: pd.DataFrame = PLANTED_CANDLES,
        signals: "np.ndarray[Any, np.dtype[np.bool_]]" = PLANTED_SIGNALS,
        missing_symbols: frozenset[str] = frozenset(),
        data_from: datetime | None = None,
    ) -> None:
        self.candles = candles
        self.signals = signals
        self.missing_symbols = missing_symbols
        self.data_from = data_from
        self.calls: list[tuple[str, str, datetime | None, datetime]] = []

    def __call__(
        self, spec: StrategySpec, symbol: str, start: datetime | None, end: datetime
    ) -> SpecEntrySignals:
        self.calls.append((spec.name, symbol, start, end))
        if symbol in self.missing_symbols:
            raise ResearchDataNotFoundError(f"no {symbol} candles")
        open_time = self.candles["open_time"].to_numpy()
        in_range = open_time < milliseconds_from_datetime(end)
        if start is not None:
            in_range &= open_time >= milliseconds_from_datetime(start)
        if not in_range.any():
            raise ResearchDataNotFoundError(f"no {symbol} candles between {start} and {end}")
        data_ready = np.ones(len(open_time), dtype=bool)
        if self.data_from is not None:
            data_ready = open_time >= milliseconds_from_datetime(self.data_from)
        candles = self.candles[in_range].reset_index(drop=True)
        return SpecEntrySignals(
            candles=candles,
            raw_entry_signals=pd.Series(
                self.signals[in_range] & data_ready[in_range], index=candles.index, dtype=bool
            ),
            data_ready=pd.Series(data_ready[in_range], index=candles.index, dtype=bool),
        )


def rising_btc_candles(symbol: str, timeframe: str, end: datetime) -> pd.DataFrame:
    """Every bar after the 1200-bar SMA warm-up is above_sma."""
    close = 1000.0 + np.arange(planted_bar_count(), dtype=np.float64)
    return candles_from_closes(milliseconds_from_datetime(PLANTED_DATA_START), close)


def validate(
    loader: PlantedMarketLoader,
    spec: StrategySpec = SPEC,
    thresholds: ValidationThresholds = SUITE_THRESHOLDS,
    random_seed: int = 7,
) -> ValidationReport:
    return validate_spec(
        spec,
        loader,
        MARKET_CONFIG,
        random_seed=random_seed,
        candles_loader=rising_btc_candles,
        thresholds=thresholds,
    )


def check_named(report: ValidationReport, name: str) -> CheckResult:
    return next(check for check in report.checks if check.name == name)


def test_validation_period_runs_and_is_logged_only_when_every_train_side_check_passes() -> None:
    loader = PlantedMarketLoader()

    with capture_logs() as logs:
        report = validate(loader)

    assert [check.name for check in report.checks if not check.passed] == []
    assert report.passed
    assert ("fake", "ETHUSDT", TRAIN_END, FINAL_TEST_CUTOFF) in loader.calls
    assert report.random_seed == 7
    assert any(entry["event"] == "validation_period_touched" for entry in logs)
    assert check_named(report, "walk_forward").metrics["evaluable_window_count"] == 7


def test_validation_period_is_never_touched_after_an_earlier_failure() -> None:
    loader = PlantedMarketLoader()
    unreachable_trade_count = replace(SUITE_THRESHOLDS, train_minimum_trade_count=10_000)

    with capture_logs() as logs:
        report = validate(loader, thresholds=unreachable_trade_count)

    names = [check.name for check in report.checks]
    assert names == [
        "train_backtest",
        "null_baseline",
        "profit_concentration",
        "walk_forward",
        "parameter_neighborhood",
        "cross_asset",
        "regime_split",
        "validation_period",
    ]
    assert not report.checks[0].passed
    # The other train-side checks still ran and passed on their own evidence.
    assert all(check.passed for check in report.checks[1:7])
    assert not report.checks[-1].ran
    assert not report.passed
    assert all(end <= TRAIN_END for _, _, _, end in loader.calls)
    assert not any(entry["event"] == "validation_period_touched" for entry in logs)


def test_missing_data_fails_the_check_instead_of_crashing_the_suite() -> None:
    report = validate(PlantedMarketLoader(missing_symbols=frozenset({"SOLUSDT"})))

    cross_asset = check_named(report, "cross_asset")
    assert "no SOLUSDT candles" in cross_asset.detail
    assert cross_asset.metrics["missing_symbols"] == "SOLUSDT"
    # Three symbols left with data: too few to judge breadth.
    assert cross_asset.metrics["symbol_count"] == 3
    assert not cross_asset.passed


FUNDING_SPEC = SPEC.model_copy(
    update={
        "entry": SPEC.entry.model_validate(
            {
                "all": [
                    {
                        "block": "funding_rate_level",
                        "operator": ">=",
                        "threshold_fraction": 0.0001,
                    }
                ]
            }
        )
    }
)


def test_walk_forward_excludes_a_window_before_the_entry_data_exists_on_any_symbol() -> None:
    report = validate(PlantedMarketLoader(data_from=datetime(2022, 1, 1, tzinfo=UTC)), FUNDING_SPEC)

    walk_forward = check_named(report, "walk_forward")
    assert walk_forward.passed
    assert walk_forward.metrics["window_count"] == 7
    assert walk_forward.metrics["excluded_window_count"] == 1
    assert walk_forward.metrics["evaluable_window_count"] == 6
    assert walk_forward.metrics["excluded_window_reasons"] == (
        "2021-01-01 .. 2022-01-01: no spec symbol has funding data"
    )


def test_null_baseline_is_reproducible_under_the_recorded_seed() -> None:
    first = check_named(validate(PlantedMarketLoader(), random_seed=7), "null_baseline")
    again = check_named(validate(PlantedMarketLoader(), random_seed=7), "null_baseline")
    other_seed = check_named(validate(PlantedMarketLoader(), random_seed=8), "null_baseline")

    assert first.metrics["simulation_count"] == 2
    assert first.metrics == again.metrics
    assert first.metrics["null_p95_pf"] != other_seed.metrics["null_p95_pf"]


def test_cross_asset_runs_every_symbol_alone_on_the_full_account() -> None:
    # One signal on bar 0: the entry fills at bar 1's open (100 plus slippage), the time
    # exit at bar 3's open (110 minus slippage), fees on both sides.
    candles = candles_from_closes(
        milliseconds_from_datetime(datetime(2024, 1, 1, tzinfo=UTC)),
        np.array([100.0, 100.0, 110.0, 110.0, 110.0]),
    )
    signals = np.array([True, False, False, False, False])
    half_account_spec = SPEC.model_copy(update={"equity_fraction": 0.5, "max_hold_candles": 2})
    full_account_return = (110 * 0.9995 * 0.999) / (100 * 1.0005 * 1.001) - 1

    report = validate(PlantedMarketLoader(candles, signals), half_account_spec)

    cross_asset = check_named(report, "cross_asset")
    for symbol in MARKET_CONFIG.symbols:
        assert f"- {symbol}: 1 trades, profit factor inf, max drawdown" in cross_asset.detail
    assert cross_asset.detail.count(f"return {full_account_return:.1%}") == 4
    train = check_named(report, "train_backtest")
    assert train.metrics["total_return_fraction"] == pytest.approx(full_account_return / 2)


def test_invalid_spec_file_exits_with_code_one(tmp_path: Path) -> None:
    spec_file = tmp_path / "bad.json"
    spec_file.write_text(SPEC.model_copy(update={"stop_loss_fraction": 0.9}).model_dump_json())

    with pytest.raises(SystemExit) as exit_info:
        main(["research-validate", "--spec-file", str(spec_file)])

    assert exit_info.value.code == 1


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
LEARNING_SPEC_FILE = Path(__file__).resolve().parent / "fixtures" / "learning-mean-reversion.json"


@pytest.mark.skipif(
    not (REPOSITORY_ROOT / "data" / "candles" / "BTCUSDT" / "4h").is_dir(),
    reason="research candles are not downloaded on this machine",
)
def test_learning_strategy_fails_train_and_never_touches_validation_data() -> None:
    # The full train range is used on purpose: the gate is defined against the
    # real train boundary, and a shortened range would test a different suite.
    spec = StrategySpec.model_validate_json(LEARNING_SPEC_FILE.read_text())
    market_config = MarketConfig.load(REPOSITORY_ROOT / "apps/engine/config/market.toml")
    data_dir = REPOSITORY_ROOT / "data"

    report = validate_spec(
        spec, production_signals_loader(data_dir), market_config, data_dir, random_seed=0
    )

    assert report.train_end == datetime(2024, 11, 1, tzinfo=UTC)
    assert not report.checks[0].passed
    assert report.checks[-1].name == "validation_period"
    assert not report.checks[-1].ran
    assert not report.passed


def null_outcome(profit_factor: float | None, trade_count: int = 100) -> BacktestResult:
    return backtest_result(profit_factor, trade_count)


# 200 simulations with profit factors 0.01 .. 2.00: the 95% order statistic is the 190th.
NULL_PROFIT_FACTORS: list[float | None] = [step / 100 for step in range(1, 201)]


def test_null_baseline_passes_from_the_ninety_fifth_percentile_of_random_timing() -> None:
    at_bar = check_null_baseline(null_outcome(1.90), NULL_PROFIT_FACTORS, THRESHOLDS)
    below_bar = check_null_baseline(null_outcome(1.899), NULL_PROFIT_FACTORS, THRESHOLDS)

    assert at_bar.passed
    assert at_bar.metrics["null_p95_pf"] == 1.90
    assert at_bar.metrics["null_median_pf"] == 1.00
    assert at_bar.metrics["percentile_rank"] == pytest.approx(189 / 200)
    assert at_bar.metrics["simulation_count"] == 200
    assert not below_bar.passed


def test_null_baseline_leaves_out_simulations_without_trades_and_fails_without_any() -> None:
    with_undefined = check_null_baseline(
        null_outcome(1.5), [*NULL_PROFIT_FACTORS[:100], *[None] * 100], THRESHOLDS
    )
    all_undefined = check_null_baseline(null_outcome(1.5), [None] * 200, THRESHOLDS)
    no_strategy_profit_factor = check_null_baseline(
        null_outcome(None, 0), NULL_PROFIT_FACTORS, THRESHOLDS
    )

    assert with_undefined.passed
    assert with_undefined.metrics["undefined_simulation_count"] == 100
    assert not all_undefined.passed
    assert not no_strategy_profit_factor.passed


def concentration_outcome(pnl: list[float], entry_years: list[int] | None = None) -> BacktestResult:
    years = entry_years or [2021] * len(pnl)
    trades = pd.DataFrame(
        {
            "entry_time": pd.to_datetime([f"{year}-06-01" for year in years], utc=True),
            "pnl": pnl,
            "status": ["Closed"] * len(pnl),
        }
    )
    return backtest_result(None, len(pnl), trades=trades)


def test_concentration_needs_twenty_five_trades() -> None:
    result = check_profit_concentration(concentration_outcome([1.0] * 24), THRESHOLDS)

    assert not result.passed
    assert "too few trades to assess concentration" in result.detail


def test_concentration_caps_the_top_five_share_of_gross_profit_at_sixty_percent() -> None:
    # Top five carry 5 * 6 = 30 of 50 gross profit (60%); the rest 20 against 10 of losses.
    at_cap = [6.0] * 5 + [1.0] * 20 + [-1.0] * 10
    # Top five carry 31 of 51 (60.8%).
    above_cap = [6.2] * 5 + [1.0] * 20 + [-1.0] * 10

    result = check_profit_concentration(concentration_outcome(at_cap), THRESHOLDS)
    assert result.passed
    assert result.metrics["top_trades_share_of_gross_profit"] == pytest.approx(0.6)
    assert result.metrics["profit_factor_without_top_trades"] == pytest.approx(2.0)
    assert not check_profit_concentration(concentration_outcome(above_cap), THRESHOLDS).passed


def test_concentration_fails_when_the_ledger_loses_without_its_top_five() -> None:
    # Top five carry 10 of 29 gross profit (34%), but the rest makes 19 against 20 of losses.
    pnl = [2.0] * 5 + [1.0] * 19 + [-2.0] * 10
    years = [2021] * 5 + [2022] * 19 + [2023] * 10

    result = check_profit_concentration(concentration_outcome(pnl, years), THRESHOLDS)

    assert not result.passed
    assert result.metrics["profit_factor_without_top_trades"] == pytest.approx(0.95)
    assert result.metrics["year_2021_trade_count"] == 5
    assert result.metrics["year_2021_pf"] == float("inf")
    assert result.metrics["year_2023_pf"] == 0.0


def test_train_check_reports_a_reproducible_bootstrap_interval_around_the_profit_factor() -> None:
    pnl = [3.0, -1.0, 2.0, -2.0, 1.5, -0.5, 4.0, -1.5] * 10
    outcome = concentration_outcome(pnl)
    point = sum(value for value in pnl if value > 0) / -sum(value for value in pnl if value < 0)

    first = check_train_backtest(outcome, THRESHOLDS, np.random.default_rng(11))
    second = check_train_backtest(outcome, THRESHOLDS, np.random.default_rng(11))

    low, high = first.metrics["pf_ci_low"], first.metrics["pf_ci_high"]
    assert isinstance(low, float) and isinstance(high, float)
    assert low < point < high
    assert (second.metrics["pf_ci_low"], second.metrics["pf_ci_high"]) == (low, high)
    assert isinstance(first.metrics["trade_t_stat"], float) and first.metrics["trade_t_stat"] > 0
