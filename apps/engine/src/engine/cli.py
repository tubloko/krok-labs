import argparse
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anthropic
import httpx
import structlog
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from engine.api.app import serve as serve_api
from engine.db.live import (
    LiveDepositError,
    LiveEnablementError,
    active_live_halts,
    clear_live_halts,
    disable_live_trading,
    enable_live_trading,
    live_deposits_total,
    live_enabled_strategy,
    open_live_position_ids,
    record_live_deposit,
    set_live_halt,
    unresolved_live_order_intent_ids,
)
from engine.db.models import STRATEGY_STATUSES
from engine.db.research import (
    HypothesisNotFoundError,
    StatusTransitionError,
    add_strategy,
    approve_hypothesis,
    create_hypothesis,
    default_success_criteria,
    find_hypothesis,
    funnel_summary,
    latest_strategy,
    list_hypotheses,
    research_runs_for_strategy,
    reviews_for_strategy,
)
from engine.db.session import create_database_engine, create_session_factory
from engine.db.shadow import (
    CLOSED_TRADES_FOR_REVIEW,
    ShadowEnrollmentError,
    eligible_shadow_hypotheses,
    enroll_shadow,
    observe_shadow,
    shadow_strategies,
    shadow_track_record_for,
)
from engine.db.status import (
    upsert_funding_status,
    upsert_long_short_status,
    upsert_market_data_status,
    upsert_open_interest_status,
)
from engine.db.strategies import (
    StrategyNotFoundError,
    find_strategy,
    list_strategies,
    set_strategy_status,
)
from engine.exchange.adapter import ExchangeAdapter, create_binance_adapter
from engine.marketdata.backfill import (
    MINUTE_TIMEFRAME,
    SymbolBackfillResult,
    backfill_symbol,
    backfill_universe,
)
from engine.marketdata.binance import create_client
from engine.marketdata.forward_metrics import COVERAGE_WINDOW_HOURS, forward_metrics_coverage
from engine.marketdata.funding import FundingCoverage, update_symbol_funding
from engine.marketdata.integrity import IntegrityReport, check_symbol
from engine.marketdata.metrics_archive import MetricsCoverage
from engine.marketdata.metrics_update import update_symbol_metrics
from engine.marketdata.timeframes import TIMEFRAME_MILLISECONDS
from engine.notify.telegram import telegram_notifier_from_settings
from engine.research.ai.budget import AiBudgetExceededError, monthly_ai_spend_usd
from engine.research.ai.client import (
    AiConfigurationError,
    AiResponseError,
    AnthropicStructuredCall,
    StructuredCall,
)
from engine.research.ai.generator import HypothesisGenerationError
from engine.research.ai.reviewer import ReviewResponseError
from engine.research.ai.service import generate_and_store, review_and_store
from engine.research.backtest import run_backtest
from engine.research.calibration import (
    DEFAULT_NULL_RUN_COUNT,
    DEFAULT_ORACLE_RUN_COUNT_PER_LEVEL,
    QUICK_NULL_RUN_COUNT,
    QUICK_ORACLE_RUN_COUNT_PER_LEVEL,
    load_calibration_candles,
    run_calibration,
    save_calibration_report,
)
from engine.research.final_test import (
    final_test_footprint,
    pass_criteria,
    render_final_test_report,
    run_final_test,
    save_final_test_report,
    symbol_footprint_summary,
)
from engine.research.fingerprint import (
    dataset_fingerprint,
    validation_dataset_symbols,
    validation_funding_symbols,
    validation_long_short_symbols,
    validation_open_interest_symbols,
)
from engine.research.learning_strategy import STRATEGY_NAME, mean_reversion_entries
from engine.research.loader import ResearchDataNotFoundError, load_research_candles
from engine.research.orchestrator import NothingToRunError, hypotheses_to_run, run_hypothesis
from engine.research.report import BacktestRunDescription, render_report, save_report
from engine.research.signals import single_position_signals
from engine.research.validation.checks import ValidationThresholds
from engine.research.validation.report import (
    render_validation_report,
    save_validation_report,
    spec_name_slug,
)
from engine.research.validation.suite import (
    production_signals_loader,
    validate_spec,
    validation_random_seed,
)
from engine.scanner.heartbeat import (
    DEFAULT_MAXIMUM_AGE,
    alert_scanner_heartbeat,
    check_scanner_heartbeat,
)
from engine.scanner.hotcandles import bootstrap_hot_candles
from engine.scanner.run import run_scan
from engine.scanner.schedule import start_scanner
from engine.settings import MarketConfig, Settings
from engine.strategyspec.spec import StrategySpec
from engine.trading.live import reconcile_live_order_intents
from engine.utc import datetime_from_milliseconds

ID_PREFIX_LENGTH = 8
AI_COMMANDS = frozenset({"propose", "review"})
RESEARCH_FUNNEL = (
    "Funnel: propose (AI hypothesis) -> run (validation suite) -> review (adversarial AI)"
    " -> approve (human). Every AI call is priced and counted against the monthly budget"
    " (KROK_AI_MONTHLY_BUDGET_USD)."
)

logger = structlog.get_logger()


def main(argv: Sequence[str] | None = None) -> None:
    _configure_logging()
    arguments = _build_parser().parse_args(argv)
    if arguments.command == "data-update":
        run_data_update(arguments.symbol, write_status_to_database=not arguments.no_db)
    elif arguments.command == "data-integrity":
        run_data_integrity(arguments.symbol)
    elif arguments.command == "backtest":
        run_learning_backtest(arguments)
    elif arguments.command == "research-validate":
        run_research_validate(arguments.spec_file)
    elif arguments.command == "research" and arguments.research_command == "calibrate":
        run_research_calibrate(arguments)
    elif arguments.command == "research" and arguments.research_command == "final-test":
        run_research_final_test(arguments.spec_file, confirm=arguments.confirm)
    elif arguments.command == "research":
        run_research_command(arguments)
    elif arguments.command == "strategy":
        run_strategy_command(arguments)
    elif arguments.command == "scanner":
        run_scanner_command(arguments)
    elif arguments.command == "shadow":
        run_shadow_command(arguments)
    elif arguments.command == "forward-metrics":
        run_forward_metrics_command(arguments)
    elif arguments.command == "live":
        run_live_command(arguments)
    elif arguments.command == "api":
        run_api_command(arguments)


