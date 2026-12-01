"""Pre-registered thresholds and the pass/fail logic of each validation check.

Checks are pure functions over backtest outcomes; running the backtests is the
suite's job. A check that has nothing to judge fails with the reason: absence
of evidence never counts as a pass.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, Protocol

import numpy as np
import pandas as pd

from engine.research.backtest import PerformanceMetrics
from engine.research.validation.perturbation import ParameterVariant
from engine.research.validation.regime import (
    JUDGED_REGIMES,
    closed_trades_by_regime,
    profit_factor_from_pnl,
)
from engine.research.validation.shared_account import SharedAccountRun, SymbolTradeSummary
from engine.research.validation.statistics import (
    bootstrap_profit_factor_interval,
    mean_trade_t_statistic,
    order_statistic,
)
from engine.research.validation.windows import DateRange

TRAIN_BACKTEST: Final = "train_backtest"
NULL_BASELINE: Final = "null_baseline"
PROFIT_CONCENTRATION: Final = "profit_concentration"
WALK_FORWARD: Final = "walk_forward"
PARAMETER_NEIGHBORHOOD: Final = "parameter_neighborhood"
CROSS_ASSET: Final = "cross_asset"
REGIME_SPLIT: Final = "regime_split"
VALIDATION_PERIOD: Final = "validation_period"

MetricValue = int | float | str | Mapping[str, int] | None

# Below this many universe symbols with research data, cross_asset has too little evidence
# to judge breadth and fails outright.
CROSS_ASSET_MINIMUM_SYMBOLS_WITH_DATA: Final = 4

# 200 simulations (v2-audit) left the 95% quantile moving by about ±0.01 against 3,000:
# enough to flip a borderline verdict (second independent review, 2026-11-08).
NULL_BASELINE_SIMULATION_COUNT: Final = 1000


@dataclass(frozen=True)
class ValidationThresholds:
    """Pre-registered thresholds v4: the v3-exec machinery (one shared account per
    docs/execution-contract.md, 1000 null simulations, coverage-aware walk-forward) with
    the gate values CALIBRATED on 2026-11-08 against known-null and planted-edge
    strategies (engine research calibrate; decisions journal of that date). Measured
    operating point: false positives 0/200 (95% CI 0..1.83%), power 26% on realized
    0.35-0.60% per-trade edges and 42% on 0.60%+, which v3-exec caught at 0% and 19%.
    The absolute-noise protection is the null-baseline gate, which scales with sample
    size; the fixed train bars only cut degenerate books.

    All metrics are after costs. Changing any default is a change to the
    pre-registration and requires a decisions-journal entry first; otherwise
    results validated under different thresholds become incomparable.
    """

    version: str = "v4"
    train_minimum_profit_factor: float = 1.05
    train_minimum_trade_count: int = 40
    train_maximum_drawdown_fraction: float = 0.50
    walk_forward_minimum_profitable_window_fraction: float = 0.6
    walk_forward_window_minimum_trade_count: int = 5
    walk_forward_minimum_evaluable_window_count: int = 6
    neighborhood_minimum_profit_factor: float = 1.0
    cross_asset_minimum_profit_factor: float = 1.0
    cross_asset_minimum_profitable_symbol_fraction: float = 0.4
    cross_asset_maximum_drawdown_fraction: float = 0.60
    regime_minimum_trade_count: int = 10
    regime_minimum_profit_factor: float = 0.8
    validation_minimum_profit_factor: float = 1.05
    validation_minimum_trade_count: int = 10
    validation_maximum_drawdown_fraction: float = 0.35
    # The strategy's shared-account train profit factor must reach this quantile of the
    # random-entry simulations' profit factors.
    null_baseline_minimum_quantile: float = 0.95
    null_baseline_simulation_count: int = NULL_BASELINE_SIMULATION_COUNT
    concentration_top_trade_count: int = 5
    concentration_minimum_profit_factor_without_top_trades: float = 1.0
    concentration_maximum_top_trades_share_of_gross_profit: float = 0.6
    # Below this many closed train trades concentration cannot be assessed and the check
    # fails: with very few trades "the top five" is most of the ledger.
    concentration_minimum_trade_count: int = 25


HYPOTHESIS_THRESHOLDS_SUFFIX: Final = "+hypothesis"

# Stored criteria use the threshold field names (engine.db.research.default_success_criteria);
# the short names are the generator's success_criteria vocabulary.
CRITERIA_KEYS: Final = {
    "train_minimum_trade_count": ("train_minimum_trade_count", "min_trades"),
    "train_minimum_profit_factor": ("train_minimum_profit_factor", "min_profit_factor"),
    "train_maximum_drawdown_fraction": ("train_maximum_drawdown_fraction", "max_drawdown"),
}


def thresholds_from_success_criteria(criteria: Mapping[str, object]) -> ValidationThresholds:
    """The current default thresholds, tightened by a hypothesis's pre-registered train criteria.

    Pre-registration may only tighten: a looser value is clamped to the default, a
    missing one falls back to it, and every other threshold stays the default (stored
    criteria of older hypotheses carry v1 fields only; the newer gates take their
    defaults). The version gets a suffix when anything differs, so runs judged more
    strictly are distinguishable from plain default runs.
    """
    defaults = ValidationThresholds()
    trade_counts = _criteria_numbers(criteria, "train_minimum_trade_count")
    profit_factors = _criteria_numbers(criteria, "train_minimum_profit_factor")
    drawdowns = _criteria_numbers(criteria, "train_maximum_drawdown_fraction")
    if any(drawdown <= 0 for drawdown in drawdowns):
        raise ValueError(f"a maximum drawdown criterion must be positive, got {drawdowns}")
    trade_count = max([defaults.train_minimum_trade_count, *map(math.ceil, trade_counts)])
    profit_factor = max([defaults.train_minimum_profit_factor, *profit_factors])
    drawdown = min([defaults.train_maximum_drawdown_fraction, *drawdowns])
    tightened = (
        trade_count != defaults.train_minimum_trade_count
        or profit_factor != defaults.train_minimum_profit_factor
        or drawdown != defaults.train_maximum_drawdown_fraction
    )
    return replace(
        defaults,
        version=defaults.version + HYPOTHESIS_THRESHOLDS_SUFFIX if tightened else defaults.version,
        train_minimum_trade_count=trade_count,
        train_minimum_profit_factor=profit_factor,
        train_maximum_drawdown_fraction=drawdown,
    )


def _criteria_numbers(criteria: Mapping[str, object], threshold_name: str) -> list[float]:
    numbers = []
    for key in CRITERIA_KEYS[threshold_name]:
        if key not in criteria:
            continue
        value = criteria[key]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"success criterion {key!r} must be a number, got {value!r}")
        numbers.append(float(value))
    return numbers


@dataclass(frozen=True)
class RunFailure:
    """A backtest that could not run because research data is missing for the symbol or range."""

    reason: str


@dataclass(frozen=True)
class WindowNotEvaluable:
    """A walk-forward window in which no spec symbol has the data its entry needs."""

    reason: str


class JudgedBacktest(Protocol):
    """What the checks read: a shared-account run (SharedAccountRun) or one account's ledger."""

    @property
    def after_costs(self) -> PerformanceMetrics: ...

    @property
    def equity_curve(self) -> "pd.Series[float]": ...

    @property
    def trades(self) -> pd.DataFrame: ...


