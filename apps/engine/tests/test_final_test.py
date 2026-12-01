"""The final-test exam: warm-up stitching, verdicts, the dry run's footprint, import isolation."""

import ast
from collections import deque
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from structlog.testing import capture_logs

import engine
from engine.cli import main
from engine.marketdata.funding import write_funding
from engine.marketdata.long_short import write_long_short
from engine.marketdata.storage import CANDLE_COLUMNS, month_path, write_month
from engine.research.backtest import BacktestResult, PerformanceMetrics
from engine.research.final_test import (
    final_test_entry_signals,
    final_test_footprint,
    judge_final_test,
    render_final_test_report,
    run_final_test,
)
from engine.research.validation.checks import RunFailure, ValidationThresholds
from engine.research.validation.shared_account import SharedAccountRun
from engine.strategyspec.interpreter import entries_from_spec
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

FOUR_HOURS = 4 * 3_600_000
EIGHT_HOURS = 8 * 3_600_000
CUTOFF = date(2026, 5, 1)
FINAL_TEST_START = datetime(2026, 5, 1, tzinfo=UTC)
DATA_START = datetime(2026, 2, 1, tzinfo=UTC)
DATA_END = datetime(2026, 7, 1, tzinfo=UTC)
# 534 research bars before the cutoff: more than the 300-bar minimum warm-up.
RESEARCH_BAR_COUNT = (
    milliseconds_from_datetime(FINAL_TEST_START) - milliseconds_from_datetime(DATA_START)
) // FOUR_HOURS
BAR_COUNT = (
    milliseconds_from_datetime(DATA_END) - milliseconds_from_datetime(DATA_START)
) // FOUR_HOURS
RISING_FINAL_TEST_BARS = 50
THRESHOLDS = ValidationThresholds()

