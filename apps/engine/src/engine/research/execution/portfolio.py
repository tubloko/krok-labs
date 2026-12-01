"""Shared-capital portfolio of the execution contract (docs/execution-contract.md, 4).

One account walks every symbol's lifecycle forward in time. At a fill, the entry commits
equity_fraction x account equity (cash plus open positions marked at that open, or at
their last close when their symbol has no bar then); the commitment includes the entry
fee, so equity_fraction 1.0 spends exactly the free cash. An entry whose commitment
exceeds the free cash is skipped, and the symbol stays flat.

Within one bar time: exits filling at the open come first (their proceeds can fund that
open's entries), then entries in spec symbol order against one equity snapshot, then
exits inside the bar (stop or target touched by the range), whose proceeds only fund
later bars.
"""

import heapq
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Literal

import numpy as np
import pandas as pd

from engine.marketdata.timeframes import timeframe_milliseconds
from engine.research.backtest import PerformanceMetrics
from engine.research.execution.lifecycle import (
    BarPrices,
    ExitReason,
    ExitRules,
    PositionExit,
    entry_fill_price,
    position_exit,
    signal_bars,
)

SkipReason = Literal["insufficient_cash"]

MILLISECONDS_PER_YEAR = 365 * 24 * 60 * 60 * 1000

IntArray = np.ndarray[Any, np.dtype[np.int64]]
FloatArray = np.ndarray[Any, np.dtype[np.float64]]


@dataclass(frozen=True)
class PortfolioSymbolInput:
    symbol: str
    candles: pd.DataFrame
    raw_entry_signals: "pd.Series[bool]"


@dataclass(frozen=True)
class PortfolioLedger:
    """The shared account's history.

    trades: one row per position, ordered by entry time then spec symbol order. size is the
    quantity in units, as in backtest trades. An Open row has no exit time or price, zero
    exit fees, exit_reason end_of_data, and pnl/return_fraction marked at its symbol's last
    close without exit costs.
    skipped_entries: symbol, signal_time, fill_time, reason.
    equity_curve and cash_curve: per unified bar time, at that bar's close.
    cash_after_each_fill: the cash balance right after every entry and exit, in fill order.
    """

    trades: pd.DataFrame
    skipped_entries: pd.DataFrame
    equity_curve: "pd.Series[float]"
    cash_curve: "pd.Series[float]"
    cash_after_each_fill: tuple[float, ...]
    after_costs: PerformanceMetrics


class _Phase(IntEnum):
    OPEN_EXIT = 0
    ENTRY = 1
    INTRABAR_EXIT = 2


@dataclass(frozen=True)
class _Position:
    """closing is None when no exit triggers before the end of the data."""

    symbol_rank: int
    entry_bar: int
    entry_price: float
    quantity: float
    entry_fees: float
    closing: PositionExit | None


@dataclass(frozen=True)
class _SkippedEntry:
    symbol_rank: int
    signal_bar: int
    reason: SkipReason


@dataclass
class _SymbolState:
    rank: int
    symbol: str
    prices: BarPrices
    open_times: IntArray
    signal_bars: list[int]
    signal_cursor: int = 0
    pending_signal_bar: int | None = None
    position: _Position | None = None

    def price_at_open_of(self, time: int) -> float:
        bar = int(np.searchsorted(self.open_times, time, side="right")) - 1
        if self.open_times[bar] == time:
            return float(self.prices.open[bar])
        return float(self.prices.close[bar])


@dataclass
class _AccountWalk:
    cash: float
    fill_times: list[int] = field(default_factory=list)
    cash_after_each_fill: list[float] = field(default_factory=list)
    positions: list[_Position] = field(default_factory=list)
    skipped: list[_SkippedEntry] = field(default_factory=list)

    def record_cash(self, time: int, cash: float) -> None:
        self.cash = cash
        self.fill_times.append(time)
        self.cash_after_each_fill.append(cash)