JudgedOutcome = JudgedBacktest | RunFailure


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str
    metrics: Mapping[str, MetricValue] = field(default_factory=dict)
    ran: bool = True


def check_train_backtest(
    outcome: JudgedOutcome,
    thresholds: ValidationThresholds,
    bootstrap_generator: np.random.Generator | None = None,
) -> CheckResult:
    """With a generator, also reports (never gates on) a bootstrap 95% interval of the
    profit factor and the mean-trade t-statistic: how much of the profit factor sampling
    noise alone could produce."""
    result = _check_period_metrics(
        TRAIN_BACKTEST,
        outcome,
        thresholds.train_minimum_profit_factor,
        thresholds.train_minimum_trade_count,
        thresholds.train_maximum_drawdown_fraction,
    )
    if bootstrap_generator is None:
        return result
    return with_sampling_evidence(result, outcome, bootstrap_generator)


def with_sampling_evidence(
    result: CheckResult, outcome: JudgedOutcome, bootstrap_generator: np.random.Generator
) -> CheckResult:
    """The result with the bootstrap profit factor interval and the mean-trade t-statistic of
    the outcome's closed trades added to its detail and metrics: reported, never gated on."""
    if isinstance(outcome, RunFailure):
        return result
    pnl = closed_trade_pnl(outcome.trades)
    interval = bootstrap_profit_factor_interval(pnl, bootstrap_generator)
    t_statistic = mean_trade_t_statistic(pnl)
    sampling_line = (
        "- reported, not gated: bootstrap 95% profit factor interval "
        + (
            "n/a"
            if interval is None
            else f"{format_ratio(interval[0])} .. {format_ratio(interval[1])}"
        )
        + f", mean-trade t-statistic {format_ratio(t_statistic)}"
    )
    return replace(
        result,
        detail=result.detail + "\n" + sampling_line,
        metrics={
            **result.metrics,
            "pf_ci_low": None if interval is None else interval[0],
            "pf_ci_high": None if interval is None else interval[1],
            "trade_t_stat": t_statistic,
        },
    )


