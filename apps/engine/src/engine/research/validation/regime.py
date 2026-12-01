"""Market regime per bar: BTC close above or below its 200-day simple moving average."""

import math
from dataclasses import dataclass
from typing import Final, Literal

import pandas as pd

from engine.marketdata.timeframes import timeframe_milliseconds

REGIME_AVERAGE_DAYS: Final = 200
MILLISECONDS_PER_DAY: Final = 24 * 60 * 60 * 1000

Regime = Literal["above_sma", "below_sma", "undefined"]
JUDGED_REGIMES: Final[tuple[Regime, ...]] = ("above_sma", "below_sma")


@dataclass(frozen=True)
class RegimeTrades:
    regime: Regime
    trade_count: int
    profit_factor: float | None


def regime_window_candles(timeframe: str) -> int:
    """200 days expressed in bars of the timeframe: 1200 for 4h, 4800 for 1h."""
    return REGIME_AVERAGE_DAYS * MILLISECONDS_PER_DAY // timeframe_milliseconds(timeframe)


def classify_btc_regime(btc_candles: pd.DataFrame, window_candles: int) -> "pd.Series[str]":
    """Regime of each BTC bar, indexed by open_time in epoch ms.

    A bar is above_sma when its close is strictly above the SMA of the last
    `window_candles` closes (inclusive of itself), below_sma otherwise, and
    undefined during the average's warm-up.
    """
    close = btc_candles["close"].reset_index(drop=True)
    average = close.rolling(window_candles).mean()
    regime = pd.Series("below_sma", index=close.index, dtype=object)
    regime[close > average] = "above_sma"
    regime[average.isna()] = "undefined"
    regime.index = pd.Index(btc_candles["open_time"].to_numpy())
    return regime


def closed_trades_by_regime(
    trades: pd.DataFrame, regime_by_open_time: "pd.Series[str]", timeframe: str
) -> list[RegimeTrades]:
    """Closed trades grouped by the regime known when each trade was entered.

    The entry fills at the open of the bar after the signal bar, so the regime
    that was known at that moment is the signal bar's: the bar whose open_time
    is one timeframe before the entry. A signal bar missing from the BTC series
    counts as undefined.
    """
    closed = trades[trades["status"] == "Closed"]
    entry_milliseconds = pd.DatetimeIndex(closed["entry_time"]).as_unit("ms").asi8
    signal_bar_milliseconds = entry_milliseconds - timeframe_milliseconds(timeframe)
    regimes = regime_by_open_time.reindex(signal_bar_milliseconds).fillna("undefined").to_numpy()
    pnl = closed["pnl"].to_numpy(dtype=float)
    grouped: list[RegimeTrades] = []
    for regime in (*JUDGED_REGIMES, "undefined"):
        regime_pnl = pnl[regimes == regime]
        grouped.append(
            RegimeTrades(
                regime=regime,
                trade_count=len(regime_pnl),
                profit_factor=profit_factor_from_pnl(regime_pnl.tolist()),
            )
        )
    return grouped


def profit_factor_from_pnl(pnl: list[float]) -> float | None:
    """Gross profit / gross loss, matching PerformanceMetrics.profit_factor's conventions."""
    gross_profit = sum(value for value in pnl if value > 0)
    gross_loss = -sum(value for value in pnl if value < 0)
    if not pnl:
        return None
    if gross_loss == 0:
        return math.inf if gross_profit > 0 else None
    return gross_profit / gross_loss