def run_data_update(symbol: str | None, write_status_to_database: bool) -> None:
    settings = Settings()
    market_config = MarketConfig.load(settings.market_config_path)
    # Checked before downloading so an unreachable database fails in seconds,
    # not after an hour-long backfill.
    session_factory = (
        _connect_to_database(settings.database_url) if write_status_to_database else None
    )
    now = datetime.now(UTC)

    if symbol is None:
        results = backfill_universe(settings.data_dir, market_config, now)
    else:
        with create_client() as client:
            results = [backfill_symbol(client, settings.data_dir, symbol, market_config, now)]

    for result in results:
        report = check_symbol(settings.data_dir, result.symbol)
        _log_integrity_report(report)
        if session_factory is not None:
            _store_status(session_factory, report, result)

    # Runs after the candle stage has finished and recorded its status, and writes only
    # funding files, so a failure here can never leave candle data half-updated.
    funding_symbols = market_config.symbols if symbol is None else [symbol]
    failed_symbols = _update_funding(
        funding_symbols, settings.data_dir, market_config, now, session_factory
    )
    if failed_symbols:
        logger.error("funding_stage_failed", symbols=failed_symbols)
    # Last, and writing only open-interest and long/short files: neither earlier stage can
    # be harmed by it.
    failed_metrics_symbols = _update_metrics(
        funding_symbols, settings.data_dir, market_config, now, session_factory
    )
    if failed_metrics_symbols:
        logger.error("metrics_stage_failed", symbols=failed_metrics_symbols)
    if failed_symbols or failed_metrics_symbols:
        raise SystemExit(1)


def _update_funding(
    symbols: list[str],
    data_dir: Path,
    market_config: MarketConfig,
    now: datetime,
    session_factory: sessionmaker[Session] | None,
) -> list[str]:
    """Each symbol on its own: one failing perpetual does not stop the others."""
    logger.info("funding_stage_started", symbols=symbols)
    failed: list[str] = []
    with create_client() as client:
        for each_symbol in symbols:
            try:
                result = update_symbol_funding(
                    client, data_dir, each_symbol, market_config.final_test_cutoff, now
                )
            except (RuntimeError, ValueError, httpx.HTTPError, OSError) as error:
                logger.error(
                    "funding_update_failed",
                    symbol=each_symbol,
                    error=f"{type(error).__name__}: {error}",
                )
                failed.append(each_symbol)
                continue
            _log_funding_coverage(result.coverage)
            if session_factory is not None and result.coverage.settlement_count > 0:
                with session_factory.begin() as session:
                    upsert_funding_status(session, result.coverage)
    return failed


def _log_funding_coverage(coverage: FundingCoverage) -> None:
    if coverage.first_funding_milliseconds is None or coverage.last_funding_milliseconds is None:
        logger.warning("funding_no_data", symbol=coverage.symbol)
        return
    logger.info(
        "funding_coverage",
        symbol=coverage.symbol,
        settlement_count=coverage.settlement_count,
        first_funding=datetime_from_milliseconds(coverage.first_funding_milliseconds).isoformat(),
        last_funding=datetime_from_milliseconds(coverage.last_funding_milliseconds).isoformat(),
        gap_count=len(coverage.gaps),
        missing_settlements=sum(gap.missing_settlements for gap in coverage.gaps),
    )
    for gap in coverage.gaps:
        logger.warning(
            "funding_gap",
            symbol=coverage.symbol,
            start=datetime_from_milliseconds(gap.start_milliseconds).isoformat(),
            end=datetime_from_milliseconds(gap.end_milliseconds).isoformat(),
            missing_settlements=gap.missing_settlements,
        )


def _update_metrics(
    symbols: list[str],
    data_dir: Path,
    market_config: MarketConfig,
    now: datetime,
    session_factory: sessionmaker[Session] | None,
) -> list[str]:
    """Open interest and long/short ratios from one archive fetch per day, each symbol on its
    own like funding; an unpublished archive day is not a failure."""
    logger.info("metrics_stage_started", symbols=symbols)
    failed: list[str] = []
    with create_client() as client:
        for each_symbol in symbols:
            try:
                result = update_symbol_metrics(
                    client, data_dir, each_symbol, market_config.final_test_cutoff, now
                )
            except (RuntimeError, ValueError, httpx.HTTPError, OSError) as error:
                logger.error(
                    "metrics_update_failed",
                    symbol=each_symbol,
                    error=f"{type(error).__name__}: {error}",
                )
                failed.append(each_symbol)
                continue
            open_interest = result.open_interest.coverage
            long_short = result.long_short.coverage
            _log_metrics_coverage("open_interest", open_interest)
            _log_metrics_coverage("long_short", long_short)
            if session_factory is not None:
                with session_factory.begin() as session:
                    if open_interest.row_count > 0:
                        upsert_open_interest_status(session, open_interest)
                    if long_short.row_count > 0:
                        upsert_long_short_status(session, long_short)
    return failed


def _log_metrics_coverage(store_name: str, coverage: MetricsCoverage) -> None:
    if coverage.first_milliseconds is None or coverage.last_milliseconds is None:
        logger.warning(f"{store_name}_no_data", symbol=coverage.symbol)
        return
    logger.info(
        f"{store_name}_coverage",
        symbol=coverage.symbol,
        row_count=coverage.row_count,
        first_row=datetime_from_milliseconds(coverage.first_milliseconds).isoformat(),
        last_row=datetime_from_milliseconds(coverage.last_milliseconds).isoformat(),
        gap_count=len(coverage.gaps),
        missing_rows=sum(gap.missing_rows for gap in coverage.gaps),
    )


def run_data_integrity(symbol: str | None) -> None:
    settings = Settings()
    symbols = [symbol] if symbol else MarketConfig.load(settings.market_config_path).symbols
    for each_symbol in symbols:
        _log_integrity_report(check_symbol(settings.data_dir, each_symbol))


def run_learning_backtest(arguments: argparse.Namespace) -> None:
    settings = Settings()
    try:
        candles = load_research_candles(
            settings.data_dir, arguments.symbol, arguments.timeframe, arguments.start, arguments.end
        )
    except ResearchDataNotFoundError as error:
        logger.error("backtest_no_research_data", error=str(error), hint="run make data-update")
        raise SystemExit(1) from error
    drop_fraction = _fraction_from_percent(arguments.drop_percent)
    stop_loss_fraction = (
        None if arguments.stop_percent == 0 else _fraction_from_percent(arguments.stop_percent)
    )
    fee_rate = _fraction_from_percent(arguments.fee_percent)
    slippage_fraction = _fraction_from_percent(arguments.slippage_percent)

    signals = single_position_signals(
        mean_reversion_entries(candles, arguments.lookback, drop_fraction), arguments.hold
    )
    result = run_backtest(
        candles,
        signals.entries,
        signals.exits,
        arguments.timeframe,
        fee_rate,
        slippage_fraction,
        stop_loss_fraction,
        take_profit_fraction=None,
    )
    run = BacktestRunDescription(
        strategy_name=STRATEGY_NAME,
        strategy_parameters={
            "lookback_candles": arguments.lookback,
            "drop_fraction": drop_fraction,
            "hold_candles": arguments.hold,
        },
        symbol=arguments.symbol,
        timeframe=arguments.timeframe,
        fee_rate=fee_rate,
        slippage_fraction=slippage_fraction,
        stop_loss_fraction=stop_loss_fraction,
    )
    saved = save_report(
        settings.artifacts_dir,
        render_report(run, candles, result),
        result.equity_curve,
        arguments.symbol,
        arguments.timeframe,
        datetime.now(UTC),
    )
    metrics = result.after_costs
    logger.info(
        "backtest_saved",
        report=str(saved.report_path),
        equity_curve=str(saved.equity_curve_path),
        candle_count=len(candles),
        trade_count=metrics.trade_count,
        win_rate=metrics.win_rate,
        profit_factor=metrics.profit_factor,
        total_return_fraction=metrics.total_return_fraction,
        total_return_fraction_before_costs=result.total_return_fraction_before_costs,
        max_drawdown_fraction=metrics.max_drawdown_fraction,
    )
    if not result.has_trades:
        logger.warning("backtest_no_trades", symbol=arguments.symbol, timeframe=arguments.timeframe)


