import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Explicit constraint names so migrations and models agree without autogenerate guesswork.
NAMING_CONVENTION: Final = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class MarketDataStatus(Base):
    """What history is stored on disk for one (symbol, source timeframe).

    timeframe is "1m" for candles, "funding" for perpetual funding settlements,
    "open_interest" for the perpetual's 5-minute open interest or "long_short" for its
    5-minute long/short ratios.
    """

    __tablename__ = "market_data_status"

    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    timeframe: Mapped[str] = mapped_column(Text, primary_key=True)
    listed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Open time of the newest stored candle; null until anything is downloaded.
    downloaded_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [{"start": iso8601, "end": iso8601, "missing_candles": int}], end exclusive; funding
    # rows carry "missing_settlements" (8h-grid deviations) instead of "missing_candles",
    # open_interest and long_short rows "missing_rows" (holes in the 5-minute grid).
    gaps: Mapped[list[dict[str, str | int]]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


HYPOTHESIS_STATUSES: Final = (
    "proposed",
    "specced",
    "testing",
    "validated",
    "reviewed",
    "approved",
    "rejected",
)
STRATEGY_STATUSES: Final = ("candidate", "approved", "live", "paused", "retired", "shadow")
HYPOTHESIS_SOURCES: Final = ("ai", "human")
RESEARCH_RUN_KINDS: Final = (
    "backtest",
    "walk_forward",
    "parameter_sweep",
    "robustness",
    "final_test",
)
DATA_SPLITS: Final = ("train", "validation", "final_test")
REVIEW_VERDICTS: Final = ("pass", "fail")


def _text_in(column: str, allowed: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in allowed)})"


