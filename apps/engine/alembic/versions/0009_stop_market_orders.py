"""Stop-market protective stops (fix wave 1b, third independent audit, 2026-11-10).

- order type 'stop_loss': the protective stop is a Binance STOP_LOSS (stop-market) sell, so
  a gap through the stop sells at the market; 'stop_loss_limit' stays for the fallback
  where a symbol refuses the stop-market, and for the stops placed before this revision.

Downgrade fails (and changes nothing) while any order is a 'stop_loss', since that row
would violate the restored constraint.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
ORDER_TYPES_BEFORE = ("market", "stop_loss_limit", "oco", "limit")
ORDER_TYPES_AFTER = (*ORDER_TYPES_BEFORE, "stop_loss")


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def _set_order_types(order_types: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_orders_type_allowed"), "orders", type_="check")
    op.create_check_constraint(
        op.f("ck_orders_type_allowed"), "orders", _text_in("type", order_types)
    )


def upgrade() -> None:
    _set_order_types(ORDER_TYPES_AFTER)


def downgrade() -> None:
    _set_order_types(ORDER_TYPES_BEFORE)