def check_null_baseline(
    train_outcome: JudgedOutcome,
    null_profit_factors: "Sequence[float | None] | RunFailure",
    thresholds: ValidationThresholds,
) -> CheckResult:
    """The strategy's train profit factor must reach the configured quantile of random timing.

    Simulations without a closed trade have no profit factor and are left out of the
    distribution (reported as undefined); with none left the check fails.
    """
    if isinstance(train_outcome, RunFailure):
        return CheckResult(NULL_BASELINE, False, f"Train backtest failed: {train_outcome.reason}")
    if isinstance(null_profit_factors, RunFailure):
        return CheckResult(
            NULL_BASELINE,
            False,
            f"Random-entry simulations could not run: {null_profit_factors.reason}",
        )
    quantile = thresholds.null_baseline_minimum_quantile
    strategy_profit_factor = train_outcome.after_costs.profit_factor
    defined = np.array([value for value in null_profit_factors if value is not None], dtype=float)
    undefined_count = len(null_profit_factors) - len(defined)
    metrics: dict[str, MetricValue] = {
        "strategy_pf": strategy_profit_factor,
        "simulation_count": len(null_profit_factors),
        "undefined_simulation_count": undefined_count,
        "null_median_pf": None,
        "null_p95_pf": None,
        "percentile_rank": None,
    }
    if not len(defined):
        return CheckResult(
            NULL_BASELINE,
            False,
            f"None of the {len(null_profit_factors)} random-entry simulations closed a trade:"
            " no distribution to compare against.",
            metrics,
        )
    null_median = order_statistic(defined, 0.5)
    null_bar = order_statistic(defined, quantile)
    metrics["null_median_pf"] = null_median
    metrics["null_p95_pf"] = null_bar
    if strategy_profit_factor is None:
        return CheckResult(
            NULL_BASELINE, False, "The strategy has no train profit factor to compare.", metrics
        )
    percentile_rank = float(np.mean(defined < strategy_profit_factor))
    metrics["percentile_rank"] = percentile_rank
    passed = strategy_profit_factor >= null_bar
    lines = [
        f"Strategy profit factor {format_ratio(strategy_profit_factor)}"
        f" {'≥' if passed else '<'} the {quantile:.0%} quantile of random-entry timing"
        f" ({format_ratio(null_bar)}); it beats {format_percent(percentile_rank)} of the"
        " simulations.",
        "",
        f"- {len(null_profit_factors)} simulations on the same shared account: same symbols,"
        " entry counts per symbol, costs, stop, take profit, holding time and sizing; entry"
        " bars drawn at random",
        f"- null median profit factor {format_ratio(null_median)}",
    ]
    if undefined_count:
        lines.append(f"- {undefined_count} simulations without a closed trade left out")
    return CheckResult(NULL_BASELINE, passed, "\n".join(lines), metrics)


