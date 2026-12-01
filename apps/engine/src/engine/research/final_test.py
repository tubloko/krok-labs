"""The final-test exam (docs/final-test-protocol.md), the one sanctioned reader of data/final-test.

Domain rule 4 keeps research code structurally blind to the final-test area; this module is
the one exception, reached only from `engine research final-test`. Validation, AI, the
orchestrator and the scanner must never import it, directly or through another module
(tests/test_final_test.py walks their imports). Research data before the cutoff is read
for warm-up only: the bars the spec's indicators need so that a signal on the first
final-test bar is the one live would have computed.

The exam is the v4 validation-period gate applied to the final-test range: one shared
account over the spec symbols, standard costs, the spec's sizing. Nothing is written to
the database; promoting a candidate is a human decision recorded in the journal.
"""

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

import numpy as np
import pandas as pd
import structlog

from engine.marketdata.funding import FUNDING_COLUMNS, FUNDING_FINAL_TEST_AREA
from engine.marketdata.long_short import LONG_SHORT_COLUMNS, LONG_SHORT_FINAL_TEST_AREA
from engine.marketdata.open_interest import (
    OPEN_INTEREST_COLUMNS,
    OPEN_INTEREST_FINAL_TEST_AREA,
)
from engine.marketdata.storage import CANDLE_COLUMNS, FINAL_TEST_AREA
from engine.marketdata.timeframes import timeframe_milliseconds
from engine.research.fingerprint import (
    dataset_fingerprint,
    file_set_fingerprint,
    spec_dataset_symbols,
)
from engine.research.loader import (
    MONTH_FILE_PATTERN,
    SYMBOL_PATTERN,
    ResearchDataNotFoundError,
    load_research_candles,
    load_research_funding,
    load_research_long_short,
    load_research_open_interest,
)
from engine.research.validation.checks import (
    CheckResult,
    JudgedOutcome,
    RunFailure,
    ValidationThresholds,
    check_validation_period,
    format_percent,
    format_ratio,
    with_sampling_evidence,
)
from engine.research.validation.report import spec_name_slug
from engine.research.validation.shared_account import SharedAccountRun
from engine.research.validation.suite import (
    STANDARD_FEE_RATE,
    STANDARD_SLIPPAGE_FRACTION,
    SymbolSignals,
    shared_account_outcome,
    validation_random_seed,
)
from engine.strategyspec.interpreter import (
    BTC_SYMBOL,
    SpecEntrySignals,
    uses_btc_data,
    uses_funding_data,
    uses_long_short_data,
    uses_open_interest_data,
    warm_up_start_for,
    windowed_entry_signals,
)
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

FINAL_TEST: Final = "final_test"
FINAL_TEST_ARTIFACTS_SUBDIRECTORY: Final = "final-test"

Verdict = Literal["passed", "failed", "insufficient trades", "could not run"]
Clock = Callable[[], datetime]

logger = structlog.get_logger()


class FinalTestDataNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class SymbolFootprint:
    """What the final-test area holds for one symbol, from file names alone.

    has_funding, has_open_interest and has_long_short are None when the spec does not read
    that source.
    """

    symbol: str
    candle_months: tuple[str, ...]
    has_funding: bool | None
    has_open_interest: bool | None
    has_long_short: bool | None

    @property
    def would_be_excluded(self) -> bool:
        return (
            not self.candle_months
            or self.has_funding is False
            or self.has_open_interest is False
            or self.has_long_short is False
        )


@dataclass(frozen=True)
class FinalTestFootprint:
    """The dry run's view: spec symbols (plus BTC when the spec reads it) by directory listing."""

    spec: StrategySpec
    final_test_start: datetime
    symbols: tuple[SymbolFootprint, ...]

    @property
    def first_month(self) -> str | None:
        months = [month for symbol in self.symbols for month in symbol.candle_months]
        return min(months) if months else None

    @property
    def last_month(self) -> str | None:
        months = [month for symbol in self.symbols for month in symbol.candle_months]
        return max(months) if months else None