def run_research_validate(spec_file: Path) -> None:
    settings = Settings()
    spec = _load_spec_file(spec_file)
    market_config = MarketConfig.load(settings.market_config_path)
    fingerprint = dataset_fingerprint(
        settings.data_dir,
        validation_dataset_symbols(spec, market_config.symbols),
        spec.timeframe,
        validation_funding_symbols(spec, market_config.symbols),
        validation_open_interest_symbols(spec, market_config.symbols),
        validation_long_short_symbols(spec, market_config.symbols),
    )
    # A dry run has no strategy id; the spec name stands in for it in the seed.
    random_seed = validation_random_seed(fingerprint, spec.name)
    report = validate_spec(
        spec,
        production_signals_loader(settings.data_dir),
        market_config,
        settings.data_dir,
        random_seed=random_seed,
    )
    path = save_validation_report(
        settings.artifacts_dir, render_validation_report(report), spec.name, report.finished_at
    )
    logger.info(
        "validation_finished",
        strategy=spec.name,
        passed=report.passed,
        checks={
            check.name: ("pass" if check.passed else "fail" if check.ran else "not run")
            for check in report.checks
        },
        report=str(path),
    )


def run_research_calibrate(arguments: argparse.Namespace) -> None:
    """Funnel calibration on the research data: artifacts only, never the database."""
    settings = Settings()
    market_config = MarketConfig.load(settings.market_config_path)
    null_run_count, oracle_run_count_per_level = (
        (QUICK_NULL_RUN_COUNT, QUICK_ORACLE_RUN_COUNT_PER_LEVEL)
        if arguments.quick
        else (arguments.null_count, arguments.oracle_count)
    )
    report = run_calibration(
        load_calibration_candles(settings.data_dir, market_config),
        market_config,
        master_seed=arguments.master_seed,
        null_run_count=null_run_count,
        oracle_run_count_per_level=oracle_run_count_per_level,
    )
    directory = save_calibration_report(settings.artifacts_dir, report)
    null_runs = [run for run in report.runs if run.kind == "null"]
    oracle_runs = [run for run in report.runs if run.kind == "oracle"]
    logger.info(
        "calibration_finished",
        null_runs=len(null_runs),
        null_full_funnel_passes=sum(run.passed for run in null_runs),
        oracle_runs=len(oracle_runs),
        oracle_full_funnel_passes=sum(run.passed for run in oracle_runs),
        report=str(directory),
    )


def run_research_final_test(spec_file: Path, *, confirm: bool) -> None:
    """The one-shot final-test exam (docs/final-test-protocol.md); artifacts only, no database.

    Without confirm it only lists what the exam would read and opens no final-test file.
    """
    settings = Settings()
    spec = _load_spec_file(spec_file)
    market_config = MarketConfig.load(settings.market_config_path)
    final_test_start = datetime.combine(market_config.final_test_cutoff, time(), tzinfo=UTC)
    thresholds = ValidationThresholds()
    if not confirm:
        footprint = final_test_footprint(spec, settings.data_dir, final_test_start)
        logger.info(
            "final_test_dry_run",
            strategy=spec.name,
            symbols=list(spec.symbols),
            timeframe=spec.timeframe,
            final_test_start=final_test_start.isoformat(),
            final_test_months_on_disk=f"{footprint.first_month}..{footprint.last_month}",
            per_symbol=dict(symbol_footprint_summary(footprint)),
            pass_criteria=pass_criteria(thresholds),
            hint="nothing was read; rerun with --confirm to spend this strategy's one exam",
        )
        return
    existing_reports = sorted(
        Path(settings.artifacts_dir, "final-test").glob(f"*-{spec_name_slug(spec.name)}.md")
    )
    if existing_reports:
        logger.error(
            "final_test_already_spent",
            strategy=spec.name,
            existing_report=str(existing_reports[-1]),
            rule="docs/final-test-protocol.md rule 1: one shot per candidate, ever",
        )
        raise SystemExit(1)
    report = run_final_test(spec, settings.data_dir, final_test_start, thresholds=thresholds)
    path = save_final_test_report(
        settings.artifacts_dir, render_final_test_report(report), spec.name, report.finished_at
    )
    metrics = report.check.metrics
    logger.info(
        "final_test_finished",
        strategy=spec.name,
        verdict=report.verdict,
        trade_count=metrics.get("trade_count"),
        profit_factor=metrics.get("profit_factor"),
        max_drawdown_fraction=metrics.get("max_drawdown_fraction"),
        pf_ci_low=metrics.get("pf_ci_low"),
        pf_ci_high=metrics.get("pf_ci_high"),
        trade_t_stat=metrics.get("trade_t_stat"),
        excluded_symbols=metrics.get("missing_symbols"),
        newest_bar=None if report.newest_bar is None else report.newest_bar.isoformat(),
        random_seed=report.random_seed,
        report=str(path),
    )


def run_research_command(arguments: argparse.Namespace) -> None:
    settings = Settings()
    client_call = AnthropicStructuredCall(settings.anthropic_api_key)
    try:
        if arguments.research_command in AI_COMMANDS:
            client_call.ensure_configured()
        session_factory = _connect_to_database(settings.database_url)
        if arguments.research_command == "add":
            _research_add(session_factory, arguments)
        elif arguments.research_command == "run":
            _research_run(session_factory, settings, arguments.hypothesis)
        elif arguments.research_command == "propose":
            _research_propose(session_factory, settings, client_call, arguments.count)
        elif arguments.research_command == "review":
            _research_review(session_factory, settings, client_call, arguments.hypothesis)
        elif arguments.research_command == "status":
            _research_status(session_factory, settings, arguments.limit)
        elif arguments.research_command == "show":
            _research_show(session_factory, arguments.hypothesis)
        elif arguments.research_command == "approve":
            _research_approve(session_factory, arguments.hypothesis)
    except (HypothesisNotFoundError, StatusTransitionError, NothingToRunError) as error:
        logger.error(
            "research_command_failed", command=arguments.research_command, error=str(error)
        )
        raise SystemExit(1) from error
    except (
        AiConfigurationError,
        AiResponseError,
        HypothesisGenerationError,
        ReviewResponseError,
    ) as error:
        logger.error(
            "research_ai_failed",
            command=arguments.research_command,
            error=str(error),
            unrecorded_cost_usd=_unrecorded_cost(error),
        )
        raise SystemExit(1) from error
    except anthropic.APIError as error:
        logger.error("research_ai_api_error", command=arguments.research_command, error=str(error))
        raise SystemExit(1) from error


