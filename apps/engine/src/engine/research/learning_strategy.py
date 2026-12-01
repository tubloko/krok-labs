"""The phase 1 learning strategy: buy a sharp drop, hold for a fixed time.

Its purpose is calibrating the backtest, not making money. All functions are
pure and operate on signal bars: a signal on bar t is computed from data up to
and including bar t's close; execution on the following bar's open is the
backtest's job, not this module's.
"""

import pandas as pd

STRATEGY_NAME = "learning mean reversion"


def mean_reversion_entries(
    candles: pd.DataFrame, lookback_candles: int, drop_fraction: float
) -> "pd.Series[bool]":
    """True on bar t when close[t] / close[t - lookback_candles] - 1 <= -drop_fraction.

    The first `lookback_candles` bars have no reference close and are always False.
    Lookback counts rows, so across a data gap it spans more wall-clock time.
    """
    if lookback_candles < 1:
        raise ValueError("lookback_candles must be at least 1")
    if drop_fraction <= 0:
        raise ValueError("drop_fraction must be positive")
    close = candles["close"]
    change_over_lookback = close / close.shift(lookback_candles) - 1
    entries = (change_over_lookback <= -drop_fraction).astype(bool)
    entries.iloc[:lookback_candles] = False
    return entries