@dataclass(frozen=True)
class FinalTestReport:
    spec: StrategySpec
    final_test_start: datetime
    # Open time of the newest bar on the account; None when nothing ran.
    newest_bar: datetime | None
    verdict: Verdict
    check: CheckResult
    outcome: SharedAccountRun | RunFailure
    thresholds: ValidationThresholds
    random_seed: int
    research_fingerprint: str
    final_test_fingerprint: str
    started_at: datetime
    finished_at: datetime

    @property
    def passed(self) -> bool:
        return self.verdict == "passed"


def final_test_footprint(
    spec: StrategySpec, data_dir: Path, final_test_start: datetime
) -> FinalTestFootprint:
    """Lists file names and checks existence; opens no final-test file."""
    return FinalTestFootprint(
        spec=spec,
        final_test_start=final_test_start,
        symbols=tuple(
            SymbolFootprint(
                symbol=symbol,
                candle_months=tuple(
                    path.stem for path in _final_test_candle_paths(data_dir, symbol, spec.timeframe)
                ),
                has_funding=(
                    _final_test_funding_path(data_dir, symbol).exists()
                    if uses_funding_data(spec) and symbol in spec.symbols
                    else None
                ),
                has_open_interest=(
                    _final_test_open_interest_path(data_dir, symbol).exists()
                    if uses_open_interest_data(spec) and symbol in spec.symbols
                    else None
                ),
                has_long_short=(
                    _final_test_long_short_path(data_dir, symbol).exists()
                    if uses_long_short_data(spec) and symbol in spec.symbols
                    else None
                ),
            )
            for symbol in _footprint_symbols(spec)
        ),
    )


def load_final_test_candles(
    data_dir: Path, symbol: str, timeframe: str, start: datetime
) -> pd.DataFrame:
    """Final-test candles of one symbol/timeframe opening at or after start, oldest first."""
    month_paths = _final_test_candle_paths(data_dir, symbol, timeframe)
    if not month_paths:
        raise FinalTestDataNotFoundError(f"no final-test candles for {symbol} {timeframe}")
    candles = pd.concat([pd.read_parquet(path) for path in month_paths], ignore_index=True)
    if list(candles.columns) != CANDLE_COLUMNS:
        raise ValueError(f"unexpected candle columns: {list(candles.columns)}")
    candles = candles[candles["open_time"] >= milliseconds_from_datetime(start)]
    if candles.empty:
        raise FinalTestDataNotFoundError(
            f"no final-test candles for {symbol} {timeframe} from {start}"
        )
    return _strictly_increasing(candles.reset_index(drop=True), "open_time", symbol)


def load_final_test_funding(data_dir: Path, symbol: str, start: datetime) -> pd.DataFrame:
    """Final-test settlements from start on; a missing or empty file is no coverage."""
    path = _final_test_funding_path(data_dir, symbol)
    if not path.exists():
        raise FinalTestDataNotFoundError(f"no final-test funding for {symbol} at {path}")
    funding = pd.read_parquet(path)
    if list(funding.columns) != FUNDING_COLUMNS:
        raise ValueError(f"unexpected funding columns: {list(funding.columns)}")
    funding = funding[funding["funding_time"] >= milliseconds_from_datetime(start)]
    if funding.empty:
        raise FinalTestDataNotFoundError(f"no final-test funding settlements for {symbol}")
    return _strictly_increasing(funding.reset_index(drop=True), "funding_time", symbol)


def load_final_test_open_interest(data_dir: Path, symbol: str, start: datetime) -> pd.DataFrame:
    """Final-test open-interest rows from start on; a missing or empty file is no coverage."""
    path = _final_test_open_interest_path(data_dir, symbol)
    if not path.exists():
        raise FinalTestDataNotFoundError(f"no final-test open interest for {symbol} at {path}")
    open_interest = pd.read_parquet(path)
    if list(open_interest.columns) != OPEN_INTEREST_COLUMNS:
        raise ValueError(f"unexpected open interest columns: {list(open_interest.columns)}")
    open_interest = open_interest[
        open_interest["open_interest_time"] >= milliseconds_from_datetime(start)
    ]
    if open_interest.empty:
        raise FinalTestDataNotFoundError(f"no final-test open interest rows for {symbol}")
    return _strictly_increasing(open_interest.reset_index(drop=True), "open_interest_time", symbol)


