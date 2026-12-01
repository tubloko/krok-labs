import json
import re
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from engine.research.validation.checks import CheckResult, MetricValue, format_percent
from engine.research.validation.suite import (
    STANDARD_FEE_RATE,
    STANDARD_SLIPPAGE_FRACTION,
    ValidationReport,
)

VALIDATION_SUBDIRECTORY = "validation"


def render_validation_report(report: ValidationReport) -> str:
    spec = report.spec
    failed = [check.name for check in report.checks if not check.passed]
    verdict = (
        "**PASSED** — every check met its pre-registered threshold."
        if report.passed
        else f"**FAILED** — {len(failed)} of {len(report.checks)} checks did not pass: "
        + ", ".join(failed)
        + "."
    )
    train_start = "start of data" if report.train_start is None else _day(report.train_start)
    lines = [
        f"# Validation: {spec.name}",
        "",
        verdict,
        "",
        f"- Symbols (one shared account, entries funded in this order):"
        f" {', '.join(report.spec_symbols)}; timeframe {spec.timeframe}",
        f"- Train: {train_start} .. {_day(report.train_end)} (end exclusive)",
        f"- Validation: {_day(report.train_end)} .. {_day(report.validation_end)} (end exclusive)",
        f"- Thresholds: {report.thresholds.version}",
        f"- Random seed (bootstrap, null baseline): {report.random_seed}",
        f"- Started (UTC): {report.started_at.isoformat()}",
        f"- Finished (UTC): {report.finished_at.isoformat()}",
        "",
        "## Checks",
        "",
        "| # | Check | Result | Key numbers |",
        "|---:|---|---|---|",
        *[
            f"| {number} | {check.name} | {_result_label(check)} | {_key_numbers(check)} |"
            for number, check in enumerate(report.checks, start=1)
        ],
        "",
    ]
    for number, check in enumerate(report.checks, start=1):
        lines += [f"## {number}. {check.name} — {_result_label(check)}", "", check.detail, ""]
    lines += [
        "## Strategy spec",
        "",
        "```json",
        json.dumps(spec.model_dump(mode="json"), indent=2),
        "```",
        "",
        "## Thresholds used",
        "",
        "Pre-registered; all metrics after costs"
        f" (fee {STANDARD_FEE_RATE:.2%} per side, slippage {STANDARD_SLIPPAGE_FRACTION:.2%}"
        " per fill, next-bar-open execution).",
        "",
        "| Threshold | Value |",
        "|---|---:|",
        *[f"| {name} | {value} |" for name, value in asdict(report.thresholds).items()],
    ]
    return "\n".join(lines) + "\n"


def save_validation_report(
    artifacts_dir: Path, report_markdown: str, spec_name: str, created_at: datetime
) -> Path:
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware UTC")
    directory = artifacts_dir / VALIDATION_SUBDIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{created_at.strftime('%Y%m%dT%H%M%SZ')}-{spec_name_slug(spec_name)}.md"
    path.write_text(report_markdown)
    return path


def spec_name_slug(spec_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", spec_name.lower()).strip("-") or "strategy"


def _result_label(check: CheckResult) -> str:
    if not check.ran:
        return "not run"
    return "pass" if check.passed else "FAIL"


def _key_numbers(check: CheckResult) -> str:
    return ", ".join(f"{name} {_metric(name, value)}" for name, value in check.metrics.items())


def _metric(name: str, value: MetricValue) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, Mapping):
        return ", ".join(f"{key} {count}" for key, count in value.items()) or "none"
    if isinstance(value, float) and (name.endswith("_fraction") or name == "win_rate"):
        return format_percent(value)
    if isinstance(value, float):
        return "inf" if value == float("inf") else f"{value:.2f}"
    return str(value)


def _day(moment: datetime) -> str:
    return moment.date().isoformat()
