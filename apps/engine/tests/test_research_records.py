"""Hypothesis lifecycle rules, check -> research_runs mapping, dataset fingerprint."""

import os
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from engine.db.models import HYPOTHESIS_STATUSES
from engine.db.research import (
    StatusTransitionError,
    check_status_transition,
    default_success_criteria,
    research_runs_from_report,
)
from engine.research.fingerprint import (
    dataset_fingerprint,
    validation_funding_symbols,
    validation_long_short_symbols,
    validation_open_interest_symbols,
)
from engine.research.validation.checks import (
    CROSS_ASSET,
    NULL_BASELINE,
    PARAMETER_NEIGHBORHOOD,
    PROFIT_CONCENTRATION,
    REGIME_SPLIT,
    TRAIN_BACKTEST,
    VALIDATION_PERIOD,
    WALK_FORWARD,
    CheckResult,
    ValidationThresholds,
    thresholds_from_success_criteria,
    validation_period_not_run,
)
from engine.research.validation.suite import ValidationReport
from engine.strategyspec.spec import StrategySpec

SPEC = StrategySpec.model_validate(
    {
        "name": "fake",
        "symbols": ["ETHUSDT"],
        "timeframe": "4h",
        "entry": {
            "all": [
                {
                    "block": "price_change",
                    "lookback_candles": 6,
                    "operator": "<=",
                    "threshold_fraction": -0.05,
                }
            ]
        },
        "stop_loss_fraction": 0.03,
        "max_hold_candles": 12,
        "equity_fraction": 1.0,
    }
)
TRAIN_START = datetime(2017, 8, 17, 4, tzinfo=UTC)
TRAIN_END = datetime(2024, 11, 1, tzinfo=UTC)
VALIDATION_END = datetime(2026, 5, 1, tzinfo=UTC)
ENGINE_VERSIONS = {"python": "3.12.0", "vectorbt": "1.2.0"}

ALLOWED = {
    ("proposed", "specced"),
    ("specced", "testing"),
    ("testing", "validated"),
    ("testing", "rejected"),
    ("validated", "reviewed"),
    ("validated", "rejected"),
    ("reviewed", "approved"),
    ("reviewed", "rejected"),
}


def fake_report(
    checks: list[CheckResult], thresholds: ValidationThresholds | None = None
) -> ValidationReport:
    return ValidationReport(
        spec=SPEC,
        spec_symbols=("ETHUSDT",),
        universe_symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        train_start=TRAIN_START,
        train_end=TRAIN_END,
        validation_end=VALIDATION_END,
        checks=tuple(checks),
        thresholds=thresholds or ValidationThresholds(),
        started_at=VALIDATION_END,
        finished_at=VALIDATION_END,
    )


def train_checks(*, all_pass: bool) -> list[CheckResult]:
    return [
        CheckResult(
            TRAIN_BACKTEST,
            all_pass,
            "",
            {"trade_count": 80, "profit_factor": float("inf"), "win_rate": 0.55},
        ),
        CheckResult(WALK_FORWARD, True, "", {"window_count": 7, "profitable_window_count": 5}),
        CheckResult(PARAMETER_NEIGHBORHOOD, True, "", {"worst_profit_factor": None}),
        CheckResult(CROSS_ASSET, True, "", {"profitable_symbol_count": 2}),
        CheckResult(REGIME_SPLIT, True, "", {"bull_trade_count": 30}),
    ]


@pytest.mark.parametrize("current", HYPOTHESIS_STATUSES)
@pytest.mark.parametrize("new", HYPOTHESIS_STATUSES)
def test_status_transition_matrix(current: str, new: str) -> None:
    if (current, new) in ALLOWED:
        check_status_transition(current, new, "reason")
    else:
        with pytest.raises(StatusTransitionError):
            check_status_transition(current, new, "reason")


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_rejection_needs_a_reason(reason: str | None) -> None:
    with pytest.raises(StatusTransitionError, match="rejection reason"):
        check_status_transition("testing", "rejected", reason)