def load_final_test_long_short(data_dir: Path, symbol: str, start: datetime) -> pd.DataFrame:
    """Final-test long/short rows from start on; a missing or empty file is no coverage."""
    path = _final_test_long_short_path(data_dir, symbol)
    if not path.exists():
        raise FinalTestDataNotFoundError(f"no final-test long/short ratios for {symbol} at {path}")
    long_short = pd.read_parquet(path)
    if list(long_short.columns) != LONG_SHORT_COLUMNS:
        raise ValueError(f"unexpected long/short columns: {list(long_short.columns)}")
    long_short = long_short[long_short["long_short_time"] >= milliseconds_from_datetime(start)]
    if long_short.empty:
        raise FinalTestDataNotFoundError(f"no final-test long/short rows for {symbol}")
    return _strictly_increasing(long_short.reset_index(drop=True), "long_short_time", symbol)


def final_test_entry_signals(
    spec: StrategySpec, symbol: str, data_dir: Path, final_test_start: datetime
) -> SpecEntrySignals:
    """Entry signals of one spec symbol on the final-test bars, warmed up on research data.

    The research bars before final_test_start (as many as the validation window's warm-up
    takes) are stitched in front of the final-test bars, the indicators run over the
    stitched series, and only bars from final_test_start on are returned. Funding, open
    interest and the long/short ratios are stitched the same way from their whole research
    history.
    """
    if symbol not in spec.symbols:
        raise ValueError(f"{symbol} is not among the symbols of strategy {spec.name!r}")
    warm_up_start = warm_up_start_for(spec, final_test_start)

    def stitched_candles(candle_symbol: str) -> pd.DataFrame:
        warm_up = load_research_candles(
            data_dir, candle_symbol, spec.timeframe, warm_up_start, final_test_start
        )
        exam = load_final_test_candles(data_dir, candle_symbol, spec.timeframe, final_test_start)
        return _stitch(warm_up, exam, "open_time", candle_symbol)

    candles = stitched_candles(symbol)
    btc_candles: pd.DataFrame | None = None
    if uses_btc_data(spec):
        btc_candles = candles if symbol == BTC_SYMBOL else stitched_candles(BTC_SYMBOL)
    funding: pd.DataFrame | None = None
    if uses_funding_data(spec):
        funding = _stitch(
            load_research_funding(data_dir, symbol, end=final_test_start),
            load_final_test_funding(data_dir, symbol, final_test_start),
            "funding_time",
            symbol,
        )
    open_interest: pd.DataFrame | None = None
    if uses_open_interest_data(spec):
        research_open_interest = load_research_open_interest(data_dir, symbol)
        open_interest = _stitch(
            research_open_interest[
                research_open_interest["open_interest_time"]
                < milliseconds_from_datetime(final_test_start)
            ],
            load_final_test_open_interest(data_dir, symbol, final_test_start),
            "open_interest_time",
            symbol,
        )
    long_short: pd.DataFrame | None = None
    if uses_long_short_data(spec):
        research_long_short = load_research_long_short(data_dir, symbol)
        long_short = _stitch(
            research_long_short[
                research_long_short["long_short_time"]
                < milliseconds_from_datetime(final_test_start)
            ],
            load_final_test_long_short(data_dir, symbol, final_test_start),
            "long_short_time",
            symbol,
        )
    return windowed_entry_signals(
        spec, candles, btc_candles, funding, open_interest, long_short, final_test_start
    )


