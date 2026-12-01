"""Allow the shadow paper track: mode 'shadow' on trading rows, status 'shadow' on strategies.

Downgrade restores the two-mode and five-status constraints; it fails (and changes
nothing) while any shadow row exists, since those rows would violate them. Retire shadow
strategies and delete their trading rows by hand first if a downgrade is ever needed.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
TRADING_MODES_BEFORE = ("paper", "live")
TRADING_MODES_AFTER = ("paper", "live", "shadow")
STRATEGY_STATUSES_BEFORE = ("candidate", "approved", "live", "paused", "retired")
STRATEGY_STATUSES_AFTER = ("candidate", "approved", "live", "paused", "retired", "shadow")
TABLES_WITH_MODE = ("signals", "orders", "positions", "account_snapshots")


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _replace_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, condition)


def _set_allowed_values(modes: tuple[str, ...], strategy_statuses: tuple[str, ...]) -> None:
    for table in TABLES_WITH_MODE:
        _replace_check(table, "mode_allowed", _text_in("mode", modes))
    _replace_check("strategies", "status_allowed", _text_in("status", strategy_statuses))


def upgrade() -> None:
    _set_allowed_values(TRADING_MODES_AFTER, STRATEGY_STATUSES_AFTER)


def downgrade() -> None:
    _set_allowed_values(TRADING_MODES_BEFORE, STRATEGY_STATUSES_BEFORE)