def simulate_portfolio(
    symbol_inputs: Sequence[PortfolioSymbolInput],
    spec_symbol_order: Sequence[str],
    stop_loss_fraction: float | None,
    take_profit_fraction: float | None,
    max_hold_candles: int,
    equity_fraction: float,
    fee_rate: float,
    slippage_fraction: float,
    initial_equity: float,
    timeframe: str,
) -> PortfolioLedger:
    if not symbol_inputs:
        raise ValueError("a portfolio needs at least one symbol")
    if not 0.0 < equity_fraction <= 1.0:
        raise ValueError("equity_fraction must be in (0, 1]")
    states = _symbol_states(symbol_inputs, spec_symbol_order)
    walk = _walk_shared_account(
        states,
        ExitRules(stop_loss_fraction, take_profit_fraction, max_hold_candles),
        equity_fraction,
        fee_rate,
        slippage_fraction,
        initial_equity,
    )
    unified_times: IntArray = np.unique(np.concatenate([state.open_times for state in states]))
    cash_curve = _cash_curve(walk, unified_times, initial_equity)
    equity_curve = cash_curve + _position_values(walk.positions, states, unified_times)
    index = _time_index(unified_times)
    equity_series = pd.Series(equity_curve, index=index, name="equity")
    trades = _trades_frame(walk.positions, states, fee_rate)
    return PortfolioLedger(
        trades=trades,
        skipped_entries=_skipped_frame(walk.skipped, states),
        equity_curve=equity_series,
        cash_curve=pd.Series(cash_curve, index=index, name="cash"),
        cash_after_each_fill=tuple(walk.cash_after_each_fill),
        after_costs=_performance_metrics(trades, equity_curve, initial_equity, timeframe),
    )


def _symbol_states(
    symbol_inputs: Sequence[PortfolioSymbolInput], spec_symbol_order: Sequence[str]
) -> list[_SymbolState]:
    rank_by_symbol = {symbol: rank for rank, symbol in enumerate(spec_symbol_order)}
    symbols = [item.symbol for item in symbol_inputs]
    if len(set(symbols)) != len(symbols):
        raise ValueError("each symbol can appear in the portfolio only once")
    unknown = [symbol for symbol in symbols if symbol not in rank_by_symbol]
    if unknown:
        raise ValueError(f"symbols missing from spec_symbol_order: {unknown}")
    ordered = sorted(symbol_inputs, key=lambda item: rank_by_symbol[item.symbol])
    return [
        _SymbolState(
            rank=rank,
            symbol=item.symbol,
            prices=BarPrices.from_candles(item.candles),
            open_times=item.candles["open_time"].to_numpy(dtype=np.int64),
            signal_bars=signal_bars(item.candles, item.raw_entry_signals),
        )
        for rank, item in enumerate(ordered)
    ]