def judge_final_test(
    outcome: JudgedOutcome,
    thresholds: ValidationThresholds,
    bootstrap_generator: np.random.Generator,
) -> tuple[Verdict, CheckResult]:
    """The validation-period criteria with the train check's sampling evidence alongside.

    Fewer closed trades than the validation minimum is its own verdict: the exam ran and
    is spent, but a sample that small says nothing either way.
    """
    check = replace(
        with_sampling_evidence(
            check_validation_period(outcome, thresholds), outcome, bootstrap_generator
        ),
        name=FINAL_TEST,
    )
    verdict: Verdict
    if isinstance(outcome, RunFailure):
        verdict = "could not run"
    elif outcome.after_costs.trade_count < thresholds.validation_minimum_trade_count:
        verdict = "insufficient trades"
    else:
        verdict = "passed" if check.passed else "failed"
    return verdict, check


def run_final_test(
    spec: StrategySpec,
    data_dir: Path,
    final_test_start: datetime,
    *,
    thresholds: ValidationThresholds | None = None,
    clock: Clock | None = None,
) -> FinalTestReport:
    """Spends the final test for this spec: reads the final-test area and judges the account."""
    thresholds = thresholds or ValidationThresholds()
    clock = clock or _utc_now
    started_at = clock()
    research_fingerprint = _research_fingerprint(spec, data_dir)
    final_test_fingerprint = _final_test_fingerprint(spec, data_dir)
    random_seed = validation_random_seed(
        research_fingerprint + final_test_fingerprint, f"{FINAL_TEST}:{spec.name}"
    )
    log = logger.bind(strategy=spec.name, symbols=list(spec.symbols), timeframe=spec.timeframe)
    log.warning(
        "final_test_touched",
        start=final_test_start.isoformat(),
        final_test_fingerprint=final_test_fingerprint,
        random_seed=random_seed,
    )

    def load(symbol: str) -> SpecEntrySignals | RunFailure:
        try:
            return final_test_entry_signals(spec, symbol, data_dir, final_test_start)
        except (ResearchDataNotFoundError, FinalTestDataNotFoundError) as error:
            log.warning("final_test_symbol_excluded", run_symbol=symbol, reason=str(error))
            return RunFailure(str(error))

    symbol_signals: list[SymbolSignals] = [(symbol, load(symbol)) for symbol in spec.symbols]
    outcome = shared_account_outcome(spec, symbol_signals)
    verdict, check = judge_final_test(
        outcome, thresholds, np.random.default_rng(np.random.SeedSequence(random_seed))
    )
    return FinalTestReport(
        spec=spec,
        final_test_start=final_test_start,
        newest_bar=_newest_bar(outcome),
        verdict=verdict,
        check=check,
        outcome=outcome,
        thresholds=thresholds,
        random_seed=random_seed,
        research_fingerprint=research_fingerprint,
        final_test_fingerprint=final_test_fingerprint,
        started_at=started_at,
        finished_at=clock(),
    )


def pass_criteria(thresholds: ValidationThresholds) -> dict[str, float | int | str]:
    return {
        "thresholds": thresholds.version,
        "minimum_profit_factor": thresholds.validation_minimum_profit_factor,
        "minimum_closed_trades": thresholds.validation_minimum_trade_count,
        "maximum_drawdown_fraction": thresholds.validation_maximum_drawdown_fraction,
    }