def check_profit_concentration(
    train_outcome: JudgedOutcome, thresholds: ValidationThresholds
) -> CheckResult:
    """Without its top trades the strategy must still not lose, and they must not carry
    most of the gross profit; per-year numbers show whether one stretch carries it."""
    if isinstance(train_outcome, RunFailure):
        return CheckResult(
            PROFIT_CONCENTRATION, False, f"Train backtest failed: {train_outcome.reason}"
        )
    closed = train_outcome.trades[train_outcome.trades["status"] == "Closed"]
    pnl = closed["pnl"].to_numpy(dtype=float)
    yearly = _per_year_metrics(closed)
    minimum_trades = thresholds.concentration_minimum_trade_count
    if len(pnl) < minimum_trades:
        return CheckResult(
            PROFIT_CONCENTRATION,
            False,
            f"{len(pnl)} closed trades (required ≥ {minimum_trades}): too few trades to assess"
            " concentration.",
            {"trade_count": len(pnl), **yearly},
        )
    top_count = thresholds.concentration_top_trade_count
    ranked = np.sort(pnl)[::-1]
    top, rest = ranked[:top_count], ranked[top_count:]
    gross_profit = float(pnl[pnl > 0].sum())
    top_share = float(top[top > 0].sum()) / gross_profit if gross_profit > 0 else None
    profit_factor_without_top = profit_factor_from_pnl(rest.tolist())
    minimum_profit_factor = thresholds.concentration_minimum_profit_factor_without_top_trades
    maximum_share = thresholds.concentration_maximum_top_trades_share_of_gross_profit
    criteria = [
        (
            _profit_factor_at_least(profit_factor_without_top, minimum_profit_factor),
            f"profit factor without the top {top_count} trades"
            f" {format_ratio(profit_factor_without_top)} (required ≥ {minimum_profit_factor:.2f})",
        ),
        (
            top_share is not None and top_share <= maximum_share,
            f"top {top_count} trades carry {format_percent(top_share)} of gross profit"
            f" (required ≤ {format_percent(maximum_share)})",
        ),
    ]
    year_lines = [
        f"- {year}: {yearly[f'year_{year}_trade_count']} trades,"
        f" profit factor {format_ratio(_float_or_none(yearly[f'year_{year}_pf']))}"
        for year in sorted({key.split("_")[1] for key in yearly})
    ]
    return CheckResult(
        PROFIT_CONCENTRATION,
        all(met for met, _ in criteria),
        "\n".join(
            [
                *[f"- {'ok' if met else 'FAIL'}: {text}" for met, text in criteria],
                "",
                "Per year of entry:",
                *year_lines,
            ]
        ),
        {
            "trade_count": len(pnl),
            "profit_factor_without_top_trades": profit_factor_without_top,
            "top_trades_share_of_gross_profit": top_share,
            **yearly,
        },
    )


def check_validation_period(
    outcome: JudgedOutcome, thresholds: ValidationThresholds
) -> CheckResult:
    return _check_period_metrics(
        VALIDATION_PERIOD,
        outcome,
        thresholds.validation_minimum_profit_factor,
        thresholds.validation_minimum_trade_count,
        thresholds.validation_maximum_drawdown_fraction,
    )


def validation_period_not_run(failed_check_names: Sequence[str]) -> CheckResult:
    return CheckResult(
        name=VALIDATION_PERIOD,
        passed=False,
        ran=False,
        detail=(
            "Not run: earlier checks failed (" + ", ".join(failed_check_names) + "). The"
            " validation period is only touched by strategies that pass everything on"
            " train, because every look at it spends some of its independence."
        ),
    )


