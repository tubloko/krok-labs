import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from engine.research.backtest import INITIAL_EQUITY, BacktestResult, PerformanceMetrics
from engine.utc import datetime_from_milliseconds

REPORTS_SUBDIRECTORY = "backtests"


@dataclass(frozen=True)
class BacktestRunDescription:
    strategy_name: str
    strategy_parameters: Mapping[str, int | float]
    symbol: str
    timeframe: str
    fee_rate: float
    slippage_fraction: float
    stop_loss_fraction: float | None


@dataclass(frozen=True)
class SavedReport:
    report_path: Path
    equity_curve_path: Path


def render_report(
    run: BacktestRunDescription, candles: pd.DataFrame, result: BacktestResult
) -> str:
    first_open = datetime_from_milliseconds(int(candles["open_time"].iloc[0]))
    last_open = datetime_from_milliseconds(int(candles["open_time"].iloc[-1]))
    lines = [
        f"# Backtest: {run.strategy_name} — {run.symbol} {run.timeframe}",
        "",
        "## Strategy parameters",
        "",
        *[f"- {name}: {value}" for name, value in run.strategy_parameters.items()],
        "",
        "## Data",
        "",
        f"- Symbol: {run.symbol}",
        f"- Timeframe: {run.timeframe}",
        f"- First candle open (UTC): {first_open.isoformat()}",
        f"- Last candle open (UTC): {last_open.isoformat()}",
        f"- Candles: {len(candles)}",
        "- Source: research area only (final-test data is never read)",
        "",
        "## Results",
        "",
    ]
    if not result.has_trades:
        lines += ["**No trades: the entry condition never fired in this data range.**", ""]
    lines += _metrics_table(result.before_costs, result.after_costs)
    if result.after_costs.position_open_at_end:
        lines += [
            "",
            "A position was still open at the end of the data; it is excluded from the"
            " trade metrics but marked to market in total return and the equity curve.",
        ]
    lines += ["", *_assumptions(run)]
    return "\n".join(lines) + "\n"


def save_report(
    artifacts_dir: Path,
    report_markdown: str,
    equity_curve: "pd.Series[float]",
    symbol: str,
    timeframe: str,
    created_at: datetime,
) -> SavedReport:
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware UTC")
    stem = f"{created_at.strftime('%Y%m%dT%H%M%SZ')}-{symbol}-{timeframe}"
    directory = artifacts_dir / REPORTS_SUBDIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory / f"{stem}.md"
    equity_curve_path = directory / f"{stem}.equity.parquet"
    report_path.write_text(report_markdown)
    equity_frame = pd.DataFrame(
        {
            "open_time": pd.DatetimeIndex(equity_curve.index).as_unit("ms").asi8,
            "equity": equity_curve.to_numpy(),
        }
    )
    equity_frame.to_parquet(equity_curve_path, index=False)
    return SavedReport(report_path=report_path, equity_curve_path=equity_curve_path)


def _metrics_table(before: PerformanceMetrics, after: PerformanceMetrics) -> list[str]:
    rows: list[tuple[str, Callable[[PerformanceMetrics], str]]] = [
        ("Closed trades", lambda metrics: str(metrics.trade_count)),
        ("Win rate", lambda metrics: _percent(metrics.win_rate)),
        ("Average win per trade", lambda metrics: _percent(metrics.average_win_fraction)),
        ("Average loss per trade", lambda metrics: _percent(metrics.average_loss_fraction)),
        ("Profit factor", lambda metrics: _number(metrics.profit_factor)),
        ("Total return", lambda metrics: _percent(metrics.total_return_fraction)),
        ("Max drawdown", lambda metrics: _percent(metrics.max_drawdown_fraction)),
        ("Sharpe ratio (reference only)", lambda metrics: _number(metrics.sharpe_ratio)),
        (
            f"Fees paid (initial equity {INITIAL_EQUITY:,.0f})",
            lambda metrics: f"{metrics.total_fees_paid:,.2f}",
        ),
    ]
    return [
        "| Metric | Before costs | After costs |",
        "|---|---:|---:|",
        *[f"| {label} | {render(before)} | {render(after)} |" for label, render in rows],
    ]


def _assumptions(run: BacktestRunDescription) -> list[str]:
    stop_line = (
        "- Stop loss: none."
        if run.stop_loss_fraction is None
        else (
            f"- Stop loss: {run.stop_loss_fraction:.2%} below the actual entry fill price."
            " Checked from the bar after entry: triggers when a bar's low touches the"
            " stop level and fills at that level (or at the bar's open if it opens below"
            " it), then slippage applies. The entry bar's own range is not checked, and"
            " stops are resolved on this timeframe's OHLC, not 1m data, so a drop and"
            " recovery inside the entry bar is missed (optimistic)."
        )
    )
    return [
        "## Assumptions",
        "",
        f"- Fees: {run.fee_rate:.3%} of traded value per side (entry and exit).",
        f"- Slippage: {run.slippage_fraction:.3%} against us on every fill.",
        "- Execution: signals are computed on a closed bar and filled at the next bar's"
        " open; no look-ahead.",
        "- One position at a time, long only, 100% of equity per trade, no pyramiding.",
        "- A trade blocks new entries until its scheduled time exit, even if a stop closed"
        " it earlier.",
        stop_line,
        "- Before costs: an identical run with zero fees and zero slippage; stop levels"
        " follow that run's own fill prices, so trades can differ marginally.",
        "- Lookback and holding periods count candles; across a data gap they span more"
        " wall-clock time.",
        "- No spread, minimum order size or lot-size rounding is modelled.",
    ]


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2%}"


def _number(value: float | None) -> str:
    if value is None:
        return "n/a"
    return "inf" if math.isinf(value) else f"{value:.2f}"