def render_final_test_report(report: FinalTestReport) -> str:
    spec = report.spec
    thresholds = report.thresholds
    newest_bar = "n/a" if report.newest_bar is None else report.newest_bar.isoformat()
    lines = [
        f"# Final test: {spec.name}",
        "",
        f"**{_verdict_headline(report.verdict)}**",
        "",
        "This exam is spent: under docs/final-test-protocol.md this strategy, and any"
        " parameter variation of it, never faces this final-test window again. Journal the"
        " result with these numbers whatever the verdict; promotion is a human decision.",
        "",
        f"- Symbols (one shared account, entries funded in this order):"
        f" {', '.join(spec.symbols)}; timeframe {spec.timeframe}",
        f"- Final-test range: {report.final_test_start.isoformat()} .. newest bar opening"
        f" {newest_bar}",
        f"- Pass criteria (pre-registered, thresholds {thresholds.version}): profit factor"
        f" ≥ {thresholds.validation_minimum_profit_factor:.2f},"
        f" ≥ {thresholds.validation_minimum_trade_count} closed trades, max drawdown"
        f" ≤ {format_percent(thresholds.validation_maximum_drawdown_fraction)}; after costs (fee"
        f" {STANDARD_FEE_RATE:.2%} per side, slippage {STANDARD_SLIPPAGE_FRACTION:.2%} per fill,"
        f" next-bar-open execution), equity fraction {spec.equity_fraction}",
        "- Warm-up: research bars before the cutoff, stitched in front of the final-test bars",
        f"- Random seed (bootstrap): {report.random_seed}",
        f"- Research data fingerprint (warm-up): {report.research_fingerprint}",
        f"- Final-test data fingerprint: {report.final_test_fingerprint}",
        f"- Started (UTC): {report.started_at.isoformat()}",
        f"- Finished (UTC): {report.finished_at.isoformat()}",
        "",
        "## Evidence",
        "",
        report.check.detail,
        "",
        *_symbol_table(report.outcome),
        "## Strategy spec",
        "",
        "```json",
        json.dumps(spec.model_dump(mode="json"), indent=2),
        "```",
        "",
        "## Thresholds used",
        "",
        "| Threshold | Value |",
        "|---|---:|",
        *[f"| {name} | {value} |" for name, value in asdict(thresholds).items()],
    ]
    return "\n".join(lines) + "\n"


def save_final_test_report(
    artifacts_dir: Path, report_markdown: str, spec_name: str, created_at: datetime
) -> Path:
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware UTC")
    directory = artifacts_dir / FINAL_TEST_ARTIFACTS_SUBDIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{created_at.strftime('%Y%m%dT%H%M%SZ')}-{spec_name_slug(spec_name)}.md"
    path.write_text(report_markdown)
    return path


def symbol_footprint_summary(footprint: FinalTestFootprint) -> Mapping[str, str]:
    """One line per footprint symbol for the dry run's log."""
    summary: dict[str, str] = {}
    for symbol in footprint.symbols:
        months = symbol.candle_months
        months_text = (
            f"{len(months)} months {months[0]}..{months[-1]}" if months else "no final-test candles"
        )
        sources = [
            f"{source} {'present' if present else 'MISSING'}"
            for source, present in (
                ("funding", symbol.has_funding),
                ("open interest", symbol.has_open_interest),
                ("long/short ratios", symbol.has_long_short),
            )
            if present is not None
        ]
        excluded = ["would be excluded"] if symbol.would_be_excluded else []
        summary[symbol.symbol] = "; ".join([months_text, *sources, *excluded])
    return summary


def _verdict_headline(verdict: Verdict) -> str:
    return {
        "passed": "PASSED — every pre-registered criterion met on the final-test range.",
        "failed": "FAILED — at least one pre-registered criterion not met.",
        "insufficient trades": "INSUFFICIENT TRADES — ran and spent, not passed: too few"
        " closed trades to judge.",
        "could not run": "COULD NOT RUN — no spec symbol has the data the exam needs.",
    }[verdict]


def _symbol_table(outcome: SharedAccountRun | RunFailure) -> list[str]:
    if isinstance(outcome, RunFailure):
        return []
    lines = [
        "## Per symbol",
        "",
        "| Symbol | Closed trades | Profit factor | Net PnL | Accepted entries | Skipped entries |",
        "|---|---:|---:|---:|---:|---:|",
        *[
            f"| {symbol} | {summary.trade_count} | {format_ratio(summary.profit_factor)}"
            f" | {summary.net_pnl:,.2f} | {summary.accepted_entry_count}"
            f" | {summary.skipped_entry_count} |"
            for symbol, summary in outcome.symbol_summaries.items()
        ],
        "",
    ]
    if outcome.missing_symbols:
        lines += [
            "Excluded (no final-test coverage for a source the spec reads):",
            "",
            *[f"- {symbol}: {reason}" for symbol, reason in outcome.missing_symbols.items()],
            "",
        ]
    return lines