def _walk_shared_account(
    states: list[_SymbolState],
    rules: ExitRules,
    equity_fraction: float,
    fee_rate: float,
    slippage_fraction: float,
    initial_equity: float,
) -> _AccountWalk:
    walk = _AccountWalk(cash=initial_equity)
    events: list[tuple[int, _Phase, int]] = []

    def schedule_next_entry(state: _SymbolState, first_eligible_signal_bar: int) -> None:
        while (
            state.signal_cursor < len(state.signal_bars)
            and state.signal_bars[state.signal_cursor] < first_eligible_signal_bar
        ):
            state.signal_cursor += 1
        if state.signal_cursor == len(state.signal_bars):
            return
        signal_bar = state.signal_bars[state.signal_cursor]
        if signal_bar + 1 >= len(state.prices):
            return
        state.pending_signal_bar = signal_bar
        heapq.heappush(events, (int(state.open_times[signal_bar + 1]), _Phase.ENTRY, state.rank))

    def schedule_exit(state: _SymbolState, entry_bar: int, closing: PositionExit) -> None:
        phase = (
            _Phase.OPEN_EXIT
            if closing.at_open and closing.bar > entry_bar
            else _Phase.INTRABAR_EXIT
        )
        heapq.heappush(events, (int(state.open_times[closing.bar]), phase, state.rank))

    for state in states:
        schedule_next_entry(state, 0)

    equity_snapshot_time: int | None = None
    equity_snapshot = 0.0
    while events:
        time, phase, rank = heapq.heappop(events)
        state = states[rank]
        if phase is _Phase.ENTRY:
            if equity_snapshot_time != time:
                equity_snapshot_time = time
                equity_snapshot = walk.cash + sum(
                    other.position.quantity * other.price_at_open_of(time)
                    for other in states
                    if other.position is not None
                )
            signal_bar = state.pending_signal_bar
            if signal_bar is None:
                raise AssertionError("an entry event needs a pending signal")
            state.pending_signal_bar = None
            state.signal_cursor += 1
            entry_bar = signal_bar + 1
            commitment = equity_fraction * equity_snapshot
            if walk.cash < commitment:
                walk.skipped.append(_SkippedEntry(rank, signal_bar, "insufficient_cash"))
                schedule_next_entry(state, entry_bar)
                continue
            notional = commitment / (1.0 + fee_rate)
            entry_price = entry_fill_price(state.prices, entry_bar, slippage_fraction)
            closing = position_exit(state.prices, entry_bar, entry_price, rules, slippage_fraction)
            state.position = _Position(
                symbol_rank=rank,
                entry_bar=entry_bar,
                entry_price=entry_price,
                quantity=notional / entry_price,
                entry_fees=commitment - notional,
                closing=closing,
            )
            walk.record_cash(time, walk.cash - commitment)
            if closing is not None:
                schedule_exit(state, entry_bar, closing)
            continue
        position = state.position
        if position is None or position.closing is None:
            raise AssertionError("an exit event needs an open position with a known exit")
        proceeds = position.quantity * position.closing.price
        walk.record_cash(time, walk.cash + proceeds * (1.0 - fee_rate))
        walk.positions.append(position)
        state.position = None
        schedule_next_entry(state, position.closing.bar)

    for state in states:
        if state.position is not None:
            walk.positions.append(state.position)
    return walk


def _cash_curve(walk: _AccountWalk, unified_times: IntArray, initial_equity: float) -> FloatArray:
    cash_levels = np.concatenate(([initial_equity], np.asarray(walk.cash_after_each_fill)))
    fills_by_bar_close = np.searchsorted(np.asarray(walk.fill_times), unified_times, side="right")
    return cash_levels[fills_by_bar_close].astype(np.float64)


def _position_values(
    positions: list[_Position], states: list[_SymbolState], unified_times: IntArray
) -> FloatArray:
    values = np.zeros(len(unified_times), dtype=np.float64)
    for position in positions:
        state = states[position.symbol_rank]
        first = int(np.searchsorted(unified_times, state.open_times[position.entry_bar]))
        end = (
            len(unified_times)
            if position.closing is None
            else int(np.searchsorted(unified_times, state.open_times[position.closing.bar]))
        )
        held_times = unified_times[first:end]
        last_known_bars = np.searchsorted(state.open_times, held_times, side="right") - 1
        values[first:end] += position.quantity * state.prices.close[last_known_bars]
    return values


def _time_index(open_times: IntArray) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(pd.to_datetime(open_times, unit="ms", utc=True))
    index.name = "open_time"
    return index


def _timestamp(open_time: int) -> pd.Timestamp:
    return pd.Timestamp(open_time, unit="ms", tz="UTC")


