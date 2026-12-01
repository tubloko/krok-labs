"""Sampling statistics over a trade ledger: reported next to the gates, never gates themselves.

Quantiles are order statistics (numpy's inverted-CDF method): every reported bound is a
value that was actually drawn, and an infinite profit factor (a draw without losers)
sorts high instead of turning an interpolation into NaN.
"""

import math
from typing import Any, Final

import numpy as np

BOOTSTRAP_DRAW_COUNT: Final = 1000
BOOTSTRAP_CONFIDENCE: Final = 0.95


def order_statistic(values: "np.ndarray[Any, np.dtype[np.float64]]", quantile: float) -> float:
    return float(np.quantile(values, quantile, method="inverted_cdf"))


def bootstrap_profit_factor_interval(
    pnl: "np.ndarray[Any, np.dtype[np.float64]]",
    generator: np.random.Generator,
    draw_count: int = BOOTSTRAP_DRAW_COUNT,
    confidence: float = BOOTSTRAP_CONFIDENCE,
) -> tuple[float, float] | None:
    """Percentile bootstrap of the profit factor: trades resampled with replacement.

    Draws with neither a winner nor a loser have no profit factor and are left out;
    None when fewer than two trades or no draw has one.
    """
    if len(pnl) < 2:
        return None
    samples = pnl[generator.integers(0, len(pnl), size=(draw_count, len(pnl)))]
    gross_profit = np.where(samples > 0, samples, 0.0).sum(axis=1)
    gross_loss = np.where(samples < 0, -samples, 0.0).sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        profit_factors = gross_profit / gross_loss
    defined = profit_factors[~np.isnan(profit_factors)]
    if not len(defined):
        return None
    tail = (1.0 - confidence) / 2
    return order_statistic(defined, tail), order_statistic(defined, 1.0 - tail)


def mean_trade_t_statistic(pnl: "np.ndarray[Any, np.dtype[np.float64]]") -> float | None:
    """Mean trade PnL over its standard error; None below two trades or with no spread."""
    if len(pnl) < 2:
        return None
    spread = float(np.std(pnl, ddof=1))
    if spread == 0 or not math.isfinite(spread):
        return None
    return float(np.mean(pnl)) / (spread / math.sqrt(len(pnl)))
