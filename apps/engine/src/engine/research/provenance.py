"""Versions of everything that can change a research result, recorded with each run."""

import platform
import subprocess
from importlib.metadata import version
from pathlib import Path
from typing import Final

VERSIONED_PACKAGES: Final = ("engine", "vectorbt", "pandas", "numpy")


def engine_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {"python": platform.python_version()}
    versions.update({package: version(package) for package in VERSIONED_PACKAGES})
    versions["engine_commit"] = _source_commit()
    return versions


def _source_commit() -> str | None:
    """HEAD of the checkout this code runs from, suffixed -dirty with uncommitted changes."""
    source_directory = Path(__file__).resolve().parent
    try:
        commit = _git(source_directory, "rev-parse", "--short=12", "HEAD")
        dirty = bool(_git(source_directory, "status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.CalledProcessError):
        return None
    return f"{commit}-dirty" if dirty else commit


def _git(directory: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return completed.stdout.strip()
