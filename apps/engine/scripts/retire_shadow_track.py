"""Pauses the shadow paper track: every shadow strategy goes shadow -> retired.

Decided with the 2026-11-07 independent audit (docs/decisions.md): the track resumes only
as a pre-registered redesign. Each retirement is the regular audited strategy transition
(strategy_status_changed, actor 'user', with the reason in the payload), all in one
transaction. Idempotent: retired strategies are no longer shadow and are not selected
again. Open shadow positions keep their exits: the scanner manages open positions of
strategies it no longer scans.

Run from the repository root:
    uv run --project apps/engine python apps/engine/scripts/retire_shadow_track.py
"""

from typing import Final

import structlog

from engine.db.session import create_database_engine, create_session_factory
from engine.db.shadow import shadow_strategies
from engine.db.strategies import set_strategy_status
from engine.settings import Settings

logger = structlog.get_logger()

ACTOR: Final = "user"
RETIREMENT_REASON: Final = "audit: shadow track paused pending a pre-registered redesign"


def retire_shadow_track() -> None:
    settings = Settings()
    session_factory = create_session_factory(create_database_engine(settings.database_url))
    with session_factory.begin() as session:
        retired = [
            set_strategy_status(
                session, strategy.id, "retired", actor=ACTOR, reason=RETIREMENT_REASON
            )
            for strategy in shadow_strategies(session)
        ]
        retired_names = [strategy.name for strategy in retired]
        # Autoflush: the query already sees this run's retirements.
        remaining_shadow = len(shadow_strategies(session))
    logger.info(
        "shadow_track_retired",
        retired=len(retired_names),
        strategies=retired_names,
        remaining_shadow=remaining_shadow,
    )


if __name__ == "__main__":
    retire_shadow_track()