MOVING_AVERAGE_SPEC = StrategySpec.model_validate(
    {
        "name": "Above the 200-bar average",
        "symbols": ["ETHUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [{"block": "moving_average", "window_candles": 200, "relation": "close_above"}]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 1.0,
    }
)
FUNDING_SPEC = StrategySpec.model_validate(
    {
        "name": "Positive average funding",
        "symbols": ["ETHUSDT", "SOLUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "funding_rate_average",
                    "settlement_count": 9,
                    "operator": ">=",
                    "threshold_fraction": 0.0,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 0.5,
    }
)


def rising_then_falling_candles() -> pd.DataFrame:
    """Rises 0.1 per bar through the research months and the first 50 final-test bars, then
    falls 0.5 per bar: the close sits above its 200-bar average exactly while it rises."""
    turn = RESEARCH_BAR_COUNT + RISING_FINAL_TEST_BARS
    bars = np.arange(BAR_COUNT)
    close = np.where(bars < turn, 100 + 0.1 * bars, 100 + 0.1 * turn - 0.5 * (bars - turn))
    return pd.DataFrame(
        {
            "open_time": milliseconds_from_datetime(DATA_START) + bars * FOUR_HOURS,
            "open": close,
            "high": close * 1.001,
            "low": close * 0.999,
            "close": close,
            "volume": 1.0,
        }
    )[CANDLE_COLUMNS]


LONG_SHORT_SPEC = StrategySpec.model_validate(
    {
        "name": "Top traders turning long",
        "symbols": ["ETHUSDT", "SOLUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "top_trader_ratio_change",
                    "lookback_candles": 3,
                    "operator": ">=",
                    "threshold_fraction": 0.0,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 0.5,
    }
)


def alternating_funding() -> pd.DataFrame:
    """Settlements every 8h; the sign flips every 12 settlements."""
    settlement_count = (
        milliseconds_from_datetime(DATA_END) - milliseconds_from_datetime(DATA_START)
    ) // EIGHT_HOURS
    settlements = np.arange(settlement_count)
    return pd.DataFrame(
        {
            "funding_time": milliseconds_from_datetime(DATA_START) + settlements * EIGHT_HOURS,
            "funding_rate": np.where((settlements // 12) % 2 == 0, 0.0001, -0.0001),
        }
    )


def swinging_long_short() -> pd.DataFrame:
    """Hourly top-trader ratios (holes in the 5-minute grid) rising for a day, falling for
    the next."""
    hours = np.arange(
        (milliseconds_from_datetime(DATA_END) - milliseconds_from_datetime(DATA_START)) // 3_600_000
    )
    return pd.DataFrame(
        {
            "long_short_time": milliseconds_from_datetime(DATA_START) + hours * 3_600_000,
            "top_trader_position_ratio": 1.5
            + 0.01 * np.where((hours // 24) % 2 == 0, hours % 24, 24 - hours % 24),
            "account_ratio": 2.0,
            "taker_volume_ratio": 1.0,
        }
    )


def write_candles(data_dir: Path, symbol: str, candles: pd.DataFrame) -> None:
    """Split into month files across the research and final-test areas, as data-update does."""
    open_times = pd.to_datetime(candles["open_time"], unit="ms", utc=True)
    month_keys = (open_times.dt.year * 100 + open_times.dt.month).to_numpy()
    for month_key in sorted(set(month_keys.tolist())):
        year, month = divmod(int(month_key), 100)
        rows = candles[month_keys == month_key].reset_index(drop=True)
        write_month(rows, month_path(data_dir, symbol, "4h", year, month, CUTOFF))


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "data"
    for symbol in ("ETHUSDT", "SOLUSDT"):
        write_candles(directory, symbol, rising_then_falling_candles())
    return directory


def bars_from_cutoff(series: "pd.Series[bool]", candles: pd.DataFrame) -> list[bool]:
    in_final_test = candles["open_time"] >= milliseconds_from_datetime(FINAL_TEST_START)
    return series[in_final_test].tolist()


def test_first_final_test_bar_signals_as_on_the_unsplit_series(data_dir: Path) -> None:
    unsplit = rising_then_falling_candles()
    expected = bars_from_cutoff(entries_from_spec(MOVING_AVERAGE_SPEC, unsplit, None), unsplit)

    signals = final_test_entry_signals(MOVING_AVERAGE_SPEC, "ETHUSDT", data_dir, FINAL_TEST_START)

    assert signals.candles["open_time"].iloc[0] == milliseconds_from_datetime(FINAL_TEST_START)
    assert signals.raw_entry_signals.tolist() == expected
    assert expected[0] and not all(expected)
    without_warm_up = unsplit[
        unsplit["open_time"] >= milliseconds_from_datetime(FINAL_TEST_START)
    ].reset_index(drop=True)
    assert not entries_from_spec(MOVING_AVERAGE_SPEC, without_warm_up, None).iloc[0]


def test_funding_is_stitched_and_a_symbol_without_final_test_funding_is_excluded(
    data_dir: Path,
) -> None:
    funding = alternating_funding()
    write_funding(funding, data_dir, "ETHUSDT", CUTOFF)
    write_funding(funding, data_dir, "SOLUSDT", CUTOFF)
    (data_dir / "final-test" / "funding" / "SOLUSDT.parquet").unlink()
    unsplit = rising_then_falling_candles()

    signals = final_test_entry_signals(FUNDING_SPEC, "ETHUSDT", data_dir, FINAL_TEST_START)
    report = run_final_test(FUNDING_SPEC, data_dir, FINAL_TEST_START)

    assert signals.raw_entry_signals.tolist() == bars_from_cutoff(
        entries_from_spec(FUNDING_SPEC, unsplit, None, funding), unsplit
    )
    assert isinstance(report.outcome, SharedAccountRun)
    assert report.outcome.symbols == ("ETHUSDT",)
    assert "no final-test funding for SOLUSDT" in report.outcome.missing_symbols["SOLUSDT"]
    assert "SOLUSDT: no final-test funding" in render_final_test_report(report)


def test_long_short_is_stitched_and_a_symbol_without_final_test_ratios_is_excluded(
    data_dir: Path,
) -> None:
    long_short = swinging_long_short()
    write_long_short(long_short, data_dir, "ETHUSDT", CUTOFF)
    write_long_short(long_short, data_dir, "SOLUSDT", CUTOFF)
    (data_dir / "final-test" / "long_short" / "SOLUSDT.parquet").unlink()
    unsplit = rising_then_falling_candles()

    signals = final_test_entry_signals(LONG_SHORT_SPEC, "ETHUSDT", data_dir, FINAL_TEST_START)
    footprint = final_test_footprint(LONG_SHORT_SPEC, data_dir, FINAL_TEST_START)
    report = run_final_test(LONG_SHORT_SPEC, data_dir, FINAL_TEST_START)

    expected = bars_from_cutoff(
        entries_from_spec(LONG_SHORT_SPEC, unsplit, None, None, None, long_short), unsplit
    )
    assert signals.raw_entry_signals.tolist() == expected
    assert expected[0] and not all(expected)
    assert [(symbol.symbol, symbol.has_long_short) for symbol in footprint.symbols] == [
        ("ETHUSDT", True),
        ("SOLUSDT", False),
    ]
    assert isinstance(report.outcome, SharedAccountRun)
    assert report.outcome.symbols == ("ETHUSDT",)
    assert (
        "no final-test long/short ratios for SOLUSDT" in report.outcome.missing_symbols["SOLUSDT"]
    )


def test_exam_with_fewer_than_ten_closed_trades_is_insufficient_and_spent(
    data_dir: Path,
) -> None:
    report = run_final_test(MOVING_AVERAGE_SPEC, data_dir, FINAL_TEST_START)
    markdown = render_final_test_report(report)

    assert isinstance(report.outcome, SharedAccountRun)
    assert 0 < report.outcome.after_costs.trade_count < THRESHOLDS.validation_minimum_trade_count
    assert report.verdict == "insufficient trades"
    assert not report.passed
    assert report.newest_bar == datetime(2026, 6, 30, 20, tzinfo=UTC)
    assert report.outcome.equity_curve.index[0] == pd.Timestamp(FINAL_TEST_START)
    assert "INSUFFICIENT TRADES" in markdown
    assert "This exam is spent" in markdown
    assert "| ETHUSDT |" in markdown
    assert "bootstrap 95% profit factor interval" in markdown


NO_TRADES = pd.DataFrame({"entry_time": pd.to_datetime([], utc=True), "pnl": [], "status": []})


def outcome_with(
    profit_factor: float, trade_count: int, max_drawdown_fraction: float
) -> BacktestResult:
    metrics = PerformanceMetrics(
        trade_count=trade_count,
        win_rate=None,
        average_win_fraction=None,
        average_loss_fraction=None,
        profit_factor=profit_factor,
        total_return_fraction=0.0,
        max_drawdown_fraction=max_drawdown_fraction,
        sharpe_ratio=None,
        total_fees_paid=0.0,
        position_open_at_end=False,
    )
    return BacktestResult(
        after_costs=metrics,
        before_costs=metrics,
        equity_curve=pd.Series([10_000.0], index=pd.DatetimeIndex([FINAL_TEST_START])),
        trades=NO_TRADES,
    )


@pytest.mark.parametrize(
    ("profit_factor", "trade_count", "max_drawdown_fraction", "verdict"),
    [
        (1.05, 10, 0.35, "passed"),
        (1.04, 10, 0.35, "failed"),
        (1.05, 10, 0.36, "failed"),
        (1.05, 9, 0.35, "insufficient trades"),
        (3.0, 9, 0.01, "insufficient trades"),
    ],
)
def test_verdict_uses_the_validation_period_criteria(
    profit_factor: float, trade_count: int, max_drawdown_fraction: float, verdict: str
) -> None:
    judged, check = judge_final_test(
        outcome_with(profit_factor, trade_count, max_drawdown_fraction),
        THRESHOLDS,
        np.random.default_rng(0),
    )

    assert judged == verdict
    assert check.passed is (verdict == "passed")


def test_verdict_without_any_symbol_data_is_could_not_run() -> None:
    judged, check = judge_final_test(
        RunFailure("no final-test candles"), THRESHOLDS, np.random.default_rng(0)
    )

    assert judged == "could not run"
    assert "no final-test candles" in check.detail


def configure_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, data_dir: Path
) -> tuple[Path, Path]:
    market_config = tmp_path / "market.toml"
    market_config.write_text(
        '[universe]\nsymbols = ["ETHUSDT", "SOLUSDT"]\n'
        '[timeframes]\naggregated = ["4h"]\n'
        "[final_test]\ncutoff = 2026-05-01\n"
        "[splits]\ntrain_end = 2024-11-01\n"
    )
    artifacts_dir = tmp_path / "artifacts"
    monkeypatch.setenv("KROK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("KROK_ARTIFACTS_DIR", str(artifacts_dir))
    monkeypatch.setenv("KROK_MARKET_CONFIG_PATH", str(market_config))
    # main() reconfigures structlog, which would bypass capture_logs.
    monkeypatch.setattr("engine.cli._configure_logging", lambda: None)
    # Unreachable on purpose: the command must never need the database.
    monkeypatch.setenv("KROK_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(MOVING_AVERAGE_SPEC.model_dump_json())
    return spec_file, artifacts_dir


def test_dry_run_lists_the_footprint_and_opens_no_final_test_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "data"
    for month in ("2026-05", "2026-06"):
        sentinel = data_dir / "final-test" / "candles" / "ETHUSDT" / "4h" / f"{month}.parquet"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_bytes(b"sentinel: any read of this file is a bug")
    spec_file, artifacts_dir = configure_cli(monkeypatch, tmp_path, data_dir)
    parquet_reads: list[Any] = []
    real_read_parquet = pd.read_parquet

    def spy_read_parquet(path: Any, *arguments: Any, **keywords: Any) -> pd.DataFrame:
        parquet_reads.append(path)
        return real_read_parquet(path, *arguments, **keywords)

    monkeypatch.setattr(pd, "read_parquet", spy_read_parquet)

    with capture_logs() as logs:
        main(["research", "final-test", "--spec-file", str(spec_file)])

    assert parquet_reads == []
    assert not artifacts_dir.exists()
    [dry_run] = [log for log in logs if log["event"] == "final_test_dry_run"]
    assert dry_run["final_test_months_on_disk"] == "2026-05..2026-06"
    assert dry_run["pass_criteria"]["minimum_closed_trades"] == 10
    assert dry_run["per_symbol"] == {"ETHUSDT": "2 months 2026-05..2026-06"}


def test_confirmed_run_saves_a_report_and_logs_the_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, data_dir: Path
) -> None:
    spec_file, artifacts_dir = configure_cli(monkeypatch, tmp_path, data_dir)

    with capture_logs() as logs:
        main(["research", "final-test", "--spec-file", str(spec_file), "--confirm"])

    [finished] = [log for log in logs if log["event"] == "final_test_finished"]
    [report_path] = list((artifacts_dir / "final-test").glob("*-above-the-200-bar-average.md"))
    assert finished["verdict"] == "insufficient trades"
    assert finished["report"] == str(report_path)
    assert "# Final test: Above the 200-bar average" in report_path.read_text()


ENGINE_SOURCE = Path(engine.__file__).parent
FINAL_TEST_MODULE = "engine.research.final_test"
# Research and live code that must stay structurally blind to data/final-test.
BLIND_ROOTS = (
    "engine.research.validation",
    "engine.research.ai",
    "engine.research.orchestrator",
    "engine.scanner",
)


def module_source(module: str) -> Path | None:
    candidate = ENGINE_SOURCE.joinpath(*module.split(".")[1:])
    if candidate.with_suffix(".py").is_file():
        return candidate.with_suffix(".py")
    if (candidate / "__init__.py").is_file():
        return candidate / "__init__.py"
    return None


def package_modules(module: str) -> list[str]:
    source = module_source(module)
    if source is None or source.name != "__init__.py":
        return [module]
    return [module] + [f"{module}.{path.stem}" for path in sorted(source.parent.glob("*.py"))]


def imported_engine_modules(module: str) -> set[str]:
    """engine modules a module imports, its own parent packages included (Python runs them)."""
    source = module_source(module)
    assert source is not None, module
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{module} uses a relative import"
            base = node.module or ""
            names = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        imported |= {name for name in names if name.startswith("engine") and module_source(name)}
    parts = module.split(".")
    imported |= {".".join(parts[:end]) for end in range(1, len(parts))}
    return imported


def reachable_modules(roots: list[str]) -> set[str]:
    reached = set(roots)
    pending = deque(roots)
    while pending:
        for imported in imported_engine_modules(pending.popleft()) - reached:
            reached.add(imported)
            pending.append(imported)
    return reached


def test_research_and_scanner_code_cannot_reach_the_final_test_module() -> None:
    roots = [module for root in BLIND_ROOTS for module in package_modules(root)]

    reached = reachable_modules(roots)

    assert "engine.strategyspec.interpreter" in reached
    assert "engine.research.loader" in reached
    assert FINAL_TEST_MODULE not in reached


def test_only_the_cli_imports_the_final_test_module() -> None:
    modules = [
        ".".join(["engine", *path.relative_to(ENGINE_SOURCE).with_suffix("").parts])
        for path in ENGINE_SOURCE.rglob("*.py")
    ]

    importers = {
        module for module in modules if FINAL_TEST_MODULE in imported_engine_modules(module)
    }

    assert importers == {"engine.cli"}
