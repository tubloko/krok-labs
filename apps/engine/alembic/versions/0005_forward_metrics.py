"""Create forward_metrics: hourly open interest and order-book depth, logged forward only.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy, not an import from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
DEPTH_COLUMNS = (
    "bid_depth_05",
    "ask_depth_05",
    "bid_depth_1",
    "ask_depth_1",
    "bid_depth_2",
    "ask_depth_2",
)


def upgrade() -> None:
    op.create_table(
        "forward_metrics",
        sa.Column("symbol", sa.Text(), primary_key=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("open_interest", sa.Numeric(), nullable=True),
        sa.Column("mid_price", sa.Numeric(), nullable=False),
        sa.Column("spread_fraction", sa.Numeric(), nullable=False),
        *(sa.Column(column, sa.Numeric(), nullable=True) for column in DEPTH_COLUMNS),
    )


def downgrade() -> None:
    op.drop_table("forward_metrics")