def run_strategy_command(arguments: argparse.Namespace) -> None:
    session_factory = _connect_to_database(Settings().database_url)
    try:
        if arguments.strategy_command == "list":
            _strategy_list(session_factory)
        elif arguments.strategy_command == "set-status":
            _strategy_set_status(session_factory, arguments)
    except (StrategyNotFoundError, StatusTransitionError) as error:
        logger.error(
            "strategy_command_failed", command=arguments.strategy_command, error=str(error)
        )
        raise SystemExit(1) from error


def run_scanner_command(arguments: argparse.Namespace) -> None:
    if arguments.scanner_command == "heartbeat-check":
        run_scanner_heartbeat_check(timedelta(minutes=arguments.max_age_minutes))
        return
    settings = Settings()
    market_config = MarketConfig.load(settings.market_config_path)
    session_factory = _connect_to_database(settings.database_url)
    if arguments.scanner_command == "bootstrap":
        with session_factory.begin() as session:
            rows = bootstrap_hot_candles(
                session,
                settings.data_dir,
                market_config.symbols,
                market_config.aggregated_timeframes,
                lookback_days=arguments.lookback_days,
                now=datetime.now(UTC),
            )
        logger.info("scanner_bootstrap_finished", rows_written=rows)
    elif arguments.scanner_command == "run-once":
        with create_client() as client:
            try:
                outcome = run_scan(
                    session_factory,
                    client,
                    market_config,
                    settings,
                    now=datetime.now(UTC),
                    exchange_adapter=_exchange_adapter_or_none(settings),
                )
            except Exception as error:
                # run_scan has recorded the failed run; the exit code is what is left to do.
                raise SystemExit(1) from error
        logger.info("scanner_run_once", **outcome.__dict__)
    elif arguments.scanner_command == "start":
        with create_client() as client:
            start_scanner(
                session_factory,
                client,
                market_config,
                settings,
                exchange_adapter=_exchange_adapter_or_none(settings),
            )


def run_scanner_heartbeat_check(maximum_age: timedelta) -> None:
    """Exit 1 (after the Telegram alert) when the scanner is silent, failing, or the
    database cannot even be read: an unreachable database is a dead scanner too."""
    settings = Settings()
    notifier = telegram_notifier_from_settings(settings)
    session_factory = create_session_factory(create_database_engine(settings.database_url))
    try:
        problem = check_scanner_heartbeat(
            session_factory, notifier, now=datetime.now(UTC), maximum_age=maximum_age
        )
    except SQLAlchemyError as error:
        reason = error.orig if isinstance(error, OperationalError) else error
        problem = f"the heartbeat check cannot read the database: {type(reason).__name__}"
        alert_scanner_heartbeat(notifier, problem)
    if problem is not None:
        raise SystemExit(1)


def _exchange_adapter_or_none(settings: Settings) -> ExchangeAdapter | None:
    """None without credentials: the scanner then halts live work instead of trading it."""
    if settings.binance_api_key is None or settings.binance_api_secret is None:
        return None
    return create_binance_adapter(settings)


def run_shadow_command(arguments: argparse.Namespace) -> None:
    session_factory = _connect_to_database(Settings().database_url)
    if arguments.shadow_command == "enroll":
        _shadow_enroll(session_factory)
    elif arguments.shadow_command == "observe":
        try:
            _shadow_observe(session_factory, arguments.strategy, arguments.reason)
        except (StrategyNotFoundError, ShadowEnrollmentError, StatusTransitionError) as error:
            logger.error("shadow_observe_refused", strategy=arguments.strategy, error=str(error))
            raise SystemExit(1) from error
    elif arguments.shadow_command == "status":
        _shadow_status(session_factory)


def run_live_command(arguments: argparse.Namespace) -> None:
    """Live enablement and the live halt; see engine.db.live for the one-strategy rule."""
    settings = Settings()
    session_factory = _connect_to_database(settings.database_url)
    now = datetime.now(UTC)
    try:
        if arguments.live_command == "enable":
            _live_enable(session_factory, arguments.strategy, settings)
        elif arguments.live_command == "disable":
            _live_disable(session_factory, arguments.strategy)
        elif arguments.live_command == "halt":
            _live_halt(session_factory, arguments.reason, now)
        elif arguments.live_command == "resume-after-halt":
            _live_resume(session_factory, arguments.note, now)
        elif arguments.live_command == "status":
            _live_status(session_factory, settings, now)
        elif arguments.live_command == "deposit":
            _live_deposit(session_factory, arguments.amount, arguments.note, now)
    except (StrategyNotFoundError, LiveEnablementError, LiveDepositError) as error:
        logger.error("live_command_failed", command=arguments.live_command, error=str(error))
        raise SystemExit(1) from error


def _live_enable(
    session_factory: sessionmaker[Session], strategy_reference: str, settings: Settings
) -> None:
    with session_factory.begin() as session:
        strategy = enable_live_trading(
            session, find_strategy(session, strategy_reference).id, actor="user"
        )
        strategy_id, name = strategy.id, strategy.name
    logger.warning(
        "strategy_live_enabled",
        strategy_id=str(strategy_id),
        name=name,
        binance_testnet=settings.binance_testnet,
        note="its new signals are live: a confirmed BUY sends a real order (risk.toml"
        " live_trading_enabled must be true for any to pass)",
    )


def _live_disable(session_factory: sessionmaker[Session], strategy_reference: str) -> None:
    with session_factory.begin() as session:
        strategy = disable_live_trading(
            session, find_strategy(session, strategy_reference).id, actor="user"
        )
        strategy_id = strategy.id
    logger.info(
        "strategy_live_disabled",
        strategy_id=str(strategy_id),
        note="open live positions stay managed by the scanner until they exit",
    )


def _live_halt(session_factory: sessionmaker[Session], reason: str, now: datetime) -> None:
    with session_factory.begin() as session:
        halt = set_live_halt(
            session, reason=reason, context={"stage": "manual"}, now=now, actor="user"
        )
        halt_id = halt.id
    logger.warning("live_halt_set", halt_id=str(halt_id), reason=reason)


def _live_resume(session_factory: sessionmaker[Session], note: str | None, now: datetime) -> None:
    with session_factory.begin() as session:
        cleared = [
            (halt.id, halt.reason)
            for halt in clear_live_halts(session, now=now, actor="user", note=note)
        ]
    if not cleared:
        logger.info("live_not_halted")
    for halt_id, reason in cleared:
        logger.warning("live_halt_cleared", halt_id=str(halt_id), reason=reason)


def _live_deposit(
    session_factory: sessionmaker[Session], amount: Decimal, note: str | None, now: datetime
) -> None:
    with session_factory.begin() as session:
        deposit = record_live_deposit(session, amount=amount, note=note, now=now, actor="user")
        deposit_id = deposit.id
        total = live_deposits_total(session)
    logger.info(
        "live_deposit_recorded",
        deposit_id=str(deposit_id),
        amount=str(amount),
        note=note,
        deposits_total=str(total),
    )


