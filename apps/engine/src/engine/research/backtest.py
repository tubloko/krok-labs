"""vectorbt wrapper with the project's execution conventions baked in.

Signals arrive on signal bars (computed from data up to that bar's close) and
are executed on the next bar's open. Research code uses float64 on purpose;
Decimal belongs to the execution side only.
"""

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
import vectorbt

from engine.marketdata.timeframes import timeframe_milliseconds

INITIAL_EQUITY = 10_000.0

TRADE_COLUMNS = {
    "Entry Timestamp": "entry_time",
    "Avg Entry Price": "entry_price",
    "Exit Timestamp": "exit_time",
    "Avg Exit Price": "exit_price",
    "Size": "size",
    "Entry Fees": "entry_fees",
    "Exit Fees": "exit_fees",
    "PnL": "pnl",
    "Return": "return_fraction",
    "Status": "status",
}


@dataclass(frozen=True)
class PerformanceMetrics:
    """Metrics over closed trades; fractions are plain ratios (0.01 = 1%).

    Trade-level metrics are None when there is nothing to measure. A profit
    factor of inf means winners and no losers.
    """

    trade_count: int
    win_rate: float | None
    average_win_fraction: float | None
    average_loss_fraction: float | None
    profit_factor: float | None
    total_return_fraction: float
    max_drawdown_fraction: float
    sharpe_ratio: float | None
    total_fees_paid: float
    position_open_at_end: bool


@dataclass(frozen=True)
class BacktestResult:
    after_costs: PerformanceMetrics
    before_costs: PerformanceMetrics
    equity_curve: "pd.Series[float]"
    trades: pd.DataFrame

    @property
    def total_return_fraction_before_costs(self) -> float:
        return self.before_costs.total_return_fraction

    @property
    def has_trades(self) -> bool:
        return self.after_costs.trade_count > 0 or self.after_costs.position_open_at_end


def run_backtest(
    candles: pd.DataFrame,
    entries: "pd.Series[bool]",
    exits: "pd.Series[bool]",
    timeframe: str,
    fee_rate: float,
    slippage_fraction: float,
    stop_loss_fraction: float | None,
    take_profit_fraction: float | None,
    equity_fraction: float = 1.0,
) -> BacktestResult:
    """Long-only, one position at a time, `equity_fraction` of equity per trade.

    Entries and exits on signal bar t fill at bar t+1's open (plus/minus
    slippage, minus fees). The stop loss is anchored at the actual entry fill
    price; it triggers when a later bar's low touches the stop level and fills
    at that level, or at the bar's open if the bar opens below it, then
    slippage applies. The entry bar itself is not checked for a stop.

    The take profit is anchored the same way and mirrors the stop: it triggers
    when a later bar's high touches the target and fills at the target, or at
    the bar's open if the bar opens above it. When one bar touches both levels,
    vectorbt resolves the stop loss first — the pessimistic reading, since bar
    OHLC cannot say which level was hit first.
    """
    if len(entries) != len(candles) or len(exits) != len(candles):
        raise ValueError("entries and exits must align with candles")
    entry_signals = entries.to_numpy(dtype=bool)
    exit_signals = exits.to_numpy(dtype=bool)
    after_costs_portfolio = _simulate(
        candles,
        entry_signals,
        exit_signals,
        timeframe,
        fee_rate,
        slippage_fraction,
        stop_loss_fraction,
        take_profit_fraction,
        equity_fraction,
    )
    before_costs_portfolio = _simulate(
        candles,
        entry_signals,
        exit_signals,
        timeframe,
        0.0,
        0.0,
        stop_loss_fraction,
        take_profit_fraction,
        equity_fraction,
    )
    trades = _readable_trades(after_costs_portfolio)
    equity_curve: pd.Series[float] = after_costs_portfolio.value().rename("equity")
    return BacktestResult(
        after_costs=_performance_metrics(after_costs_portfolio),
        before_costs=_performance_metrics(before_costs_portfolio),
        equity_curve=equity_curve,
        trades=trades,
    )


def _simulate(
    candles: pd.DataFrame,
    entries: "np.ndarray[Any, np.dtype[np.bool_]]",
    exits: "np.ndarray[Any, np.dtype[np.bool_]]",
    timeframe: str,
    fee_rate: float,
    slippage_fraction: float,
    stop_loss_fraction: float | None,
    take_profit_fraction: float | None,
    equity_fraction: float,
) -> vectorbt.Portfolio:
    index = pd.DatetimeIndex(pd.to_datetime(candles["open_time"], unit="ms", utc=True))
    index.name = "open_time"

    def on_index(column: str) -> "pd.Series[float]":
        return pd.Series(candles[column].to_numpy(dtype=np.float64), index=index)

    def executed_on_next_bar(signals: "np.ndarray[Any, np.dtype[np.bool_]]") -> "pd.Series[bool]":
        shifted = np.zeros_like(signals, dtype=bool)
        shifted[1:] = signals[:-1]
        return pd.Series(shifted, index=index).astype(bool)

    return vectorbt.Portfolio.from_signals(
        close=on_index("close"),
        entries=executed_on_next_bar(entries),
        exits=executed_on_next_bar(exits),
        price=on_index("open"),
        open=on_index("open"),
        high=on_index("high"),
        low=on_index("low"),
        size=equity_fraction,
        size_type="percent",
        fees=fee_rate,
        slippage=slippage_fraction,
        sl_stop=np.nan if stop_loss_fraction is None else stop_loss_fraction,
        tp_stop=np.nan if take_profit_fraction is None else take_profit_fraction,
        stop_entry_price="fillprice",
        stop_exit_price="stopmarket",
        direction="longonly",
        accumulate=False,
        init_cash=INITIAL_EQUITY,
        freq=pd.Timedelta(milliseconds=timeframe_milliseconds(timeframe)),
    )


def _readable_trades(portfolio: vectorbt.Portfolio) -> pd.DataFrame:
    readable: pd.DataFrame = portfolio.trades.records_readable
    return readable[list(TRADE_COLUMNS)].rename(columns=TRADE_COLUMNS).reset_index(drop=True)


def _performance_metrics(portfolio: vectorbt.Portfolio) -> PerformanceMetrics:
    trades = _readable_trades(portfolio)
    closed_trades = trades[trades["status"] == "Closed"]
    winning = closed_trades[closed_trades["pnl"] > 0]
    losing = closed_trades[closed_trades["pnl"] < 0]
    trade_count = len(closed_trades)

    gross_loss = float(-losing["pnl"].sum())
    profit_factor: float | None
    if trade_count == 0:
        profit_factor = None
    elif gross_loss == 0:
        profit_factor = math.inf if len(winning) > 0 else None
    else:
        profit_factor = float(winning["pnl"].sum()) / gross_loss

    return PerformanceMetrics(
        trade_count=trade_count,
        win_rate=len(winning) / trade_count if trade_count else None,
        average_win_fraction=_mean_or_none(winning["return_fraction"]),
        average_loss_fraction=_mean_or_none(losing["return_fraction"]),
        profit_factor=profit_factor,
        total_return_fraction=float(portfolio.total_return()),
        max_drawdown_fraction=abs(float(portfolio.max_drawdown())),
        sharpe_ratio=_finite_or_none(float(portfolio.sharpe_ratio())),
        total_fees_paid=float(portfolio.orders.fees.sum()),
        position_open_at_end=bool((trades["status"] == "Open").any()),
    )


def _mean_or_none(values: "pd.Series[float]") -> float | None:
    return float(values.mean()) if len(values) else None


def _finite_or_none(value: float) -> float | None:
    return value if math.isfinite(value) else None