def check_walk_forward(
    window_outcomes: Sequence[tuple[DateRange, JudgedOutcome | WindowNotEvaluable]],
    thresholds: ValidationThresholds,
) -> CheckResult:
    """A window is profitable when its profit factor is above 1.0 on enough trades.

    Windows with fewer than walk_forward_window_minimum_trade_count closed trades
    count as not profitable: a window where the strategy barely traded carries
    no evidence that it works there, and no evidence is not evidence.

    Since v3-exec a window in which the strategy cannot signal at all, because a data
    source its entry needs does not exist yet on any spec symbol (funding history starts
    years after the candles), is excluded from the denominator instead of counting as not
    profitable: v2-audit failed funding strategies for windows they could never trade.
    Exclusion needs the data to be absent, not the setup: a window with data and no
    signal still counts. With fewer than walk_forward_minimum_evaluable_window_count
    windows left the check fails.
    """
    if not window_outcomes:
        return CheckResult(WALK_FORWARD, False, "No walk-forward windows fit in the train range.")
    lines = []
    evaluable_count = 0
    profitable_count = 0
    excluded_reasons: list[str] = []
    symbol_profitable_counts: dict[str, int] = {}
    for window, outcome in window_outcomes:
        label = f"{window.start.date().isoformat()} .. {window.end.date().isoformat()}"
        if isinstance(outcome, WindowNotEvaluable):
            excluded_reasons.append(f"{label}: {outcome.reason}")
            lines.append(f"- {label}: excluded ({outcome.reason})")
            continue
        evaluable_count += 1
        if isinstance(outcome, RunFailure):
            lines.append(f"- {label}: not profitable (could not run: {outcome.reason})")
            continue
        metrics = outcome.after_costs
        profitable = _profitable_window(metrics.trade_count, metrics.profit_factor, thresholds)
        profitable_count += profitable
        for symbol, symbol_summary in _symbol_summaries(outcome).items():
            symbol_profitable_counts[symbol] = symbol_profitable_counts.get(symbol, 0) + (
                _profitable_window(
                    symbol_summary.trade_count, symbol_summary.profit_factor, thresholds
                )
            )
        enough_trades = metrics.trade_count >= thresholds.walk_forward_window_minimum_trade_count
        verdict = "profitable" if profitable else "not profitable"
        if not enough_trades:
            verdict += f" (fewer than {thresholds.walk_forward_window_minimum_trade_count} trades)"
        lines.append(
            f"- {label}: {verdict}; {metrics.trade_count} trades,"
            f" profit factor {format_ratio(metrics.profit_factor)},"
            f" return {format_percent(metrics.total_return_fraction)}"
        )
    minimum_evaluable = thresholds.walk_forward_minimum_evaluable_window_count
    profitable_fraction = profitable_count / evaluable_count if evaluable_count else None
    excluded_line = (
        f"{len(excluded_reasons)} of {len(window_outcomes)} windows excluded: no spec symbol"
        " has the data the entry needs there."
        if excluded_reasons
        else "No window excluded."
    )
    if profitable_fraction is None or evaluable_count < minimum_evaluable:
        passed = False
        summary = (
            f"Only {evaluable_count} evaluable windows (required ≥ {minimum_evaluable}):"
            " insufficient evaluable windows."
        )
    else:
        required_fraction = thresholds.walk_forward_minimum_profitable_window_fraction
        passed = profitable_fraction >= required_fraction
        summary = (
            f"{profitable_count} of {evaluable_count} evaluable windows profitable"
            f" ({format_percent(profitable_fraction)}; required"
            f" ≥ {format_percent(required_fraction)})."
        )
    return CheckResult(
        WALK_FORWARD,
        passed,
        "\n".join([summary, excluded_line, "", *lines]),
        {
            "window_count": len(window_outcomes),
            "evaluable_window_count": evaluable_count,
            "excluded_window_count": len(excluded_reasons),
            "excluded_window_reasons": "; ".join(excluded_reasons),
            "profitable_window_count": profitable_count,
            "profitable_window_fraction": profitable_fraction,
            **{
                f"per_symbol_profitable_window_count_{symbol}": count
                for symbol, count in symbol_profitable_counts.items()
            },
        },
    )


def check_parameter_neighborhood(
    variant_outcomes: Sequence[tuple[ParameterVariant, JudgedOutcome]],
    thresholds: ValidationThresholds,
) -> CheckResult:
    """Fails when any variant's profit factor is below the floor or undefined.

    A variant with no trades (undefined profit factor) also fails: the strategy
    stopped working there rather than survived.
    """
    if not variant_outcomes:
        return CheckResult(PARAMETER_NEIGHBORHOOD, False, "No parameter could be perturbed.")
    minimum = thresholds.neighborhood_minimum_profit_factor
    lines = []
    collapsed: list[str] = []
    profit_factors: list[float] = []
    symbol_worst_profit_factors: dict[str, float | None] = {}
    for variant, outcome in variant_outcomes:
        values = f"{variant.original_value} → {variant.perturbed_value}"
        if isinstance(outcome, RunFailure):
            collapsed.append(variant.name)
            lines.append(
                f"- {variant.name} ({values}): collapsed (could not run: {outcome.reason})"
            )
            continue
        metrics = outcome.after_costs
        holds = _profit_factor_at_least(metrics.profit_factor, minimum)
        if metrics.profit_factor is not None:
            profit_factors.append(metrics.profit_factor)
        for symbol, symbol_summary in _symbol_summaries(outcome).items():
            symbol_worst_profit_factors[symbol] = _lower_profit_factor(
                symbol_worst_profit_factors.get(symbol), symbol_summary.profit_factor
            )
        if not holds:
            collapsed.append(variant.name)
        lines.append(
            f"- {variant.name} ({values}): {'holds' if holds else 'collapsed'};"
            f" {metrics.trade_count} trades, profit factor {format_ratio(metrics.profit_factor)}"
        )
    passed = not collapsed
    summary = (
        f"All {len(variant_outcomes)} variants keep profit factor ≥ {minimum:.2f}."
        if passed
        else f"{len(collapsed)} of {len(variant_outcomes)} variants fall below profit factor"
        f" {minimum:.2f} (or have none): {', '.join(collapsed)}."
    )
    return CheckResult(
        PARAMETER_NEIGHBORHOOD,
        passed,
        "\n".join([summary, "", *lines]),
        {
            "variant_count": len(variant_outcomes),
            "collapsed_variant_count": len(collapsed),
            "worst_profit_factor": min(profit_factors) if profit_factors else None,
            **{
                f"per_symbol_worst_profit_factor_{symbol}": worst
                for symbol, worst in symbol_worst_profit_factors.items()
            },
        },
    )