def _live_status(session_factory: sessionmaker[Session], settings: Settings, now: datetime) -> None:
    """Reconciles every unresolved order intent first when the exchange is configured, so a
    crash between a send and its recording shows up here, not only at the next pass."""
    adapter = _exchange_adapter_or_none(settings)
    if adapter is not None:
        with session_factory() as session:
            reconciliation = reconcile_live_order_intents(session, adapter, now=now, actor="user")
        logger.info(
            "live_intents_reconciled",
            resolved=reconciliation.intents_resolved,
            entries_reconciled=reconciliation.entries_reconciled,
        )
        for halt in reconciliation.halts:
            logger.error("live_halt_set", halt_id=str(halt.halt_id), reason=halt.reason)
    with session_factory.begin() as session:
        halts = [(halt.id, halt.created_at, halt.reason) for halt in active_live_halts(session)]
        strategy = live_enabled_strategy(session)
        enabled = None if strategy is None else (str(strategy.id)[:ID_PREFIX_LENGTH], strategy.name)
        open_position_count = len(open_live_position_ids(session))
        unresolved_intents = len(unresolved_live_order_intent_ids(session))
        deposits_total = live_deposits_total(session)
    logger.info(
        "live_status",
        halted=bool(halts),
        live_enabled_strategy=enabled,
        open_live_positions=open_position_count,
        unresolved_order_intents=unresolved_intents,
        deposits_total=None if deposits_total is None else str(deposits_total),
        binance_testnet=settings.binance_testnet,
        credentials_configured=settings.binance_api_key is not None
        and settings.binance_api_secret is not None,
    )
    for halt_id, created_at, reason in halts:
        logger.warning(
            "live_halt_in_force", halt_id=str(halt_id), since=created_at.isoformat(), reason=reason
        )


def run_forward_metrics_command(arguments: argparse.Namespace) -> None:
    settings = Settings()
    market_config = MarketConfig.load(settings.market_config_path)
    session_factory = _connect_to_database(settings.database_url)
    if arguments.forward_metrics_command == "status":
        with session_factory.begin() as session:
            coverage = forward_metrics_coverage(
                session, market_config.symbols, now=datetime.now(UTC)
            )
        for symbol_coverage in coverage:
            logger.info(
                "forward_metrics_coverage",
                symbol=symbol_coverage.symbol,
                rows=symbol_coverage.row_count,
                first_captured_at=_isoformat_or_none(symbol_coverage.first_captured_at),
                last_captured_at=_isoformat_or_none(symbol_coverage.last_captured_at),
                last_7_days_hours=f"{symbol_coverage.recent_hours_captured}/{COVERAGE_WINDOW_HOURS}",
                last_7_days_percent=str(symbol_coverage.recent_coverage_percent),
            )


