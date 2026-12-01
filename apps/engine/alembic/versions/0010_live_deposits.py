"""Live deposits (fix wave 2, third independent audit, 2026-11-10).

- live_deposits: one row per transfer onto (positive amount) or off (negative amount) the
  live exchange account, recorded by hand with `engine live deposit`. The live dashboard
  measures trading PnL as equity minus their sum, and the live account's peak equity is
  deposit-adjusted with them, so money moved in or out never reads as profit or drawdown.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_deposits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("amount", sa.Numeric(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint("amount <> 0", name=op.f("ck_live_deposits_amount_not_zero")),
    )


def downgrade() -> None:
    op.drop_table("live_deposits")