def _trades_frame(
    positions: list[_Position], states: list[_SymbolState], fee_rate: float
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    ordered = sorted(
        positions,
        key=lambda position: (
            int(states[position.symbol_rank].open_times[position.entry_bar]),
            position.symbol_rank,
        ),
    )
    for position in ordered:
        state = states[position.symbol_rank]
        notional = position.quantity * position.entry_price
        exit_reason: ExitReason
        exit_time: pd.Timestamp | None
        if position.closing is None:
            exit_time = None
            exit_price = math.nan
            exit_fees = 0.0
            exit_reason = "end_of_data"
            exit_value = position.quantity * float(state.prices.close[-1])
            status = "Open"
        else:
            exit_time = _timestamp(int(state.open_times[position.closing.bar]))
            exit_price = position.closing.price
            exit_value = position.quantity * exit_price
            exit_fees = exit_value * fee_rate
            exit_reason = position.closing.reason
            status = "Closed"
        pnl = exit_value - exit_fees - notional - position.entry_fees
        rows.append(
            {
                "symbol": state.symbol,
                "entry_time": _timestamp(int(state.open_times[position.entry_bar])),
                "exit_time": exit_time,
                "entry_price": position.entry_price,
                "exit_price": exit_price,
                "size": position.quantity,
                "pnl": pnl,
                "return_fraction": pnl / notional,
                "exit_reason": exit_reason,
                "entry_fees": position.entry_fees,
                "exit_fees": exit_fees,
                "status": status,
            }
        )
    columns = [
        "symbol",
        "entry_time",
        "exit_time",
        "entry_price",
        "exit_price",
        "size",
        "pnl",
        "return_fraction",
        "exit_reason",
        "entry_fees",
        "exit_fees",
        "status",
    ]
    trades = pd.DataFrame(rows, columns=columns)
    trades["entry_time"] = pd.to_datetime(trades["entry_time"], utc=True)
    trades["exit_time"] = pd.to_datetime(trades["exit_time"], utc=True)
    return trades


def _skipped_frame(skipped: list[_SkippedEntry], states: list[_SymbolState]) -> pd.DataFrame:
    rows = [
        {
            "symbol": states[entry.symbol_rank].symbol,
            "signal_time": _timestamp(int(states[entry.symbol_rank].open_times[entry.signal_bar])),
            "fill_time": _timestamp(
                int(states[entry.symbol_rank].open_times[entry.signal_bar + 1])
            ),
            "reason": entry.reason,
        }
        for entry in skipped
    ]
    frame = pd.DataFrame(rows, columns=["symbol", "signal_time", "fill_time", "reason"])
    frame["signal_time"] = pd.to_datetime(frame["signal_time"], utc=True)
    frame["fill_time"] = pd.to_datetime(frame["fill_time"], utc=True)
    return frame


def _performance_metrics(
    trades: pd.DataFrame,
    equity: FloatArray,
    initial_equity: float,
    timeframe: str,
) -> PerformanceMetrics:
    closed = trades[trades["status"] == "Closed"]
    winning = closed[closed["pnl"] > 0]
    losing = closed[closed["pnl"] < 0]
    trade_count = len(closed)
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
        total_return_fraction=float(equity[-1] / initial_equity - 1.0),
        max_drawdown_fraction=float(np.max(1.0 - equity / np.maximum.accumulate(equity))),
        sharpe_ratio=_sharpe_ratio(equity, initial_equity, timeframe),
        total_fees_paid=float(trades["entry_fees"].sum() + trades["exit_fees"].sum()),
        position_open_at_end=bool((trades["status"] == "Open").any()),
    )


def _sharpe_ratio(equity: FloatArray, initial_equity: float, timeframe: str) -> float | None:
    """Annualized per-bar Sharpe as vectorbt computes it for run_backtest (ddof 1, 365-day year).

    None when it is undefined: fewer than two bars or a flat curve.
    """
    previous = np.concatenate(([initial_equity], equity[:-1]))
    bar_returns = equity / previous - 1.0
    if len(bar_returns) < 2:
        return None
    deviation = float(np.std(bar_returns, ddof=1))
    if deviation == 0.0:
        return None
    bars_per_year = MILLISECONDS_PER_YEAR / timeframe_milliseconds(timeframe)
    sharpe = float(np.mean(bar_returns)) / deviation * math.sqrt(bars_per_year)
    return sharpe if math.isfinite(sharpe) else None


def _mean_or_none(values: "pd.Series[float]") -> float | None:
    return float(values.mean()) if len(values) else None