def _isoformat_or_none(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def run_api_command(arguments: argparse.Namespace) -> None:
    settings = Settings()
    _connect_to_database(settings.database_url)
    if arguments.api_command == "serve":
        serve_api(settings, arguments.port or settings.engine_api_port)


def _strategy_list(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        rows = [
            (
                str(strategy.id)[:ID_PREFIX_LENGTH],
                strategy.name,
                strategy.status,
                strategy.spec.get("timeframe"),
                strategy.spec.get("symbols"),
            )
            for strategy in list_strategies(session)
        ]
    if not rows:
        logger.info("strategy_none", hint="add one with `engine research add`")
    for id_prefix, name, status, timeframe, symbols in rows:
        logger.info(
            "strategy", id=id_prefix, status=status, timeframe=timeframe, symbols=symbols, name=name
        )


def _strategy_set_status(
    session_factory: sessionmaker[Session], arguments: argparse.Namespace
) -> None:
    with session_factory.begin() as session:
        strategy = find_strategy(session, arguments.strategy)
        previous_status = strategy.status
        set_strategy_status(
            session, strategy.id, arguments.to, actor="user", paper_test=arguments.paper_test
        )
        strategy_id = strategy.id
    logger.info(
        "strategy_status_changed",
        strategy_id=str(strategy_id),
        previous_status=previous_status,
        status=arguments.to,
        paper_test=arguments.paper_test,
    )


def _shadow_enroll(session_factory: sessionmaker[Session]) -> None:
    """Idempotent: a hypothesis whose latest strategy is already shadow is skipped."""
    with session_factory.begin() as session:
        candidates = [
            (hypothesis.id, hypothesis.title) for hypothesis in eligible_shadow_hypotheses(session)
        ]
    enrolled = already_shadow = refused = 0
    for hypothesis_id, title in candidates:
        with session_factory.begin() as session:
            strategy = latest_strategy(session, hypothesis_id)
            if strategy is not None and strategy.status == "shadow":
                already_shadow += 1
                logger.info(
                    "shadow_already_enrolled", hypothesis_id=str(hypothesis_id), title=title
                )
                continue
            try:
                enrolled_strategy = enroll_shadow(session, hypothesis_id, actor="user")
            except (ShadowEnrollmentError, StatusTransitionError) as error:
                refused += 1
                logger.warning(
                    "shadow_enrollment_refused",
                    hypothesis_id=str(hypothesis_id),
                    title=title,
                    error=str(error),
                )
                continue
            strategy_id = enrolled_strategy.id
        enrolled += 1
        logger.info(
            "shadow_enrolled",
            hypothesis_id=str(hypothesis_id),
            strategy_id=str(strategy_id)[:ID_PREFIX_LENGTH],
            title=title,
        )
    logger.info(
        "shadow_enroll_finished",
        eligible=len(candidates),
        enrolled=enrolled,
        already_shadow=already_shadow,
        refused=refused,
    )


def _shadow_observe(
    session_factory: sessionmaker[Session], strategy_reference: str, reason: str
) -> None:
    with session_factory.begin() as session:
        strategy = find_strategy(session, strategy_reference)
        previous_status = strategy.status
        observe_shadow(session, strategy.id, reason=reason, actor="user", now=datetime.now(UTC))
        strategy_id, name = strategy.id, strategy.name
    logger.info(
        "shadow_observation_enrolled",
        strategy_id=str(strategy_id)[:ID_PREFIX_LENGTH],
        name=name,
        previous_status=previous_status,
        reason=reason,
        note="scanned in shadow from the next pass: no BUY button, no Telegram message; an"
        " observation makes no evidential claim",
    )


def _shadow_status(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        rows = [
            (strategy.id, strategy.name, shadow_track_record_for(session, strategy.id))
            for strategy in shadow_strategies(session)
        ]
    if not rows:
        logger.info(
            "shadow_none",
            hint="enroll validation-only failures with `engine shadow enroll`, or observe a"
            " strategy with `engine shadow observe`",
        )
    for strategy_id, name, record in rows:
        logger.info(
            "shadow_strategy",
            id=str(strategy_id)[:ID_PREFIX_LENGTH],
            name=name,
            closed_trades=record.closed_trade_count,
            wins=record.win_count,
            losses=record.loss_count,
            realized_pnl=str(record.realized_pnl_total),
            profit_factor=_profit_factor_text(record.profit_factor, record.win_count),
            open_positions=record.open_position_count,
            ready_for_review=record.ready_for_review,
        )
    logger.info(
        "shadow_status_finished",
        strategies=len(rows),
        ready_for_review=sum(1 for _, _, record in rows if record.ready_for_review),
        review_threshold_closed_trades=CLOSED_TRADES_FOR_REVIEW,
    )


def _profit_factor_text(profit_factor: Decimal | None, win_count: int) -> str | None:
    if profit_factor is not None:
        return str(profit_factor.quantize(Decimal("0.01")))
    return "inf" if win_count > 0 else None


def _unrecorded_cost(error: Exception) -> str | None:
    """Spend of a billed call that produced no row, so the monthly sum does not include it."""
    cost = getattr(error, "cost", None)
    return None if cost is None else str(cost.usd)


def _research_propose(
    session_factory: sessionmaker[Session],
    settings: Settings,
    client_call: StructuredCall,
    count: int,
) -> None:
    market_config = MarketConfig.load(settings.market_config_path)
    cap = settings.ai_monthly_budget_usd
    for number in range(1, count + 1):
        try:
            with session_factory.begin() as session:
                stored = generate_and_store(session, client_call, market_config, cap)
        except AiBudgetExceededError as error:
            logger.warning(
                "research_propose_stopped_budget",
                proposed=number - 1,
                requested=count,
                reason=str(error),
            )
            return
        logger.info(
            "hypothesis_proposed",
            number=number,
            hypothesis_id=str(stored.hypothesis_id),
            title=stored.title,
            cost_usd=str(stored.cost.usd),
            input_tokens=stored.cost.input_tokens,
            output_tokens=stored.cost.output_tokens,
            month_to_date_usd=str(stored.month_to_date_spend_usd),
            remaining_budget_usd=str(cap - stored.month_to_date_spend_usd),
        )


def _research_review(
    session_factory: sessionmaker[Session],
    settings: Settings,
    client_call: StructuredCall,
    hypothesis_reference: str | None,
) -> None:
    with session_factory.begin() as session:
        if hypothesis_reference is None:
            hypothesis_ids = [
                hypothesis.id for hypothesis in reversed(list_hypotheses(session, "validated"))
            ]
        else:
            hypothesis_ids = [find_hypothesis(session, hypothesis_reference).id]
    if not hypothesis_ids:
        logger.info("research_nothing_to_review", hint="validate one with `engine research run`")
        return
    cap = settings.ai_monthly_budget_usd
    for hypothesis_id in hypothesis_ids:
        try:
            with session_factory.begin() as session:
                strategy = latest_strategy(session, hypothesis_id)
                if strategy is None:
                    raise StatusTransitionError(f"hypothesis {hypothesis_id} has no strategy")
                stored = review_and_store(session, strategy, client_call, cap)
        except AiBudgetExceededError as error:
            logger.warning("research_review_stopped_budget", reason=str(error))
            return
        logger.info(
            "hypothesis_reviewed",
            hypothesis_id=str(stored.hypothesis_id),
            verdict=stored.verdict,
            status=stored.status,
            findings=stored.finding_count,
            cost_usd=str(stored.cost.usd),
            month_to_date_usd=str(stored.month_to_date_spend_usd),
            remaining_budget_usd=str(cap - stored.month_to_date_spend_usd),
        )


def _research_add(session_factory: sessionmaker[Session], arguments: argparse.Namespace) -> None:
    spec = _load_spec_file(arguments.spec_file)
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session,
            source="human",
            title=arguments.title,
            rationale=arguments.rationale,
            success_criteria=default_success_criteria(),
        )
        strategy = add_strategy(session, hypothesis.id, spec.name, spec)
        hypothesis_id, strategy_id, status = hypothesis.id, strategy.id, hypothesis.status
    logger.info(
        "hypothesis_added",
        hypothesis_id=str(hypothesis_id),
        strategy_id=str(strategy_id),
        status=status,
        title=arguments.title,
    )


def _research_run(
    session_factory: sessionmaker[Session], settings: Settings, hypothesis_reference: str | None
) -> None:
    market_config = MarketConfig.load(settings.market_config_path)
    hypothesis_ids = hypotheses_to_run(session_factory, hypothesis_reference)
    if not hypothesis_ids:
        logger.info("research_nothing_to_run", hint="add one with `engine research add`")
        return
    for hypothesis_id in hypothesis_ids:
        verdict = run_hypothesis(session_factory, settings, market_config, hypothesis_id)
        logger.info(
            "hypothesis_verdict",
            hypothesis_id=str(verdict.hypothesis_id),
            title=verdict.title,
            status=verdict.status,
            rejection_reason=verdict.rejection_reason,
            research_runs=verdict.research_run_count,
            report=str(verdict.report_path),
        )


def _research_status(
    session_factory: sessionmaker[Session], settings: Settings, limit: int
) -> None:
    with session_factory.begin() as session:
        funnel = funnel_summary(session)
        ai_spend = monthly_ai_spend_usd(session, datetime.now(UTC))
        recent = [
            (str(hypothesis.id)[:ID_PREFIX_LENGTH], hypothesis.title, hypothesis.status)
            for hypothesis in list_hypotheses(session, limit=limit)
        ]
    logger.info("research_funnel", total=sum(funnel.values()), counts=funnel)
    logger.info(
        "ai_budget",
        month_to_date_usd=str(ai_spend),
        monthly_cap_usd=str(settings.ai_monthly_budget_usd),
        remaining_usd=str(settings.ai_monthly_budget_usd - ai_spend),
    )
    for id_prefix, title, status in recent:
        logger.info("hypothesis", id=id_prefix, status=status, title=title)


def _research_show(session_factory: sessionmaker[Session], hypothesis_reference: str) -> None:
    with session_factory.begin() as session:
        hypothesis = find_hypothesis(session, hypothesis_reference)
        logger.info(
            "hypothesis",
            id=str(hypothesis.id),
            created_at=hypothesis.created_at.isoformat(),
            source=hypothesis.source,
            title=hypothesis.title,
            status=hypothesis.status,
            rejection_reason=hypothesis.rejection_reason,
            rationale=hypothesis.rationale,
            success_criteria=hypothesis.success_criteria,
            ai_model=hypothesis.ai_model,
            ai_cost_usd=str(hypothesis.ai_cost_usd),
        )
        strategy = latest_strategy(session, hypothesis.id)
        if strategy is None:
            logger.info("strategy_none")
            return
        logger.info(
            "strategy",
            id=str(strategy.id),
            name=strategy.name,
            status=strategy.status,
            spec_schema_version=strategy.spec_schema_version,
            spec=json.dumps(strategy.spec, sort_keys=True),
        )
        for run in research_runs_for_strategy(session, strategy.id):
            logger.info(
                "research_run",
                kind=run.kind,
                data_split=run.data_split,
                passed=run.passed,
                metrics=run.metrics,
                dataset_fingerprint=run.dataset_fingerprint,
                artifacts_path=run.artifacts_path,
            )
        for review in reviews_for_strategy(session, strategy.id):
            logger.info(
                "review",
                verdict=review.verdict,
                findings=review.findings,
                ai_model=review.ai_model,
                ai_cost_usd=str(review.ai_cost_usd),
            )


def _research_approve(session_factory: sessionmaker[Session], hypothesis_reference: str) -> None:
    with session_factory.begin() as session:
        hypothesis = find_hypothesis(session, hypothesis_reference)
        if hypothesis.status != "reviewed":
            raise StatusTransitionError(
                f"approve is only valid from 'reviewed', but hypothesis {hypothesis.id} is"
                f" {hypothesis.status!r}; a 'validated' hypothesis reaches 'reviewed' through"
                " `engine research review`."
            )
        approve_hypothesis(session, hypothesis.id)
    logger.info("hypothesis_approved", hypothesis_id=str(hypothesis.id))


def _load_spec_file(spec_file: Path) -> StrategySpec:
    try:
        return StrategySpec.model_validate_json(spec_file.read_text())
    except OSError as error:
        logger.error("spec_file_unreadable", path=str(spec_file), error=str(error))
        raise SystemExit(1) from error
    except ValidationError as error:
        logger.error(
            "spec_invalid",
            path=str(spec_file),
            error_count=error.error_count(),
            errors=[
                f"{'.'.join(str(part) for part in detail['loc']) or '<root>'}: {detail['msg']}"
                for detail in error.errors()
            ],
        )
        raise SystemExit(1) from error


def _fraction_from_percent(percent: float) -> float:
    # Through Decimal so 0.1% becomes exactly 0.001 rather than 0.0010000000000000002.
    return float(Decimal(str(percent)) / 100)


def _utc_date(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from error


def _non_zero_decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"expected a decimal amount, got {text!r}") from error
    if not value.is_finite() or value == 0:
        raise argparse.ArgumentTypeError(f"expected a non-zero amount, got {text!r}")
    return value


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {text!r}")
    return value


def _connect_to_database(database_url: str) -> sessionmaker[Session]:
    database_engine = create_database_engine(database_url)
    try:
        with database_engine.connect():
            pass
    except OperationalError as error:
        logger.error(
            "database_unreachable",
            error=str(error.orig),
            hint="start Postgres (make db-up, make migrate) or rerun with --no-db",
        )
        raise SystemExit(1) from error
    return create_session_factory(database_engine)


def _store_status(
    session_factory: sessionmaker[Session],
    report: IntegrityReport,
    result: SymbolBackfillResult,
) -> None:
    with session_factory.begin() as session:
        upsert_market_data_status(
            session,
            report,
            listed_at=datetime_from_milliseconds(result.listed_milliseconds),
            timeframe=MINUTE_TIMEFRAME,
        )


def _log_integrity_report(report: IntegrityReport) -> None:
    if report.first_open_milliseconds is None or report.last_open_milliseconds is None:
        logger.warning("integrity_no_data", symbol=report.symbol)
        return
    logger.info(
        "integrity_report",
        symbol=report.symbol,
        candle_count=report.candle_count,
        first_open=datetime_from_milliseconds(report.first_open_milliseconds).isoformat(),
        last_open=datetime_from_milliseconds(report.last_open_milliseconds).isoformat(),
        gap_count=len(report.gaps),
        missing_candles=sum(gap.missing_candles for gap in report.gaps),
    )
    for gap in report.gaps:
        logger.warning(
            "integrity_gap",
            symbol=report.symbol,
            start=datetime_from_milliseconds(gap.start_milliseconds).isoformat(),
            end=datetime_from_milliseconds(gap.end_milliseconds).isoformat(),
            missing_candles=gap.missing_candles,
        )


def _configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="engine")
    commands = parser.add_subparsers(dest="command", required=True)

    data_update = commands.add_parser(
        "data-update",
        help=(
            "download or extend candle, funding, open-interest and long/short history,"
            " then check integrity"
        ),
    )
    data_update.add_argument("--symbol", type=str.upper, help="one symbol instead of the universe")
    data_update.add_argument(
        "--no-db",
        action="store_true",
        help="skip writing market_data_status (for machines without Postgres)",
    )

    data_integrity = commands.add_parser(
        "data-integrity", help="report stored candle coverage and gaps (read-only)"
    )
    data_integrity.add_argument(
        "--symbol", type=str.upper, help="one symbol instead of the universe"
    )

    backtest = commands.add_parser(
        "backtest",
        help="backtest the learning mean-reversion strategy on research data, save a report",
    )
    backtest.add_argument("--symbol", type=str.upper, default="BTCUSDT")
    backtest.add_argument("--timeframe", choices=list(TIMEFRAME_MILLISECONDS), default="4h")
    backtest.add_argument(
        "--lookback", type=int, default=6, help="candles back to measure the drop over"
    )
    backtest.add_argument(
        "--drop-percent", type=float, default=5.0, help="minimum drop over the lookback to enter"
    )
    backtest.add_argument("--hold", type=int, default=12, help="candles from signal to exit signal")
    backtest.add_argument(
        "--stop-percent", type=float, default=3.0, help="stop loss below entry fill; 0 disables"
    )
    backtest.add_argument("--fee-percent", type=float, default=0.1, help="fee per side")
    backtest.add_argument("--slippage-percent", type=float, default=0.05, help="per fill")
    backtest.add_argument("--start", type=_utc_date, help="first UTC day included (YYYY-MM-DD)")
    backtest.add_argument("--end", type=_utc_date, help="UTC day excluded (YYYY-MM-DD)")

    research_validate = commands.add_parser(
        "research-validate",
        help="run the validation suite on a strategy spec JSON file, save a report",
    )
    research_validate.add_argument(
        "--spec-file", type=Path, required=True, help="path to a StrategySpec JSON file"
    )

    research = commands.add_parser(
        "research",
        help="research pipeline on Postgres: hypotheses, validation runs, verdicts",
        epilog=RESEARCH_FUNNEL,
    )
    research_commands = research.add_subparsers(dest="research_command", required=True)
    research_add = research_commands.add_parser(
        "add", help="record a human hypothesis with its strategy spec (status 'specced')"
    )
    research_add.add_argument("--spec-file", type=Path, required=True)
    research_add.add_argument("--title", required=True)
    research_add.add_argument(
        "--rationale", required=True, help="the behavioral or market reason it should work"
    )
    research_propose = research_commands.add_parser(
        "propose",
        help="ask the AI generator for new hypotheses (status 'specced'), one call each",
        epilog=RESEARCH_FUNNEL,
    )
    research_propose.add_argument(
        "--count", type=_positive_int, default=1, help="hypotheses to generate in sequence"
    )
    research_run = research_commands.add_parser(
        "run",
        help="validate every 'specced' hypothesis (or one) and record the verdicts",
        epilog=RESEARCH_FUNNEL,
    )
    research_run.add_argument(
        "--hypothesis", help="id or unique id prefix; also resumes one stuck in 'testing'"
    )
    research_review = research_commands.add_parser(
        "review",
        help="adversarial AI review of every 'validated' hypothesis (or one)",
        epilog=RESEARCH_FUNNEL,
    )
    research_review.add_argument("--hypothesis", help="id or unique id prefix")
    research_status = research_commands.add_parser(
        "status",
        help="hypothesis count per status, the most recent hypotheses, month-to-date AI spend",
        epilog=RESEARCH_FUNNEL,
    )
    research_status.add_argument("--limit", type=int, default=20)
    research_show = research_commands.add_parser(
        "show", help="one hypothesis with its strategy, research runs and reviews"
    )
    research_show.add_argument("--hypothesis", required=True, help="id or unique id prefix")
    research_approve = research_commands.add_parser(
        "approve", help="human approval of a reviewed hypothesis", epilog=RESEARCH_FUNNEL
    )
    research_approve.add_argument("--hypothesis", required=True, help="id or unique id prefix")
    research_calibrate = research_commands.add_parser(
        "calibrate",
        help="measure the validation funnel on synthetic strategies: false-positive rate of"
        " random entries, power on planted edges (artifacts only, no database)",
    )
    research_calibrate.add_argument(
        "--null-count", type=_positive_int, default=DEFAULT_NULL_RUN_COUNT, help="null runs"
    )
    research_calibrate.add_argument(
        "--oracle-count",
        type=_positive_int,
        default=DEFAULT_ORACLE_RUN_COUNT_PER_LEVEL,
        help="oracle runs per planted edge level",
    )
    research_calibrate.add_argument(
        "--master-seed", type=int, required=True, help="every run's seed derives from it"
    )
    research_calibrate.add_argument(
        "--quick",
        action="store_true",
        help=f"smoke test: {QUICK_NULL_RUN_COUNT} null runs and"
        f" {QUICK_ORACLE_RUN_COUNT_PER_LEVEL} oracle runs per level",
    )
    research_final_test = research_commands.add_parser(
        "final-test",
        help="the one-shot final-test exam of a strategy spec (docs/final-test-protocol.md);"
        " a dry run unless --confirm (artifacts only, no database)",
    )
    research_final_test.add_argument(
        "--spec-file", type=Path, required=True, help="path to a StrategySpec JSON file"
    )
    research_final_test.add_argument(
        "--confirm",
        action="store_true",
        help="read the final-test data and spend this strategy's one exam; without it only"
        " the footprint is listed",
    )

    strategy = commands.add_parser("strategy", help="list strategies and change their status")
    strategy_commands = strategy.add_subparsers(dest="strategy_command", required=True)
    strategy_commands.add_parser("list", help="every strategy: id prefix, status, timeframe")
    strategy_set_status = strategy_commands.add_parser(
        "set-status",
        help="move a strategy along candidate -> approved -> live <-> paused -> retired",
    )
    strategy_set_status.add_argument("--strategy", required=True, help="id or unique id prefix")
    strategy_set_status.add_argument("--to", required=True, choices=list(STRATEGY_STATUSES))
    strategy_set_status.add_argument(
        "--paper-test",
        action="store_true",
        help="allow candidate -> live without validation and review, to verify paper plumbing",
    )

    scanner = commands.add_parser(
        "scanner", help="live paper scanner: hot candles, signals, paper position exits"
    )
    scanner_commands = scanner.add_subparsers(dest="scanner_command", required=True)
    scanner_bootstrap = scanner_commands.add_parser(
        "bootstrap", help="seed hot_candles for the universe from the parquet archive"
    )
    scanner_bootstrap.add_argument("--lookback-days", type=_positive_int, default=120)
    scanner_commands.add_parser("run-once", help="one scanner pass; exit 1 when it fails")
    scanner_commands.add_parser(
        "start", help="run a pass at minute 1 of every UTC hour and prune daily, until stopped"
    )
    scanner_heartbeat = scanner_commands.add_parser(
        "heartbeat-check",
        help="dead-man check, run by cron outside the scanner: exit 1 and alert Telegram when"
        " the newest pass is too old or failed",
    )
    scanner_heartbeat.add_argument(
        "--max-age-minutes",
        type=_positive_int,
        default=int(DEFAULT_MAXIMUM_AGE.total_seconds() // 60),
        help="oldest acceptable newest pass (default 90: the scanner passes hourly)",
    )

    shadow = commands.add_parser(
        "shadow",
        help="shadow paper track: simulated strategies whose every signal the scanner confirms"
        " (no BUY button, no Telegram)",
    )
    shadow_commands = shadow.add_subparsers(dest="shadow_command", required=True)
    shadow_commands.add_parser(
        "enroll",
        help="move every hypothesis that failed only its validation period into shadow",
    )
    shadow_observe = shadow_commands.add_parser(
        "observe",
        help="move one candidate or live strategy into shadow as an observation: a user"
        " decision, whatever its hypothesis's gates, that makes no evidential claim",
    )
    shadow_observe.add_argument("--strategy", required=True, help="id or unique id prefix")
    shadow_observe.add_argument(
        "--reason", required=True, help="why it is observed; recorded in the audit event"
    )
    shadow_commands.add_parser(
        "status",
        help=f"track record per shadow strategy; ready for review at {CLOSED_TRADES_FOR_REVIEW}"
        " closed trades",
    )

    forward_metrics = commands.add_parser(
        "forward-metrics",
        help="best-effort hourly log of open interest and order-book depth (scanner-driven)",
    )
    forward_metrics_commands = forward_metrics.add_subparsers(
        dest="forward_metrics_command", required=True
    )
    forward_metrics_commands.add_parser(
        "status", help="per symbol: rows, first/last capture, coverage of the last 7 days"
    )

    live = commands.add_parser(
        "live",
        help="real-money trading: live enablement (one strategy at a time) and the live halt",
    )
    live_commands = live.add_subparsers(dest="live_command", required=True)
    live_enable = live_commands.add_parser(
        "enable",
        help="make a scanned strategy's signals live (real orders on BUY); only one strategy"
        " may be live-enabled at a time",
    )
    live_enable.add_argument("--strategy", required=True, help="id or unique id prefix")
    live_disable = live_commands.add_parser(
        "disable", help="send the strategy's new signals back to paper"
    )
    live_disable.add_argument("--strategy", required=True, help="id or unique id prefix")
    live_halt = live_commands.add_parser(
        "halt", help="stop all live trading now, until resume-after-halt"
    )
    live_halt.add_argument("reason", help="why, recorded in the audit trail")
    live_resume = live_commands.add_parser(
        "resume-after-halt",
        help="clear the live halt after inspecting the exchange and the audit trail",
    )
    live_resume.add_argument("--note", help="what was inspected or fixed, for the audit trail")
    live_commands.add_parser(
        "status", help="halt state, the live-enabled strategy, open live positions"
    )
    live_deposit = live_commands.add_parser(
        "deposit",
        help="record money moved onto the live account (negative: a withdrawal) right after the"
        " transfer, so trading PnL and drawdown exclude it",
    )
    live_deposit.add_argument(
        "--amount", type=_non_zero_decimal, required=True, help="USDT; negative for a withdrawal"
    )
    live_deposit.add_argument("--note", help="what the transfer was, for the audit trail")

    api = commands.add_parser("api", help="the internal HTTP API the web app calls")
    api_commands = api.add_subparsers(dest="api_command", required=True)
    api_serve = api_commands.add_parser(
        "serve",
        help="serve the API on KROK_ENGINE_API_HOST, default 127.0.0.1 (no auth; never expose it)",
    )
    api_serve.add_argument(
        "--port", type=_positive_int, help="default: KROK_ENGINE_API_PORT (8777)"
    )
    return parser
