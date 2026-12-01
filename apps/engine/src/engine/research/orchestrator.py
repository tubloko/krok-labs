"""Takes hypotheses through the validation suite and records every run in Postgres.

Each hypothesis moves to 'testing' in its own committed transaction before the
suite runs, so an interrupted run stays visible as 'testing' and can be resumed
with `engine research run --hypothesis ID`. The verdict, research runs and
audit events are then written together in one transaction.
"""

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import structlog
from sqlalchemy.orm import Session, sessionmaker

from engine.db.research import (
    failed_check_names,
    find_hypothesis,
    latest_strategy,
    list_hypotheses,
    record_validation,
    set_hypothesis_status,
)
from engine.research.fingerprint import (
    dataset_fingerprint,
    validation_dataset_symbols,
    validation_funding_symbols,
    validation_long_short_symbols,
    validation_open_interest_symbols,
)
from engine.research.provenance import engine_versions
from engine.research.validation.checks import thresholds_from_success_criteria
from engine.research.validation.report import render_validation_report, save_validation_report
from engine.research.validation.suite import (
    ValidationReport,
    production_signals_loader,
    validate_spec,
    validation_random_seed,
)
from engine.settings import MarketConfig, Settings
from engine.strategyspec.spec import StrategySpec

RUNNABLE_STATUSES: Final = frozenset({"specced", "testing"})

logger = structlog.get_logger()


class NothingToRunError(LookupError):
    pass


class DatasetChangedDuringRunError(RuntimeError):
    pass


@dataclass(frozen=True)
class HypothesisVerdict:
    hypothesis_id: uuid.UUID
    title: str
    status: str
    rejection_reason: str | None
    report_path: Path
    research_run_count: int


def hypotheses_to_run(
    session_factory: sessionmaker[Session], hypothesis_reference: str | None
) -> list[uuid.UUID]:
    """All 'specced' hypotheses oldest first, or the one given (also when stuck in 'testing')."""
    with session_factory.begin() as session:
        if hypothesis_reference is None:
            return [hypothesis.id for hypothesis in reversed(list_hypotheses(session, "specced"))]
        hypothesis = find_hypothesis(session, hypothesis_reference)
        if hypothesis.status not in RUNNABLE_STATUSES:
            raise NothingToRunError(
                f"hypothesis {hypothesis.id} is {hypothesis.status!r}; only"
                f" {sorted(RUNNABLE_STATUSES)} hypotheses can be run"
            )
        return [hypothesis.id]


def run_hypothesis(
    session_factory: sessionmaker[Session],
    settings: Settings,
    market_config: MarketConfig,
    hypothesis_id: uuid.UUID,
) -> HypothesisVerdict:
    with session_factory.begin() as session:
        hypothesis = find_hypothesis(session, str(hypothesis_id))
        strategy = latest_strategy(session, hypothesis_id)
        if strategy is None:
            raise NothingToRunError(f"hypothesis {hypothesis_id} has no strategy")
        if hypothesis.status == "testing":
            logger.warning("research_resuming_interrupted_test", hypothesis_id=str(hypothesis_id))
        else:
            set_hypothesis_status(session, hypothesis_id, "testing")
        strategy_id = strategy.id
        title = hypothesis.title
        thresholds = thresholds_from_success_criteria(hypothesis.success_criteria)
        # Through JSON so the strict spec model accepts what jsonb returns.
        spec = StrategySpec.model_validate_json(json.dumps(strategy.spec))

    data_dir = settings.data_dir
    symbols = validation_dataset_symbols(spec, market_config.symbols)
    funding_symbols = validation_funding_symbols(spec, market_config.symbols)
    open_interest_symbols = validation_open_interest_symbols(spec, market_config.symbols)
    long_short_symbols = validation_long_short_symbols(spec, market_config.symbols)
    fingerprint_before = dataset_fingerprint(
        data_dir,
        symbols,
        spec.timeframe,
        funding_symbols,
        open_interest_symbols,
        long_short_symbols,
    )
    report = validate_spec(
        spec,
        production_signals_loader(data_dir),
        market_config,
        data_dir,
        random_seed=validation_random_seed(fingerprint_before, str(strategy_id)),
        thresholds=thresholds,
    )
    if (
        dataset_fingerprint(
            data_dir,
            symbols,
            spec.timeframe,
            funding_symbols,
            open_interest_symbols,
            long_short_symbols,
        )
        != fingerprint_before
    ):
        raise DatasetChangedDuringRunError(
            "candle, funding, open-interest or long/short files changed while the suite ran;"
            " rerun with"
            f" `engine research run --hypothesis {hypothesis_id}`"
        )
    report_path = save_validation_report(
        settings.artifacts_dir, render_validation_report(report), spec.name, report.finished_at
    )

    with session_factory.begin() as session:
        runs = record_validation(
            session,
            strategy_id,
            report,
            str(report_path),
            dataset_fingerprint=fingerprint_before,
            engine_versions=engine_versions(),
        )
        rejection_reason = None if report.passed else rejection_reason_from(report)
        hypothesis = set_hypothesis_status(
            session,
            hypothesis_id,
            "validated" if report.passed else "rejected",
            rejection_reason,
        )
        status = hypothesis.status
    return HypothesisVerdict(
        hypothesis_id=hypothesis_id,
        title=title,
        status=status,
        rejection_reason=rejection_reason,
        report_path=report_path,
        research_run_count=len(runs),
    )


def rejection_reason_from(report: ValidationReport) -> str:
    failed = [check.name for check in report.checks if check.ran and not check.passed]
    not_run = [check.name for check in report.checks if not check.ran]
    reason = "failed validation checks: " + ", ".join(failed or failed_check_names(report))
    if not_run:
        reason += "; not run: " + ", ".join(not_run)
    return reason
