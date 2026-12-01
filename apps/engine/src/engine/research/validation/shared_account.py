"""The shared account every portfolio check judges (docs/execution-contract.md, section 4).

Since thresholds v3-exec the spec symbols trade ONE account: each entry commits the
spec's equity_fraction of the whole account's equity and is skipped when free cash
cannot cover it. Under v2-audit every symbol had its own full account, so an 11-symbol
spec at equity_fraction 1.0 could hold eleven fully sized positions at once, which
unleveraged spot cannot execute. Headline metrics come from the shared ledger; the
per-symbol summaries are that same ledger's trades split by symbol, not separate
simulations.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pandas as pd

from engine.research.backtest import INITIAL_EQUITY, PerformanceMetrics
from engine.research.execution import PortfolioLedger, PortfolioSymbolInput, simulate_portfolio
from engine.research.validation.regime import profit_factor_from_pnl
from engine.strategyspec.interpreter import SpecEntrySignals
from engine.strategyspec.spec import StrategySpec


@dataclass(frozen=True)
class SymbolTradeSummary:
    """One symbol's share of the shared ledger; trade metrics are over its closed trades.

    accepted_entry_count counts every position the account opened, the one still open at
    the end included; skipped_entry_count the eligible signals it could not fund.
    """

    trade_count: int
    profit_factor: float | None
    net_pnl: float
    accepted_entry_count: int
    skipped_entry_count: int


@dataclass(frozen=True)
class SharedAccountRun:
    """symbols ran in spec order; missing_symbols maps each spec symbol that could not run
    (no research data for the range) to the reason, and is in neither ledger nor curve."""

    ledger: PortfolioLedger
    symbols: tuple[str, ...]
    symbol_summaries: Mapping[str, SymbolTradeSummary]
    missing_symbols: Mapping[str, str]

    @property
    def after_costs(self) -> PerformanceMetrics:
        return self.ledger.after_costs

    @property
    def equity_curve(self) -> "pd.Series[float]":
        return self.ledger.equity_curve

    @property
    def trades(self) -> pd.DataFrame:
        return self.ledger.trades

    @property
    def skipped_entry_count(self) -> int:
        return len(self.ledger.skipped_entries)


def simulate_shared_account(
    spec: StrategySpec,
    symbol_signals: Sequence[tuple[str, SpecEntrySignals]],
    missing_symbols: Mapping[str, str],
    fee_rate: float,
    slippage_fraction: float,
    equity_fraction: float,
) -> SharedAccountRun:
    """symbol_signals in spec order: same-bar entries are funded in that order."""
    symbol_order = [symbol for symbol, _ in symbol_signals]
    ledger = simulate_portfolio(
        [
            PortfolioSymbolInput(symbol, signals.candles, signals.raw_entry_signals)
            for symbol, signals in symbol_signals
        ],
        symbol_order,
        stop_loss_fraction=spec.stop_loss_fraction,
        take_profit_fraction=spec.take_profit_fraction,
        max_hold_candles=spec.max_hold_candles,
        equity_fraction=equity_fraction,
        fee_rate=fee_rate,
        slippage_fraction=slippage_fraction,
        initial_equity=INITIAL_EQUITY,
        timeframe=spec.timeframe,
    )
    return SharedAccountRun(
        ledger=ledger,
        symbols=tuple(symbol_order),
        symbol_summaries={symbol: symbol_trade_summary(ledger, symbol) for symbol in symbol_order},
        missing_symbols=dict(missing_symbols),
    )


def symbol_trade_summary(ledger: PortfolioLedger, symbol: str) -> SymbolTradeSummary:
    positions = ledger.trades[ledger.trades["symbol"] == symbol]
    closed_pnl = positions.loc[positions["status"] == "Closed", "pnl"].to_numpy(dtype=float)
    return SymbolTradeSummary(
        trade_count=len(closed_pnl),
        profit_factor=profit_factor_from_pnl(closed_pnl.tolist()),
        net_pnl=float(closed_pnl.sum()),
        accepted_entry_count=len(positions),
        skipped_entry_count=int((ledger.skipped_entries["symbol"] == symbol).sum()),
    )