def check_cross_asset(
    symbol_outcomes: Sequence[tuple[str, JudgedOutcome]], thresholds: ValidationThresholds
) -> CheckResult:
    """Breadth over the universe symbols that have research data, each judged on its own run.

    A symbol without research data (a RunFailure) is skipped, neither profitable nor
    unprofitable: a download still in progress must not harden the gate. With fewer than
    CROSS_ASSET_MINIMUM_SYMBOLS_WITH_DATA symbols left there is too little evidence to judge.
    """
    if not symbol_outcomes:
        return CheckResult(CROSS_ASSET, False, "The universe has no symbols.")
    minimum_profit_factor = thresholds.cross_asset_minimum_profit_factor
    maximum_drawdown = thresholds.cross_asset_maximum_drawdown_fraction
    lines = []
    judged_symbols: list[str] = []
    missing_symbols: list[str] = []
    profitable_symbols: list[str] = []
    catastrophic_symbols: list[str] = []
    for symbol, outcome in symbol_outcomes:
        if isinstance(outcome, RunFailure):
            missing_symbols.append(symbol)
            lines.append(f"- {symbol}: skipped (no research data: {outcome.reason})")
            continue
        judged_symbols.append(symbol)
        metrics = outcome.after_costs
        if _profit_factor_at_least(metrics.profit_factor, minimum_profit_factor):
            profitable_symbols.append(symbol)
        if metrics.max_drawdown_fraction > maximum_drawdown:
            catastrophic_symbols.append(symbol)
        lines.append(
            f"- {symbol}: {metrics.trade_count} trades,"
            f" profit factor {format_ratio(metrics.profit_factor)},"
            f" max drawdown {format_percent(metrics.max_drawdown_fraction)},"
            f" return {format_percent(metrics.total_return_fraction)}"
        )
    skipped_line = (
        f"Skipped {len(missing_symbols)} of {len(symbol_outcomes)} universe symbols without"
        f" research data: {', '.join(missing_symbols)}."
        if missing_symbols
        else "Every universe symbol has research data."
    )
    check_metrics: dict[str, MetricValue] = {
        "symbol_count": len(judged_symbols),
        "missing_symbols": ", ".join(missing_symbols),
        "profitable_symbol_count": len(profitable_symbols),
        "catastrophic_symbol_count": len(catastrophic_symbols),
    }
    if len(judged_symbols) < CROSS_ASSET_MINIMUM_SYMBOLS_WITH_DATA:
        summary = (
            f"Only {len(judged_symbols)} universe symbols have research data (required"
            f" ≥ {CROSS_ASSET_MINIMUM_SYMBOLS_WITH_DATA}): too little evidence to judge breadth."
        )
        return CheckResult(
            CROSS_ASSET,
            False,
            "\n".join([summary, skipped_line, "", *lines]),
            {**check_metrics, "profitable_symbol_fraction": None},
        )
    profitable_fraction = len(profitable_symbols) / len(judged_symbols)
    enough_profitable = (
        profitable_fraction >= thresholds.cross_asset_minimum_profitable_symbol_fraction
    )
    passed = enough_profitable and not catastrophic_symbols
    summary_lines = [
        f"{len(profitable_symbols)} of {len(judged_symbols)} symbols with profit factor"
        f" ≥ {minimum_profit_factor:.2f} ({format_percent(profitable_fraction)}; required"
        f" ≥ {format_percent(thresholds.cross_asset_minimum_profitable_symbol_fraction)}).",
        (
            f"Max drawdown above {format_percent(maximum_drawdown)} on: "
            + ", ".join(catastrophic_symbols)
            + "."
            if catastrophic_symbols
            else f"No symbol exceeds {format_percent(maximum_drawdown)} max drawdown."
        ),
        skipped_line,
    ]
    return CheckResult(
        CROSS_ASSET,
        passed,
        "\n".join([*summary_lines, "", *lines]),
        {**check_metrics, "profitable_symbol_fraction": profitable_fraction},
    )