class Hypothesis(Base):
    """A research idea, kept forever including when rejected (multiple-testing record)."""

    __tablename__ = "hypotheses"
    __table_args__ = (
        CheckConstraint(_text_in("source", HYPOTHESIS_SOURCES), name="source_allowed"),
        CheckConstraint(_text_in("status", HYPOTHESIS_STATUSES), name="status_allowed"),
        CheckConstraint(
            "status <> 'rejected' OR rejection_reason IS NOT NULL",
            name="rejected_has_reason",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text)
    # Pre-registered before any backtest.
    success_criteria: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    ai_model: Mapped[str | None] = mapped_column(Text)
    ai_cost_usd: Mapped[Decimal] = mapped_column(Numeric, default=Decimal("0"), server_default="0")


class Strategy(Base):
    """A concrete spec for a hypothesis; immutable once a research run references it.

    live_enabled (CLI only, `engine live enable`) turns the strategy's signals into live
    ones, traded on the one real exchange account; at most one strategy at a time.
    """

    __tablename__ = "strategies"
    __table_args__ = (
        CheckConstraint(_text_in("status", STRATEGY_STATUSES), name="status_allowed"),
        Index(
            "uq_strategies_single_live_enabled",
            "live_enabled",
            unique=True,
            postgresql_where=text("live_enabled"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    hypothesis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hypotheses.id"), index=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("strategies.id"))
    name: Mapped[str] = mapped_column(Text)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    spec_schema_version: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    live_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (
        CheckConstraint(_text_in("kind", RESEARCH_RUN_KINDS), name="kind_allowed"),
        CheckConstraint(_text_in("data_split", DATA_SPLITS), name="data_split_allowed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    strategy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("strategies.id"), index=True)
    kind: Mapped[str] = mapped_column(Text)
    data_split: Mapped[str] = mapped_column(Text)
    # {"from": iso8601 | null, "to": iso8601, "symbols": [...], "timeframe": str}
    data_range: Mapped[dict[str, Any]] = mapped_column(JSONB)
    dataset_fingerprint: Mapped[str] = mapped_column(Text)
    # Null when the run involves no randomness.
    random_seed: Mapped[int | None] = mapped_column(BigInteger)
    engine_versions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    artifacts_path: Mapped[str | None] = mapped_column(Text)
    passed: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Review(Base):
    """Adversarial AI review of a validated strategy."""

    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint(_text_in("verdict", REVIEW_VERDICTS), name="verdict_allowed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    strategy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("strategies.id"), index=True)
    verdict: Mapped[str] = mapped_column(Text)
    findings: Mapped[dict[str, Any]] = mapped_column(JSONB)
    ai_model: Mapped[str] = mapped_column(Text)
    ai_cost_usd: Mapped[Decimal] = mapped_column(Numeric)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditEvent(Base):
    """Append-only; written in the same transaction as the change it describes."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_entity", "entity_type", "entity_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    actor: Mapped[str] = mapped_column(Text)
    entity_type: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    event_type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


# shadow: paper-only observation of a hypothesis that failed only its validation period;
# its signals are confirmed by the scanner, never by a human (docs/decisions.md).
TRADING_MODES: Final = ("paper", "live", "shadow")
# Modes that never reach the exchange: fills are simulated at the observed price.
SIMULATED_MODES: Final = ("paper", "shadow")
# skipped_insufficient_cash: the fill was attempted, and the strategy's paper account could
# not fund the commitment (docs/execution-contract.md, 4.1). rejected_by_risk: a live BUY
# the risk engine denied; its entry order is recorded with the verdict, nothing was sent.
SIGNAL_STATUSES: Final = (
    "pending",
    "confirmed",
    "skipped",
    "expired",
    "skipped_insufficient_cash",
    "rejected_by_risk",
)
SIGNAL_DECIDED_STATUSES: Final = tuple(status for status in SIGNAL_STATUSES if status != "pending")
ORDER_PURPOSES: Final = (
    "entry",
    "stop_loss",
    "take_profit",
    "exit_time",
    "exit_rule",
    "manual_exit",
)
# stop_loss: the protective stop-market (Binance STOP_LOSS); stop_loss_limit: its fallback
# where a symbol refuses the stop-market, and every stop placed before fix wave 1b.
ORDER_TYPES: Final = ("market", "stop_loss_limit", "oco", "limit", "stop_loss")
ORDER_SIDES: Final = ("buy", "sell")
ORDER_STATUSES: Final = (
    "pending_risk",
    "rejected_by_risk",
    "submitted",
    "partially_filled",
    "filled",
    "canceled",
    "failed",
)
POSITION_STATUSES: Final = ("opening", "open", "closing", "closed")
EXIT_REASONS: Final = ("stop", "take_profit", "time", "strategy_rule", "manual")
SCANNER_RUN_STATUSES: Final = ("ok", "failed")


def _mode_allowed() -> CheckConstraint:
    return CheckConstraint(_text_in("mode", TRADING_MODES), name="mode_allowed")


class HotCandle(Base):
    """Recent closed, aggregated candles for the live scanner and UI; history stays in parquet."""

    __tablename__ = "hot_candles"

    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    timeframe: Mapped[str] = mapped_column(Text, primary_key=True)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[Decimal] = mapped_column(Numeric)
    high: Mapped[Decimal] = mapped_column(Numeric)
    low: Mapped[Decimal] = mapped_column(Numeric)
    close: Mapped[Decimal] = mapped_column(Numeric)
    volume: Mapped[Decimal] = mapped_column(Numeric)


class ForwardMetric(Base):
    """Hourly open interest and spot order-book depth, logged forward only; holes are expected.

    Depth columns are the USDT value of resting orders within 0.5% / 1% / 2% of mid on one
    side; null when the fetched book did not reach that far, so the sum would be partial.
    """

    __tablename__ = "forward_metrics"

    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    # Floored to the UTC hour: a rerun within the same hour is a no-op.
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # USDT-M perpetual contracts outstanding, in base units; null when fapi was unreachable.
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric)
    mid_price: Mapped[Decimal] = mapped_column(Numeric)
    spread_fraction: Mapped[Decimal] = mapped_column(Numeric)
    bid_depth_05: Mapped[Decimal | None] = mapped_column(Numeric)
    ask_depth_05: Mapped[Decimal | None] = mapped_column(Numeric)
    bid_depth_1: Mapped[Decimal | None] = mapped_column(Numeric)
    ask_depth_1: Mapped[Decimal | None] = mapped_column(Numeric)
    bid_depth_2: Mapped[Decimal | None] = mapped_column(Numeric)
    ask_depth_2: Mapped[Decimal | None] = mapped_column(Numeric)


class Signal(Base):
    """One strategy trigger on a closed candle; kept forever whatever the user decided."""

    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint("strategy_id", "symbol", "signal_candle_open_time"),
        _mode_allowed(),
        CheckConstraint(_text_in("status", SIGNAL_STATUSES), name="status_allowed"),
        CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name="decided_unless_pending"
        ),
        CheckConstraint(
            _text_in("telegram_marked_outcome", SIGNAL_DECIDED_STATUSES),
            name="telegram_marked_outcome_allowed",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    strategy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("strategies.id"), index=True)
    mode: Mapped[str] = mapped_column(Text)
    symbol: Mapped[str] = mapped_column(Text)
    timeframe: Mapped[str] = mapped_column(Text)
    signal_candle_open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reference_price: Mapped[Decimal] = mapped_column(Numeric)
    proposed_quantity: Mapped[Decimal] = mapped_column(Numeric)
    proposed_notional: Mapped[Decimal] = mapped_column(Numeric)
    stop_price: Mapped[Decimal] = mapped_column(Numeric)
    take_profit_price: Mapped[Decimal | None] = mapped_column(Numeric)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Telegram message that announced the signal (engine.notify.signal_messages); null
    # when none was sent. telegram_marked_outcome is the decided status already written
    # into it, null while it still reads as pending.
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_marked_outcome: Mapped[str | None] = mapped_column(Text)


class Order(Base):
    """Every order we intend to send or simulate, including ones the risk engine rejected."""

    __tablename__ = "orders"
    __table_args__ = (
        _mode_allowed(),
        CheckConstraint(_text_in("purpose", ORDER_PURPOSES), name="purpose_allowed"),
        CheckConstraint(_text_in("type", ORDER_TYPES), name="type_allowed"),
        CheckConstraint(_text_in("side", ORDER_SIDES), name="side_allowed"),
        CheckConstraint(_text_in("status", ORDER_STATUSES), name="status_allowed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    signal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("signals.id"))
    position_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("positions.id"), index=True)
    mode: Mapped[str] = mapped_column(Text)
    exchange: Mapped[str] = mapped_column(Text)
    client_order_id: Mapped[str] = mapped_column(Text, unique=True)
    exchange_order_id: Mapped[str | None] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    side: Mapped[str] = mapped_column(Text)
    requested_quantity: Mapped[Decimal] = mapped_column(Numeric)
    requested_price: Mapped[Decimal | None] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(Text)
    # Null until the risk engine exists (phase 4).
    risk_check_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Fill(Base):
    __tablename__ = "fills"
    __table_args__ = (UniqueConstraint("order_id", "exchange_trade_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    exchange_trade_id: Mapped[str] = mapped_column(Text)
    price: Mapped[Decimal] = mapped_column(Numeric)
    quantity: Mapped[Decimal] = mapped_column(Numeric)
    fee: Mapped[Decimal] = mapped_column(Numeric)
    fee_asset: Mapped[str] = mapped_column(Text)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (
        _mode_allowed(),
        CheckConstraint(_text_in("status", POSITION_STATUSES), name="status_allowed"),
        CheckConstraint(
            f"exit_reason IS NULL OR {_text_in('exit_reason', EXIT_REASONS)}",
            name="exit_reason_allowed",
        ),
        CheckConstraint(
            "status <> 'closed' OR (closed_at IS NOT NULL AND exit_reason IS NOT NULL"
            " AND realized_pnl IS NOT NULL)",
            name="closed_is_complete",
        ),
        Index("ix_positions_status_mode", "status", "mode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    strategy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("strategies.id"))
    # One position per signal at most.
    signal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("signals.id"), unique=True)
    mode: Mapped[str] = mapped_column(Text)
    symbol: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric)
    average_entry_price: Mapped[Decimal] = mapped_column(Numeric)
    stop_price: Mapped[Decimal] = mapped_column(Numeric)
    take_profit_price: Mapped[Decimal | None] = mapped_column(Numeric)
    max_holding_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The fill candle: the candle after the signal candle, whatever moment the fill happened.
    entry_candle_open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The candle whose open or range triggered the exit; null only on rows closed before
    # migration 0006. closed_at is the wall-clock moment the exit was booked, later on catch-up.
    exit_candle_open_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_reason: Mapped[str | None] = mapped_column(Text)
    # Final once closed. A live position an outside sale shrank while it stays open carries
    # the PnL realized so far (that sale's proceeds less entry cost, minus fees_total).
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric)
    fees_total: Mapped[Decimal] = mapped_column(Numeric)


class PaperAccount(Base):
    """The virtual cash account of one paper or shadow strategy (docs/execution-contract.md, 4).

    Scoped PER STRATEGY: each strategy that trades in a simulated mode owns exactly one
    account, starting at the paper equity configured when the account was opened, and
    only that strategy's entries and exits move its cash. Capital interaction across
    strategies (one real balance shared by several strategies) is deliberately out of
    scope until the phase-4 risk engine owns it.

    cash is the free cash: starting_cash plus the realized PnL of the strategy's closed
    simulated positions minus what its open ones committed (entry notional + entry fee).
    It may start negative for a strategy whose pre-contract positions were sized against a
    fixed balance without a cash limit; such an account funds no entry until it recovers.

    last_scanned_candle_open_time is the newest candle a scanner pass evaluated for the
    strategy; the next pass records the signals of closed candles in between, which no
    pass saw (scanner down), as expired (docs/execution-contract.md, 2.3 and 6).
    """

    __tablename__ = "paper_accounts"
    __table_args__ = (
        CheckConstraint(_text_in("mode", SIMULATED_MODES), name="mode_allowed"),
        CheckConstraint("starting_cash > 0", name="starting_cash_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    strategy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("strategies.id"), unique=True)
    mode: Mapped[str] = mapped_column(Text)
    starting_cash: Mapped[Decimal] = mapped_column(Numeric)
    cash: Mapped[Decimal] = mapped_column(Numeric)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_scanned_candle_open_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScannerRun(Base):
    """Heartbeat of the live scanner, one row per finished run."""

    __tablename__ = "scanner_runs"
    __table_args__ = (
        CheckConstraint(_text_in("status", SCANNER_RUN_STATUSES), name="status_allowed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    candle_open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text)
    strategies_evaluated: Mapped[int] = mapped_column(Integer)
    signals_created: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)


class LiveHalt(Base):
    """A stop of NEW live entries (domain rule 11); in force while cleared_at is null.

    Set by the live order lifecycle on any exchange error or unexpected exchange state
    (the full context goes to its live_halt_set audit event) or by hand (`engine live
    halt`); cleared only by a human (`engine live resume-after-halt`), never by the engine.
    Since fix wave 1a a halt never stops protection: the live pass keeps reconciling
    intents, recording stop fills, placing missing stops and executing due exits.
    """

    __tablename__ = "live_halts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(Text)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LiveDeposit(Base):
    """Money moved onto (positive amount) or off (negative) the live exchange account,
    recorded by hand right after the transfer (`engine live deposit`). The first row is the
    initial funding; trading PnL is live equity minus the sum of all rows."""

    __tablename__ = "live_deposits"
    __table_args__ = (CheckConstraint("amount <> 0", name="amount_not_zero"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    amount: Mapped[Decimal] = mapped_column(Numeric)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)


LIVE_ORDER_INTENT_KINDS: Final = ("entry", "stop", "exit")
# recorded: the send's own answer was recorded. reconciled: recorded later from the
# exchange (fetched by client order id). partially_filled: an entry that filled only in part,
# its remainder canceled, the filled part recorded as the position. failed: the exchange does
# not know the client order id, so the order was never placed.
LIVE_ORDER_INTENT_OUTCOMES: Final = ("recorded", "reconciled", "partially_filled", "failed")


class LiveOrderIntent(Base):
    """A live order about to be sent, committed BEFORE the exchange call (fix wave 1a).

    While resolved_at is null nobody knows whether the send reached the exchange; every
    live pass (and `engine live status`) fetches each unresolved intent by its client order
    id and records what the exchange says, so a crash between a send and its recording is
    found on the next pass instead of at the signal's expiry. Entry and exit ids are
    deterministic per signal / position and exit reason, so an intent resolved 'failed' is
    re-armed when the same order is attempted again; stop ids carry a generation, so each
    stop placement has an intent of its own.
    """

    __tablename__ = "live_order_intents"
    __table_args__ = (
        CheckConstraint(_text_in("kind", LIVE_ORDER_INTENT_KINDS), name="kind_allowed"),
        CheckConstraint(
            f"outcome IS NULL OR {_text_in('outcome', LIVE_ORDER_INTENT_OUTCOMES)}",
            name="outcome_allowed",
        ),
        CheckConstraint("(resolved_at IS NULL) = (outcome IS NULL)", name="resolved_has_outcome"),
        CheckConstraint("kind <> 'entry' OR signal_id IS NOT NULL", name="entry_has_signal"),
        CheckConstraint(
            "kind = 'entry' OR position_id IS NOT NULL", name="exit_and_stop_have_position"
        ),
        Index(
            "ix_live_order_intents_unresolved",
            "created_at",
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    client_order_id: Mapped[str] = mapped_column(Text, unique=True)
    kind: Mapped[str] = mapped_column(Text)
    signal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("signals.id"))
    position_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("positions.id"))
    symbol: Mapped[str] = mapped_column(Text)
    requested_quantity: Mapped[Decimal] = mapped_column(Numeric)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)


class AccountSnapshot(Base):
    __tablename__ = "account_snapshots"
    __table_args__ = (_mode_allowed(),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    mode: Mapped[str] = mapped_column(Text)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # {asset: {"free": decimal string, "locked": decimal string}}
    balances: Mapped[dict[str, dict[str, str]]] = mapped_column(JSONB)
    total_value_usdt: Mapped[Decimal] = mapped_column(Numeric)
