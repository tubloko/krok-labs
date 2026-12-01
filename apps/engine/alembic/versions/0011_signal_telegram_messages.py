"""Telegram message status marking on signals.

- signals.telegram_message_id: the Telegram message that announced the signal; null when
  none was sent (shadow and missed signals, Telegram disabled or the send failed).
- signals.telegram_marked_outcome: the decided status already written into that message;
  null while the message still reads as a pending signal.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MARKED_OUTCOMES = (
    "confirmed",
    "skipped",
    "expired",
    "skipped_insufficient_cash",
    "rejected_by_risk",
)


def upgrade() -> None:
    op.add_column("signals", sa.Column("telegram_message_id", sa.BigInteger(), nullable=True))
    op.add_column("signals", sa.Column("telegram_marked_outcome", sa.Text(), nullable=True))
    allowed = ", ".join(repr(outcome) for outcome in MARKED_OUTCOMES)
    op.create_check_constraint(
        op.f("ck_signals_telegram_marked_outcome_allowed"),
        "signals",
        f"telegram_marked_outcome IN ({allowed})",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_signals_telegram_marked_outcome_allowed"), "signals")
    op.drop_column("signals", "telegram_marked_outcome")
    op.drop_column("signals", "telegram_message_id")