def _footprint_symbols(spec: StrategySpec) -> list[str]:
    symbols = list(spec.symbols)
    if uses_btc_data(spec) and BTC_SYMBOL not in symbols:
        symbols.append(BTC_SYMBOL)
    return symbols


def _final_test_candle_paths(data_dir: Path, symbol: str, timeframe: str) -> list[Path]:
    _validate_symbol(symbol)
    timeframe_milliseconds(timeframe)
    paths = sorted((data_dir / FINAL_TEST_AREA / symbol / timeframe).glob("*.parquet"))
    for path in paths:
        if MONTH_FILE_PATTERN.fullmatch(path.stem) is None:
            raise ValueError(f"unexpected candle file name: {path}")
    return paths


def _final_test_funding_path(data_dir: Path, symbol: str) -> Path:
    _validate_symbol(symbol)
    return data_dir / FUNDING_FINAL_TEST_AREA / f"{symbol}.parquet"


def _final_test_open_interest_path(data_dir: Path, symbol: str) -> Path:
    _validate_symbol(symbol)
    return data_dir / OPEN_INTEREST_FINAL_TEST_AREA / f"{symbol}.parquet"


def _final_test_long_short_path(data_dir: Path, symbol: str) -> Path:
    _validate_symbol(symbol)
    return data_dir / LONG_SHORT_FINAL_TEST_AREA / f"{symbol}.parquet"


def _validate_symbol(symbol: str) -> None:
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError(f"invalid symbol: {symbol!r}")


def _research_fingerprint(spec: StrategySpec, data_dir: Path) -> str:
    return dataset_fingerprint(
        data_dir,
        spec_dataset_symbols(spec),
        spec.timeframe,
        spec.symbols if uses_funding_data(spec) else (),
        spec.symbols if uses_open_interest_data(spec) else (),
        spec.symbols if uses_long_short_data(spec) else (),
    )


def _final_test_fingerprint(spec: StrategySpec, data_dir: Path) -> str:
    keyed_paths: list[tuple[str, Path]] = [
        (path.relative_to(data_dir).as_posix(), path)
        for symbol in spec_dataset_symbols(spec)
        for path in _final_test_candle_paths(data_dir, symbol, spec.timeframe)
    ]
    source_paths: Iterable[Path] = [
        *(
            _final_test_funding_path(data_dir, symbol)
            for symbol in spec.symbols
            if uses_funding_data(spec)
        ),
        *(
            _final_test_open_interest_path(data_dir, symbol)
            for symbol in spec.symbols
            if uses_open_interest_data(spec)
        ),
        *(
            _final_test_long_short_path(data_dir, symbol)
            for symbol in spec.symbols
            if uses_long_short_data(spec)
        ),
    ]
    keyed_paths += [
        (path.relative_to(data_dir).as_posix(), path) for path in source_paths if path.exists()
    ]
    return file_set_fingerprint(keyed_paths)


def _stitch(
    warm_up: pd.DataFrame, exam: pd.DataFrame, time_column: str, symbol: str
) -> pd.DataFrame:
    return _strictly_increasing(pd.concat([warm_up, exam], ignore_index=True), time_column, symbol)


def _strictly_increasing(frame: pd.DataFrame, time_column: str, symbol: str) -> pd.DataFrame:
    times = frame[time_column]
    if not times.is_monotonic_increasing or times.duplicated().any():
        raise ValueError(f"{time_column} is not strictly increasing for {symbol}")
    return frame


def _newest_bar(outcome: SharedAccountRun | RunFailure) -> datetime | None:
    if isinstance(outcome, RunFailure) or outcome.equity_curve.empty:
        return None
    newest: datetime = pd.Timestamp(outcome.equity_curve.index[-1]).to_pydatetime()
    return newest


def _utc_now() -> datetime:
    return datetime.now(UTC)