def check_regime_split(
    train_outcome: JudgedOutcome,
    regime_by_open_time: "pd.Series[str] | RunFailure",
    timeframe: str,
    thresholds: ValidationThresholds,
) -> CheckResult:
    """Each regime with enough closed train trades must keep its profit factor up.

    Regimes with fewer than regime_minimum_trade_count trades are reported but
    not judged; when no regime has enough trades the check fails, since there
    is nothing to show the strategy survives a regime change.
    """
    if isinstance(train_outcome, RunFailure):
        return CheckResult(REGIME_SPLIT, False, f"Train backtest failed: {train_outcome.reason}")
    if isinstance(regime_by_open_time, RunFailure):
        return CheckResult(
            REGIME_SPLIT, False, f"BTC regime unavailable: {regime_by_open_time.reason}"
        )
    groups = closed_trades_by_regime(train_outcome.trades, regime_by_open_time, timeframe)
    minimum_trades = thresholds.regime_minimum_trade_count
    minimum_profit_factor = thresholds.regime_minimum_profit_factor
    lines = []
    judged_count = 0
    failing: list[str] = []
    metrics: dict[str, MetricValue] = {}
    for group in groups:
        metrics[f"{group.regime}_trade_count"] = group.trade_count
        metrics[f"{group.regime}_profit_factor"] = group.profit_factor
        description = (
            f"{group.trade_count} trades, profit factor {format_ratio(group.profit_factor)}"
        )
        if group.regime not in JUDGED_REGIMES:
            lines.append(f"- {group.regime} (SMA warm-up or no BTC bar): {description}; not judged")
        elif group.trade_count < minimum_trades:
            lines.append(
                f"- {group.regime}: {description}; fewer than {minimum_trades}, not judged"
            )
        else:
            judged_count += 1
            holds = _profit_factor_at_least(group.profit_factor, minimum_profit_factor)
            if not holds:
                failing.append(group.regime)
            lines.append(f"- {group.regime}: {description}; {'holds' if holds else 'fails'}")
    if isinstance(train_outcome, SharedAccountRun):
        for symbol in train_outcome.symbols:
            symbol_trades = train_outcome.trades[train_outcome.trades["symbol"] == symbol]
            for group in closed_trades_by_regime(symbol_trades, regime_by_open_time, timeframe):
                metrics[f"per_symbol_{group.regime}_profit_factor_{symbol}"] = group.profit_factor
    if judged_count == 0:
        summary = f"No regime has {minimum_trades} or more closed trades; nothing to judge."
    elif failing:
        summary = f"Profit factor below {minimum_profit_factor:.2f} in: {', '.join(failing)}."
    else:
        summary = (
            f"Every regime with ≥ {minimum_trades} trades keeps profit factor"
            f" ≥ {minimum_profit_factor:.2f}."
        )
    return CheckResult(
        REGIME_SPLIT,
        judged_count > 0 and not failing,
        "\n".join([summary, "", *lines]),
        metrics,
    )


def _check_period_metrics(
    name: str,
    outcome: JudgedOutcome,
    minimum_profit_factor: float,
    minimum_trade_count: int,
    maximum_drawdown_fraction: float,
) -> CheckResult:
    if isinstance(outcome, RunFailure):
        return CheckResult(name, False, f"Could not run: {outcome.reason}")
    metrics = outcome.after_costs
    key_metrics = {**_key_metrics(metrics), **_per_symbol_period_metrics(outcome)}
    if metrics.trade_count == 0:
        return CheckResult(name, False, "No closed trades: nothing to judge.", key_metrics)
    criteria = [
        (
            _profit_factor_at_least(metrics.profit_factor, minimum_profit_factor),
            f"profit factor {format_ratio(metrics.profit_factor)}"
            f" (required ≥ {minimum_profit_factor:.2f})",
        ),
        (
            metrics.trade_count >= minimum_trade_count,
            f"{metrics.trade_count} closed trades (required ≥ {minimum_trade_count})",
        ),
        (
            metrics.max_drawdown_fraction <= maximum_drawdown_fraction,
            f"max drawdown {format_percent(metrics.max_drawdown_fraction)}"
            f" (required ≤ {format_percent(maximum_drawdown_fraction)})",
        ),
    ]
    lines = [f"- {'ok' if met else 'FAIL'}: {text}" for met, text in criteria]
    lines.append(f"- total return {format_percent(metrics.total_return_fraction)}")
    lines += _per_symbol_lines(outcome)
    return CheckResult(name, all(met for met, _ in criteria), "\n".join(lines), key_metrics)


