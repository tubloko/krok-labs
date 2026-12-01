"""Random-timing baseline: the same account, exits and costs, with the entry logic removed.

Each simulation signals each symbol as many times as the strategy's shared account
accepted entries there on train, at bars drawn uniformly at random, and runs those
signals through the contract executor on one shared account exactly as the strategy's
own signals ran (docs/execution-contract.md, 7.2): spec symbol order, equity_fraction
sizing capped by free cash, stop loss, take profit, max_hold_candles, fees, slippage.
The simulations' profit factors are the distribution an edge has to beat: a profit
factor that random timing reaches routinely says nothing about the entry rule.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from engine.research.backtest import INITIAL_EQUITY
from engine.research.execution import PortfolioSymbolInput, simulate_portfolio
from engine.strategyspec.spec import StrategySpec


@dataclass(frozen=True)
class NullBaselineSymbol:
    """Train candles of one symbol, how many entries the strategy's account accepted there,
    and the first bar on which the strategy could have signaled (indicator warm-up and the
    data its entry needs both in place)."""

    symbol: str
    candles: pd.DataFrame
    entry_count: int
    first_eligible_bar: int


def null_profit_factors(
    symbols: Sequence[NullBaselineSymbol],
    spec: StrategySpec,
    fee_rate: float,
    slippage_fraction: float,
    simulation_count: int,
    generator: np.random.Generator,
) -> list[float | None]:
    """After-costs profit factor of each simulation's shared account, None without trades.

    symbols in spec order.
    """
    entry_matrices = null_entry_matrices(symbols, spec, simulation_count, generator)
    symbol_order = [item.symbol for item in symbols]
    profit_factors: list[float | None] = []
    for simulation in range(simulation_count):
        ledger = simulate_portfolio(
            [
                PortfolioSymbolInput(
                    item.symbol,
                    item.candles,
                    pd.Series(entries[:, simulation], index=item.candles.index, dtype=bool),
                )
                for item, entries in zip(symbols, entry_matrices, strict=True)
            ],
            symbol_order,
            stop_loss_fraction=spec.stop_loss_fraction,
            take_profit_fraction=spec.take_profit_fraction,
            max_hold_candles=spec.max_hold_candles,
            equity_fraction=spec.equity_fraction,
            fee_rate=fee_rate,
            slippage_fraction=slippage_fraction,
            initial_equity=INITIAL_EQUITY,
            timeframe=spec.timeframe,
        )
        profit_factors.append(ledger.after_costs.profit_factor)
    return profit_factors


def null_entry_matrices(
    symbols: Sequence[NullBaselineSymbol],
    spec: StrategySpec,
    simulation_count: int,
    generator: np.random.Generator,
) -> "list[np.ndarray[Any, np.dtype[np.bool_]]]":
    """One (bars x simulations) signal matrix per symbol, each column entry_count signals.

    Drawn one symbol at a time, all before any simulation runs, so the seed alone fixes
    every simulation.
    """
    return [
        random_entry_matrix(
            bar_count=len(item.candles),
            entry_count=item.entry_count,
            first_eligible_bar=item.first_eligible_bar,
            minimum_spacing=spec.max_hold_candles + 1,
            simulation_count=simulation_count,
            generator=generator,
        )
        for item in symbols
    ]


def random_entry_matrix(
    *,
    bar_count: int,
    entry_count: int,
    first_eligible_bar: int,
    minimum_spacing: int,
    simulation_count: int,
    generator: np.random.Generator,
) -> "np.ndarray[Any, np.dtype[np.bool_]]":
    """(bars x simulations) signal matrix with entry_count random signal bars per column.

    Eligible bars run from first_eligible_bar (the strategy cannot signal earlier) to the
    second-to-last bar (a later signal never fills). Bars are drawn uniformly among
    placements at least minimum_spacing apart: with minimum_spacing max_hold_candles + 1
    every signal finds its symbol flat (a position lasts at most max_hold_candles bars), so
    only the shared account's cash can drop one. When that many spaced entries do not fit,
    bars are drawn without spacing and the executor drops the ones that find a position
    open.
    """
    entries = np.zeros((bar_count, simulation_count), dtype=bool)
    first = min(first_eligible_bar, max(bar_count - 2, 0))
    eligible_count = bar_count - 1 - first
    count = min(entry_count, max(eligible_count, 0))
    if count <= 0:
        return entries
    slack = minimum_spacing - 1
    compressed_range = eligible_count - (count - 1) * slack
    spaced = compressed_range >= count
    offsets = slack * np.arange(count) if spaced else np.zeros(count, dtype=np.int64)
    draw_range = compressed_range if spaced else eligible_count
    for column in range(simulation_count):
        drawn = np.sort(generator.choice(draw_range, size=count, replace=False))
        entries[first + drawn + offsets, column] = True
    return entries