def test_failed_train_maps_five_rows_and_skips_the_untouched_validation_period() -> None:
    checks = train_checks(all_pass=False)
    report = fake_report([*checks, validation_period_not_run([TRAIN_BACKTEST])])
    strategy_id = uuid.uuid4()

    runs = research_runs_from_report(
        report,
        strategy_id,
        artifacts_path="artifacts/validation/x.md",
        dataset_fingerprint="abc",
        engine_versions=ENGINE_VERSIONS,
    )

    assert [(run.kind, run.data_split, run.passed) for run in runs] == [
        ("backtest", "train", False),
        ("walk_forward", "train", True),
        ("parameter_sweep", "train", True),
        ("robustness", "train", True),
        ("robustness", "train", True),
    ]
    assert all(run.strategy_id == strategy_id for run in runs)
    assert all(run.dataset_fingerprint == "abc" for run in runs)
    assert all(run.engine_versions == ENGINE_VERSIONS for run in runs)
    train = runs[0]
    # jsonb cannot hold Infinity, so a profit factor with no losing trades is a string.
    assert train.metrics == {
        "check": TRAIN_BACKTEST,
        "thresholds_version": "v4",
        "required_minimum_trade_count": 40,
        "required_minimum_profit_factor": 1.05,
        "required_maximum_drawdown_fraction": 0.50,
        "trade_count": 80,
        "profit_factor": "inf",
        "win_rate": 0.55,
    }
    assert train.data_range == {
        "from": TRAIN_START.isoformat(),
        "to": TRAIN_END.isoformat(),
        "symbols": ["ETHUSDT"],
        "timeframe": "4h",
    }
    assert [run.metrics["check"] for run in runs[3:]] == [CROSS_ASSET, REGIME_SPLIT]
    assert runs[3].data_range["symbols"] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert runs[4].data_range["symbols"] == ["BTCUSDT", "ETHUSDT"]


def test_stored_criteria_tighten_train_thresholds_and_keep_the_rest_v1() -> None:
    defaults = ValidationThresholds()
    stricter = thresholds_from_success_criteria(
        {
            **default_success_criteria(),
            "train_minimum_trade_count": 80,
            "train_minimum_profit_factor": 1.5,
            "train_maximum_drawdown_fraction": 0.25,
        }
    )
    assert (
        stricter.train_minimum_trade_count,
        stricter.train_minimum_profit_factor,
        stricter.train_maximum_drawdown_fraction,
        stricter.version,
    ) == (80, 1.5, 0.25, "v4+hypothesis")
    assert stricter.validation_minimum_profit_factor == defaults.validation_minimum_profit_factor
    assert stricter.walk_forward_minimum_profitable_window_fraction == (
        defaults.walk_forward_minimum_profitable_window_fraction
    )
    # The generator's short names map to the same thresholds.
    assert thresholds_from_success_criteria({"min_trades": 80}).train_minimum_trade_count == 80


@pytest.mark.parametrize(
    "criteria",
    [
        {},
        default_success_criteria(),
        {"min_trades": 30, "min_profit_factor": 1.0, "max_drawdown": 0.6},
        {"train_minimum_trade_count": 10, "train_maximum_drawdown_fraction": 0.9},
    ],
)
def test_missing_or_looser_criteria_fall_back_to_v1(criteria: dict[str, object]) -> None:
    assert thresholds_from_success_criteria(criteria) == ValidationThresholds()


def test_tightened_thresholds_are_recorded_on_the_train_row() -> None:
    thresholds = thresholds_from_success_criteria({"min_trades": 90})
    report = fake_report(
        [*train_checks(all_pass=False), validation_period_not_run([TRAIN_BACKTEST])], thresholds
    )
    runs = research_runs_from_report(
        report,
        uuid.uuid4(),
        artifacts_path=None,
        dataset_fingerprint="abc",
        engine_versions=ENGINE_VERSIONS,
    )
    assert {run.metrics["thresholds_version"] for run in runs} == {"v4+hypothesis"}
    assert runs[0].metrics["required_minimum_trade_count"] == 90
    assert "required_minimum_trade_count" not in runs[1].metrics


def test_validation_period_that_ran_maps_to_a_validation_split_backtest() -> None:
    validation = CheckResult(VALIDATION_PERIOD, False, "", {"trade_count": 4})
    report = fake_report([*train_checks(all_pass=True), validation])

    runs = research_runs_from_report(
        report,
        uuid.uuid4(),
        artifacts_path=None,
        dataset_fingerprint="abc",
        engine_versions=ENGINE_VERSIONS,
    )

    assert len(runs) == 6
    assert (runs[-1].kind, runs[-1].data_split, runs[-1].passed) == (
        "backtest",
        "validation",
        False,
    )
    assert runs[-1].data_range["from"] == TRAIN_END.isoformat()
    assert runs[-1].data_range["to"] == VALIDATION_END.isoformat()


def test_unmapped_check_is_refused_rather_than_silently_dropped() -> None:
    report = fake_report([CheckResult("new_check", True, "")])
    with pytest.raises(ValueError, match="new_check"):
        research_runs_from_report(
            report,
            uuid.uuid4(),
            artifacts_path=None,
            dataset_fingerprint="abc",
            engine_versions=ENGINE_VERSIONS,
        )


