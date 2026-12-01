"""The contract executor: the single source of fill semantics for research.

Specified by docs/execution-contract.md.
"""

from engine.research.execution.lifecycle import (
    ExitReason,
    SymbolSimulation,
    SymbolTrade,
    simulate_symbol_trades,
)
from engine.research.execution.portfolio import (
    PortfolioLedger,
    PortfolioSymbolInput,
    SkipReason,
    simulate_portfolio,
)

__all__ = [
    "ExitReason",
    "PortfolioLedger",
    "PortfolioSymbolInput",
    "SkipReason",
    "SymbolSimulation",
    "SymbolTrade",
    "simulate_portfolio",
    "simulate_symbol_trades",
]
