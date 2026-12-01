"""Per-symbol position lifecycle of the execution contract (docs/execution-contract.md, 2-3).

A signal on bar t is eligible iff the symbol is flat at t's close (an exit that filled on
bar t counts as flat) and fills at bar t+1's open plus slippage. Stop and target are
anchored at the entry fill price and checked on every bar of the position's life, the
fill bar included. On each bar an open already beyond a level exits at that open; else a
low touching the stop exits at the stop level, else a high touching the target exits at
the target. Because the open is checked first, the stop only wins a same-bar tie when the
bar opened between the levels and its range touched both. A position entered at bar e that
survives its levels exits at bar e + max_hold_candles's open; past the last bar it stays
open. Exits are sells: slippage lowers the fill.
"""

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd

ExitReason = Literal["stop_loss", "take_profit", "time", "end_of_data"]

FloatArray = np.ndarray[Any, np.dtype[np.float64]]


@dataclass(frozen=True)
class BarPrices:
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray

    @classmethod
    def from_candles(cls, candles: pd.DataFrame) -> "BarPrices":
        return cls(
            open=candles["open"].to_numpy(dtype=np.float64),
            high=candles["high"].to_numpy(dtype=np.float64),
            low=candles["low"].to_numpy(dtype=np.float64),
            close=candles["close"].to_numpy(dtype=np.float64),
        )

    def __len__(self) -> int:
        return len(self.open)


@dataclass(frozen=True)
class ExitRules:
    stop_loss_fraction: float | None
    take_profit_fraction: float | None
    max_hold_candles: int

    def __post_init__(self) -> None:
        if self.max_hold_candles < 1:
            raise ValueError("max_hold_candles must be at least 1")


@dataclass(frozen=True)
class PositionExit:
    """price is the sell fill after slippage; at_open tells whether it filled at the bar's open."""

    bar: int
    price: float
    reason: ExitReason
    at_open: bool


@dataclass(frozen=True)
class SymbolTrade:
    """One position in per-1.0-notional terms; exit fields are None while open at the end.

    return_fraction is the after-fees return on the entry notional, None while open.
    """

    entry_signal_bar: int
    entry_bar: int
    entry_price: float
    exit_bar: int | None
    exit_price: float | None
    exit_reason: ExitReason
    return_fraction: float | None


@dataclass(frozen=True)
class SymbolSimulation:
    trades: tuple[SymbolTrade, ...]


def entry_fill_price(prices: BarPrices, entry_bar: int, slippage_fraction: float) -> float:
    return float(prices.open[entry_bar]) * (1.0 + slippage_fraction)


def position_exit(
    prices: BarPrices,
    entry_bar: int,
    entry_price: float,
    rules: ExitRules,
    slippage_fraction: float,
) -> PositionExit | None:
    """How a position entered at entry_bar's open ends, or None when it is open at the end."""
    stop_level = (
        None if rules.stop_loss_fraction is None else entry_price * (1.0 - rules.stop_loss_fraction)
    )
    target_level = (
        None
        if rules.take_profit_fraction is None
        else entry_price * (1.0 + rules.take_profit_fraction)
    )
    time_exit_bar = entry_bar + rules.max_hold_candles
    life = slice(entry_bar, min(time_exit_bar, len(prices)))
    triggered = np.zeros(life.stop - life.start, dtype=bool)
    if stop_level is not None:
        triggered |= (prices.open[life] <= stop_level) | (prices.low[life] <= stop_level)
    if target_level is not None:
        triggered |= (prices.open[life] >= target_level) | (prices.high[life] >= target_level)
    triggered_offsets = np.flatnonzero(triggered)
    if len(triggered_offsets):
        level_exit_bar = entry_bar + int(triggered_offsets[0])
        return _level_exit(prices, level_exit_bar, stop_level, target_level, slippage_fraction)
    if time_exit_bar < len(prices):
        return PositionExit(
            bar=time_exit_bar,
            price=float(prices.open[time_exit_bar]) * (1.0 - slippage_fraction),
            reason="time",
            at_open=True,
        )
    return None


def _level_exit(
    prices: BarPrices,
    bar: int,
    stop_level: float | None,
    target_level: float | None,
    slippage_fraction: float,
) -> PositionExit:
    bar_open = float(prices.open[bar])
    reason: ExitReason
    if stop_level is not None and bar_open <= stop_level:
        raw_price, reason, at_open = bar_open, "stop_loss", True
    elif target_level is not None and bar_open >= target_level:
        raw_price, reason, at_open = bar_open, "take_profit", True
    elif stop_level is not None and prices.low[bar] <= stop_level:
        raw_price, reason, at_open = stop_level, "stop_loss", False
    elif target_level is not None:
        raw_price, reason, at_open = target_level, "take_profit", False
    else:
        raise AssertionError("a level exit needs a triggered level")
    return PositionExit(
        bar=bar, price=raw_price * (1.0 - slippage_fraction), reason=reason, at_open=at_open
    )


def return_after_fees(entry_price: float, exit_price: float, fee_rate: float) -> float:
    """Return on the entry notional with fee_rate charged on the notional of both sides."""
    return exit_price / entry_price * (1.0 - fee_rate) - (1.0 + fee_rate)


def signal_bars(candles: pd.DataFrame, raw_entry_signals: "pd.Series[bool]") -> list[int]:
    if len(raw_entry_signals) != len(candles):
        raise ValueError("raw_entry_signals must align with candles")
    bars: list[int] = np.flatnonzero(raw_entry_signals.to_numpy(dtype=bool)).tolist()
    return bars


def simulate_symbol_trades(
    candles: pd.DataFrame,
    raw_entry_signals: "pd.Series[bool]",
    stop_loss_fraction: float | None,
    take_profit_fraction: float | None,
    max_hold_candles: int,
    fee_rate: float,
    slippage_fraction: float,
) -> SymbolSimulation:
    rules = ExitRules(stop_loss_fraction, take_profit_fraction, max_hold_candles)
    prices = BarPrices.from_candles(candles)
    trades: list[SymbolTrade] = []
    first_eligible_signal_bar = 0
    for signal_bar in signal_bars(candles, raw_entry_signals):
        if signal_bar < first_eligible_signal_bar:
            continue
        entry_bar = signal_bar + 1
        if entry_bar >= len(prices):
            break
        entry_price = entry_fill_price(prices, entry_bar, slippage_fraction)
        closing = position_exit(prices, entry_bar, entry_price, rules, slippage_fraction)
        if closing is None:
            trades.append(
                SymbolTrade(
                    entry_signal_bar=signal_bar,
                    entry_bar=entry_bar,
                    entry_price=entry_price,
                    exit_bar=None,
                    exit_price=None,
                    exit_reason="end_of_data",
                    return_fraction=None,
                )
            )
            break
        trades.append(
            SymbolTrade(
                entry_signal_bar=signal_bar,
                entry_bar=entry_bar,
                entry_price=entry_price,
                exit_bar=closing.bar,
                exit_price=closing.price,
                exit_reason=closing.reason,
                return_fraction=return_after_fees(entry_price, closing.price, fee_rate),
            )
        )
        first_eligible_signal_bar = closing.bar
    return SymbolSimulation(trades=tuple(trades))