def write_month(data_dir: Path, symbol: str, timeframe: str, month: str, content: bytes) -> Path:
    path = data_dir / "candles" / symbol / timeframe / f"{month}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_fingerprint_is_stable_and_changes_when_a_file_is_touched(tmp_path: Path) -> None:
    first = write_month(tmp_path, "BTCUSDT", "4h", "2024-01", b"one")
    write_month(tmp_path, "ETHUSDT", "4h", "2024-01", b"two")
    write_month(tmp_path, "ETHUSDT", "1h", "2024-01", b"other timeframe")
    write_month(tmp_path, "SOLUSDT", "4h", "2024-01", b"other symbol")
    symbols = ["ETHUSDT", "BTCUSDT"]

    fingerprint = dataset_fingerprint(tmp_path, symbols, "4h")

    assert len(fingerprint) == 16
    assert dataset_fingerprint(tmp_path, list(reversed(symbols)), "4h") == fingerprint
    write_month(tmp_path, "ETHUSDT", "1h", "2024-02", b"not read")
    write_month(tmp_path, "SOLUSDT", "4h", "2024-02", b"not read")
    assert dataset_fingerprint(tmp_path, symbols, "4h") == fingerprint

    modified = first.stat().st_mtime_ns + 1_000_000_000
    os.utime(first, ns=(modified, modified))
    assert dataset_fingerprint(tmp_path, symbols, "4h") != fingerprint


def test_fingerprint_changes_when_a_month_is_added(tmp_path: Path) -> None:
    write_month(tmp_path, "BTCUSDT", "4h", "2024-01", b"one")
    before = dataset_fingerprint(tmp_path, ["BTCUSDT"], "4h")
    write_month(tmp_path, "BTCUSDT", "4h", "2024-02", b"two")
    assert dataset_fingerprint(tmp_path, ["BTCUSDT"], "4h") != before


def test_fingerprint_covers_the_funding_files_of_funding_specs_only(tmp_path: Path) -> None:
    write_month(tmp_path, "ETHUSDT", "4h", "2024-01", b"candles")
    funding_file = tmp_path / "funding" / "ETHUSDT.parquet"
    funding_file.parent.mkdir(parents=True)
    funding_file.write_bytes(b"funding")
    final_test_funding = tmp_path / "final-test" / "funding" / "ETHUSDT.parquet"
    final_test_funding.parent.mkdir(parents=True)
    final_test_funding.write_bytes(b"never read by research")
    candles_only = dataset_fingerprint(tmp_path, ["ETHUSDT"], "4h")
    with_funding = dataset_fingerprint(tmp_path, ["ETHUSDT"], "4h", ["ETHUSDT"])
    assert with_funding != candles_only

    final_test_funding.write_bytes(b"rewritten")
    modified = funding_file.stat().st_mtime_ns + 1_000_000_000
    os.utime(funding_file, ns=(modified, modified))

    assert dataset_fingerprint(tmp_path, ["ETHUSDT"], "4h") == candles_only
    assert dataset_fingerprint(tmp_path, ["ETHUSDT"], "4h", ["ETHUSDT"]) != with_funding


