"""Live order intents (fix wave 1a, third independent audit, 2026-11-10).

- live_order_intents: one row per live order we are about to send, committed BEFORE the
  exchange call, so a crash between the send and its recording leaves a trace that the
  next live pass reconciles by client order id (no waiting for a signal's expiry).
  Unresolved while resolved_at is null; outcome says how it was resolved.
- A partial index over the unresolved rows, which every live pass reads.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies, not imports from engine.db.models: a migration must keep meaning
# what it meant when it was written, even after the models change.
INTENT_KINDS = ("entry", "stop", "exit")
INTENT_OUTCOMES = ("recorded", "reconciled", "partially_filled", "failed")
UNRESOLVED_INDEX = "ix_live_order_intents_unresolved"


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


def upgrade() -> None:
    op.create_table(
        "live_order_intents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("client_order_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("signal_id", sa.Uuid(), sa.ForeignKey("signals.id"), nullable=True),
        sa.Column("position_id", sa.Uuid(), sa.ForeignKey("positions.id"), nullable=True),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("requested_quantity", sa.Numeric(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.UniqueConstraint("client_order_id", name=op.f("uq_live_order_intents_client_order_id")),
        sa.CheckConstraint(
            _text_in("kind", INTENT_KINDS), name=op.f("ck_live_order_intents_kind_allowed")
        ),
        sa.CheckConstraint(
            f"outcome IS NULL OR {_text_in('outcome', INTENT_OUTCOMES)}",
            name=op.f("ck_live_order_intents_outcome_allowed"),
        ),
        sa.CheckConstraint(
            "(resolved_at IS NULL) = (outcome IS NULL)",
            name=op.f("ck_live_order_intents_resolved_has_outcome"),
        ),
        sa.CheckConstraint(
            "kind <> 'entry' OR signal_id IS NOT NULL",
            name=op.f("ck_live_order_intents_entry_has_signal"),
        ),
        sa.CheckConstraint(
            "kind = 'entry' OR position_id IS NOT NULL",
            name=op.f("ck_live_order_intents_exit_and_stop_have_position"),
        ),
    )
    op.create_index(
        UNRESOLVED_INDEX,
        "live_order_intents",
        ["created_at"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(UNRESOLVED_INDEX, table_name="live_order_intents")
    op.drop_table("live_order_intents")