def _key_metrics(metrics: PerformanceMetrics) -> dict[str, MetricValue]:
    return {
        "trade_count": metrics.trade_count,
        "profit_factor": metrics.profit_factor,
        "max_drawdown_fraction": metrics.max_drawdown_fraction,
        "total_return_fraction": metrics.total_return_fraction,
        "win_rate": metrics.win_rate,
    }


def closed_trade_pnl(trades: pd.DataFrame) -> "np.ndarray[Any, np.dtype[np.float64]]":
    return trades.loc[trades["status"] == "Closed", "pnl"].to_numpy(dtype=np.float64)


def _symbol_summaries(outcome: JudgedBacktest) -> Mapping[str, SymbolTradeSummary]:
    return outcome.symbol_summaries if isinstance(outcome, SharedAccountRun) else {}


def _per_symbol_period_metrics(outcome: JudgedBacktest) -> dict[str, MetricValue]:
    if not isinstance(outcome, SharedAccountRun):
        return {}
    metrics: dict[str, MetricValue] = {
        "symbols": ", ".join(outcome.symbols),
        "missing_symbols": ", ".join(outcome.missing_symbols),
        "skipped_entry_count": outcome.skipped_entry_count,
        "skipped_entries_by_symbol": {
            symbol: summary.skipped_entry_count
            for symbol, summary in outcome.symbol_summaries.items()
        },
    }
    for symbol, summary in outcome.symbol_summaries.items():
        metrics[f"per_symbol_trade_count_{symbol}"] = summary.trade_count
        metrics[f"per_symbol_profit_factor_{symbol}"] = summary.profit_factor
        metrics[f"per_symbol_net_pnl_{symbol}"] = summary.net_pnl
    return metrics


def _per_symbol_lines(outcome: JudgedBacktest) -> list[str]:
    if not isinstance(outcome, SharedAccountRun):
        return []
    lines = [
        f"- entries skipped for lack of free cash: {outcome.skipped_entry_count}",
        "",
        f"One shared account over {len(outcome.symbols)} symbols; per symbol, its closed"
        " trades in that ledger:",
    ]
    lines += [
        f"- {symbol}: {summary.trade_count} trades,"
        f" profit factor {format_ratio(summary.profit_factor)},"
        f" net PnL {summary.net_pnl:,.2f},"
        f" {summary.skipped_entry_count} entries skipped"
        for symbol, summary in outcome.symbol_summaries.items()
    ]
    lines += [
        f"- {symbol}: not in the ledger (could not run: {reason})"
        for symbol, reason in outcome.missing_symbols.items()
    ]
    return lines


def _per_year_metrics(closed_trades: pd.DataFrame) -> dict[str, MetricValue]:
    years = pd.DatetimeIndex(closed_trades["entry_time"]).year.to_numpy()
    pnl = closed_trades["pnl"].to_numpy(dtype=float)
    metrics: dict[str, MetricValue] = {}
    for year in sorted(set(years.tolist())):
        year_pnl = pnl[years == year]
        metrics[f"year_{year}_trade_count"] = len(year_pnl)
        metrics[f"year_{year}_pf"] = profit_factor_from_pnl(year_pnl.tolist())
    return metrics


def _profitable_window(
    trade_count: int, profit_factor: float | None, thresholds: ValidationThresholds
) -> bool:
    enough_trades = trade_count >= thresholds.walk_forward_window_minimum_trade_count
    return enough_trades and _profit_factor_above(profit_factor, 1.0)


def _lower_profit_factor(current: float | None, candidate: float | None) -> float | None:
    if current is None:
        return candidate
    if candidate is None:
        return current
    return min(current, candidate)


def _float_or_none(value: MetricValue) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _profit_factor_at_least(profit_factor: float | None, minimum: float) -> bool:
    return profit_factor is not None and profit_factor >= minimum


def _profit_factor_above(profit_factor: float | None, minimum: float) -> bool:
    return profit_factor is not None and profit_factor > minimum


def format_ratio(value: float | None) -> str:
    if value is None:
        return "n/a"
    return "inf" if math.isinf(value) else f"{value:.2f}"


def format_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"