def test_validation_reads_funding_of_every_backtested_symbol_only_for_funding_specs() -> None:
    def spec_with_entry(condition: dict[str, object]) -> StrategySpec:
        return StrategySpec.model_validate(
            {
                "name": "funding probe",
                "symbols": ["DOTUSDT"],
                "timeframe": "4h",
                "entry": {"all": [condition]},
                "stop_loss_fraction": 0.03,
                "max_hold_candles": 5,
                "equity_fraction": 1.0,
            }
        )

    funding = spec_with_entry(
        {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": 0.0}
    )
    plain = spec_with_entry(
        {"block": "candle_position", "operator": ">=", "threshold_fraction": 0.5}
    )

    assert validation_funding_symbols(funding, ["BTCUSDT", "ETHUSDT"]) == [
        "BTCUSDT",
        "DOTUSDT",
        "ETHUSDT",
    ]
    assert validation_funding_symbols(plain, ["BTCUSDT", "ETHUSDT"]) == []


def test_open_interest_specs_fingerprint_the_research_open_interest_of_every_symbol(
    tmp_path: Path,
) -> None:
    spec = StrategySpec.model_validate(
        {
            "name": "open interest probe",
            "symbols": ["DOTUSDT"],
            "timeframe": "4h",
            "entry": {
                "all": [
                    {
                        "block": "open_interest_ratio",
                        "window_candles": 30,
                        "operator": ">=",
                        "threshold_ratio": 1.2,
                    }
                ]
            },
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )
    write_month(tmp_path, "DOTUSDT", "4h", "2024-01", b"candles")
    open_interest_file = tmp_path / "open_interest" / "DOTUSDT.parquet"
    open_interest_file.parent.mkdir(parents=True)
    open_interest_file.write_bytes(b"open interest")
    final_test_file = tmp_path / "final-test" / "open_interest" / "DOTUSDT.parquet"
    final_test_file.parent.mkdir(parents=True)
    final_test_file.write_bytes(b"never read by research")
    open_interest_symbols = validation_open_interest_symbols(spec, ["BTCUSDT"])
    before = dataset_fingerprint(tmp_path, ["DOTUSDT"], "4h", (), open_interest_symbols)

    final_test_file.write_bytes(b"rewritten")
    assert dataset_fingerprint(tmp_path, ["DOTUSDT"], "4h", (), open_interest_symbols) == before
    open_interest_file.write_bytes(b"one more day")

    assert open_interest_symbols == ["BTCUSDT", "DOTUSDT"]
    assert validation_funding_symbols(spec, ["BTCUSDT"]) == []
    assert dataset_fingerprint(tmp_path, ["DOTUSDT"], "4h", (), open_interest_symbols) != before


def test_long_short_specs_fingerprint_the_research_long_short_file_of_every_symbol(
    tmp_path: Path,
) -> None:
    spec = StrategySpec.model_validate(
        {
            "name": "top traders long",
            "symbols": ["DOTUSDT"],
            "timeframe": "4h",
            "entry": {
                "all": [
                    {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 2.0}
                ]
            },
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 5,
            "equity_fraction": 1.0,
        }
    )
    write_month(tmp_path, "DOTUSDT", "4h", "2024-01", b"candles")
    open_interest_file = tmp_path / "open_interest" / "DOTUSDT.parquet"
    open_interest_file.parent.mkdir(parents=True)
    open_interest_file.write_bytes(b"open interest, not read by this spec")
    long_short_file = tmp_path / "long_short" / "DOTUSDT.parquet"
    long_short_file.parent.mkdir(parents=True)
    long_short_file.write_bytes(b"ratios")
    final_test_file = tmp_path / "final-test" / "long_short" / "DOTUSDT.parquet"
    final_test_file.parent.mkdir(parents=True)
    final_test_file.write_bytes(b"never read by research")
    long_short_symbols = validation_long_short_symbols(spec, ["BTCUSDT"])
    open_interest_symbols = validation_open_interest_symbols(spec, ["BTCUSDT"])

    def fingerprint() -> str:
        return dataset_fingerprint(
            tmp_path, ["DOTUSDT"], "4h", (), open_interest_symbols, long_short_symbols
        )

    before = fingerprint()
    final_test_file.write_bytes(b"rewritten")
    open_interest_file.write_bytes(b"open interest grew")
    assert fingerprint() == before
    long_short_file.write_bytes(b"one more day")

    assert long_short_symbols == ["BTCUSDT", "DOTUSDT"]
    assert open_interest_symbols == []
    assert fingerprint() != before
    assert dataset_fingerprint(tmp_path, ["DOTUSDT"], "4h") == dataset_fingerprint(
        tmp_path, ["DOTUSDT"], "4h", (), (), ()
    )


def test_rows_of_the_randomized_checks_carry_the_seed_and_the_others_none() -> None:
    checks = [
        *train_checks(all_pass=True),
        CheckResult(NULL_BASELINE, True, "", {"null_p95_pf": 1.2}),
        CheckResult(PROFIT_CONCENTRATION, True, "", {"year_2021_pf": 1.4}),
        validation_period_not_run([TRAIN_BACKTEST]),
    ]
    report = replace(fake_report(checks), random_seed=4_242)

    runs = research_runs_from_report(
        report,
        uuid.uuid4(),
        artifacts_path=None,
        dataset_fingerprint="abc",
        engine_versions=ENGINE_VERSIONS,
    )

    seeds = {run.metrics["check"]: run.random_seed for run in runs}
    assert seeds == {
        TRAIN_BACKTEST: 4_242,
        NULL_BASELINE: 4_242,
        PROFIT_CONCENTRATION: None,
        WALK_FORWARD: None,
        PARAMETER_NEIGHBORHOOD: None,
        CROSS_ASSET: None,
        REGIME_SPLIT: None,
    }
    null_row = next(run for run in runs if run.metrics["check"] == NULL_BASELINE)
    assert (null_row.kind, null_row.data_split) == ("robustness", "train")
