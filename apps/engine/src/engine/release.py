"""Release provenance (fix wave 2): deploy/deploy.sh writes a RELEASE file into the tree it
ships, and the engine image carries it, so production can say which commit it runs.

The file is `key=value` lines:
    commit=<git rev-parse HEAD>
    dirty=true|false            (uncommitted changes were shipped on top of the commit)
    deployed_at=<ISO-8601 UTC>
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import structlog

logger = structlog.get_logger()


@dataclass(frozen=True)
class ReleaseRecord:
    commit: str
    dirty: bool
    deployed_at: datetime


def read_release_file(path: Path) -> ReleaseRecord | None:
    """None when the file is absent (development) or malformed; malformed is logged."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as error:
        logger.warning("release_file_unreadable", path=str(path), error=str(error))
        return None
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    try:
        commit = values["commit"].strip()
        dirty_text = values["dirty"].strip()
        deployed_at = datetime.fromisoformat(values["deployed_at"].strip())
    except (KeyError, ValueError) as error:
        logger.warning("release_file_malformed", path=str(path), error=str(error))
        return None
    if not commit or dirty_text not in ("true", "false") or deployed_at.tzinfo is None:
        logger.warning("release_file_malformed", path=str(path), error="invalid value")
        return None
    return ReleaseRecord(commit=commit, dirty=dirty_text == "true", deployed_at=deployed_at)
