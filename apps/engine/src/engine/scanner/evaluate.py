"""Evaluates one live or shadow strategy on the hot window with the backtest's interpreter.

Signals come from `entries_from_spec`, the same function the backtests use; the only
scanner-specific logic is choosing how much history to feed it and reading the last bar.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Final

import pandas as pd
import structlog
from sqlalchemy.orm import Session

from engine.db.models import TRADING_MODES, Strategy
from engine.db.trading import (
    latest_exit_candle_open_time,
    latest_hot_candle_close,
    open_positions,
    pending_signals,
    position_held_at_close,
)
from engine.scanner.hotcandles import decimal_from_research_float, hot_candle_frame
from engine.strategyspec.history import required_history_bars
from engine.strategyspec.interpreter import (
    BTC_SYMBOL,
    FundingRequiredError,
    LongShortRequiredError,
    OpenInterestRequiredError,
    entries_from_spec,
    uses_btc_data,
    uses_funding_data,
    uses_long_short_data,
    uses_open_interest_data,
)
from engine.strategyspec.spec import StrategySpec
from engine.trading.paper import (
    QUANTITY_STEP,
    PaperTradingError,
    account_equity,
    containing_candle_open_time,
    paper_account,
    paper_entry_size,
    signal_expires_at,
    slipped_buy_price,
    strategy_spec,
    timeframe_duration,
)
from engine.utc import datetime_from_milliseconds

logger = structlog.get_logger()

# A pass after a long downtime records at most this many missed candles per strategy, the
# newest ones; older ones are logged as not recorded instead of stalling the pass.
MAX_MISSED_CANDLES: Final = 200

# symbol -> its recent funding settlements (funding_time, funding_rate), fetched at scan time.
FundingLoader = Callable[[str], pd.DataFrame]
# symbol -> its recent 5-minute open-interest rows (open_interest_time, sum_open_interest,
# sum_open_interest_value), fetched at scan time.
OpenInterestLoader = Callable[[str], pd.DataFrame]
# symbol -> its recent 5-minute long/short rows (long_short_time, top_trader_position_ratio,
# account_ratio, taker_volume_ratio), fetched at scan time.
LongShortLoader = Callable[[str], pd.DataFrame]


@dataclass(frozen=True)
class SignalDraft:
    """Everything create_signal needs for one strategy trigger, money as Decimal.

    proposed_quantity and proposed_notional are an estimate for the human: the entry is
    sized again at the fill against the account as it stands then (contract 4.1).
    """

    symbol: str
    timeframe: str
    signal_candle_open_time: datetime
    reference_price: Decimal
    proposed_quantity: Decimal
    proposed_notional: Decimal
    stop_price: Decimal
    take_profit_price: Decimal | None
    expires_at: datetime


@dataclass(frozen=True)
class LastBarEvaluation:
    """The interpreter's verdict on the newest closed bar of a hot window."""

    open_time: datetime
    close: float
    entry: bool


def evaluate_last_bar(
    session: Session,
    spec: StrategySpec,
    symbol: str,
    *,
    last_open_time: datetime | None = None,
    funding_loader: FundingLoader | None = None,
    open_interest_loader: OpenInterestLoader | None = None,
    long_short_loader: LongShortLoader | None = None,
) -> LastBarEvaluation | None:
    """Runs entries_from_spec on required_history_bars of hot candles ending at the newest bar.

    None when the hot window holds fewer bars than the warm-up needs: a short window could
    flip a signal the backtest would not give, and silence is the safe failure.
    last_open_time pins the window's end (the parity test replays history with it).
    funding_loader supplies the symbol's funding when the spec has a funding block,
    open_interest_loader its open interest when the spec has an open-interest block,
    long_short_loader its long/short ratios when the spec has a long/short block.
    """
    history_bars = required_history_bars(spec)
    candles = hot_candle_frame(
        session, symbol, spec.timeframe, bars=history_bars, last_open_time=last_open_time
    )
    btc_candles: pd.DataFrame | None = None
    if uses_btc_data(spec):
        btc_candles = (
            candles
            if symbol == BTC_SYMBOL
            else hot_candle_frame(
                session,
                BTC_SYMBOL,
                spec.timeframe,
                bars=history_bars,
                last_open_time=last_open_time,
            )
        )
    shortest = min(len(candles), history_bars if btc_candles is None else len(btc_candles))
    if shortest < history_bars:
        logger.warning(
            "scan_symbol_insufficient_history",
            symbol=symbol,
            timeframe=spec.timeframe,
            bars=shortest,
            required=history_bars,
        )
        return None
    funding: pd.DataFrame | None = None
    if uses_funding_data(spec):
        if funding_loader is None:
            raise FundingRequiredError(
                f"strategy {spec.name!r} uses a funding block, so a funding_loader is required"
            )
        funding = funding_loader(symbol)
    open_interest: pd.DataFrame | None = None
    if uses_open_interest_data(spec):
        if open_interest_loader is None:
            raise OpenInterestRequiredError(
                f"strategy {spec.name!r} uses an open-interest block, so an"
                " open_interest_loader is required"
            )
        open_interest = open_interest_loader(symbol)
    long_short: pd.DataFrame | None = None
    if uses_long_short_data(spec):
        if long_short_loader is None:
            raise LongShortRequiredError(
                f"strategy {spec.name!r} uses a long/short block, so a long_short_loader is"
                " required"
            )
        long_short = long_short_loader(symbol)
    entries = entries_from_spec(spec, candles, btc_candles, funding, open_interest, long_short)
    return LastBarEvaluation(
        open_time=datetime_from_milliseconds(int(candles["open_time"].iloc[-1])),
        close=float(candles["close"].iloc[-1]),
        entry=bool(entries.iloc[-1]),
    )


def scan_strategy(
    session: Session,
    strategy: Strategy,
    *,
    now: datetime,
    funding_loader: FundingLoader | None = None,
    open_interest_loader: OpenInterestLoader | None = None,
    long_short_loader: LongShortLoader | None = None,
    equity_estimate: Decimal | None = None,
    max_order_notional: Decimal | None = None,
) -> list[SignalDraft]:
    """Drafts a signal for every spec symbol, in spec order, whose newest closed bar signals.

    Eligibility (docs/execution-contract.md, 2.1, 3.5): the symbol is flat at the signal
    bar's close and has no pending signal. A position closed on or before the signal bar
    leaves it flat (re-entry on the exit bar); one whose exit filled at the open of a later
    bar (a time exit or gap booked in this pass) was still held at that close.
    The strategy's paper account must be open (open_paper_account): the drafts are sized
    against its current equity, open positions marked at their latest closed candle, unless
    equity_estimate is given (a live strategy's proposals are sized on the real account,
    capped at max_order_notional, the risk limits' per-order cap, as its BUY will be).
    """
    spec = strategy_spec(strategy)
    duration = timeframe_duration(spec.timeframe)
    account = paper_account(session, strategy.id)
    if account is None:
        raise PaperTradingError(f"strategy {strategy.id} has no paper account to size signals")
    if equity_estimate is None:
        equity_estimate = account_equity(
            session, account, lambda symbol: _latest_close(session, symbol, spec.timeframe)
        )
    occupied_symbols = _symbols_with_open_position_or_pending_signal(session, strategy, now)

    drafts: list[SignalDraft] = []
    for symbol in spec.symbols:
        log = logger.bind(strategy_id=str(strategy.id), symbol=symbol, timeframe=spec.timeframe)
        if symbol in occupied_symbols:
            log.info("scan_symbol_skipped", reason=occupied_symbols[symbol])
            continue
        evaluation = evaluate_last_bar(
            session,
            spec,
            symbol,
            funding_loader=funding_loader,
            open_interest_loader=open_interest_loader,
            long_short_loader=long_short_loader,
        )
        if evaluation is None:
            continue
        close_time = evaluation.open_time + duration
        if not close_time <= now < close_time + duration:
            log.warning(
                "scan_symbol_stale",
                last_candle_open_time=evaluation.open_time.isoformat(),
                now=now.isoformat(),
            )
            continue
        if not evaluation.entry:
            log.info("scan_no_signal", signal_candle_open_time=evaluation.open_time.isoformat())
            continue
        exit_candle_open_time = latest_exit_candle_open_time(session, strategy.id, symbol)
        if exit_candle_open_time is not None and exit_candle_open_time > evaluation.open_time:
            log.info(
                "scan_symbol_skipped",
                reason="held_at_signal_bar_close",
                signal_candle_open_time=evaluation.open_time.isoformat(),
                exit_candle_open_time=exit_candle_open_time.isoformat(),
            )
            continue
        draft = build_signal_draft(
            spec,
            symbol=symbol,
            signal_candle_open_time=evaluation.open_time,
            reference_price=decimal_from_research_float(evaluation.close),
            account_equity=equity_estimate,
            max_order_notional=max_order_notional,
        )
        if draft.proposed_quantity <= 0:
            log.warning("scan_symbol_unfundable", account_equity=str(equity_estimate))
            continue
        log.info(
            "scan_signal_drafted",
            signal_candle_open_time=evaluation.open_time.isoformat(),
            reference_price=str(draft.reference_price),
            proposed_quantity=str(draft.proposed_quantity),
        )
        drafts.append(draft)
    return drafts


def missed_signal_drafts(
    session: Session,
    strategy: Strategy,
    *,
    now: datetime,
    funding_loader: FundingLoader | None = None,
    open_interest_loader: OpenInterestLoader | None = None,
    long_short_loader: LongShortLoader | None = None,
    equity_estimate: Decimal | None = None,
    max_order_notional: Decimal | None = None,
) -> list[SignalDraft]:
    """Signals on closed candles that no pass evaluated, for the record (contract 2.3, 6).

    The candles strictly between the strategy's last scanned candle and the newest closed
    one closed while the scanner was down, so their fill opportunity has passed; each
    signal there that was eligible (the symbol not held at that candle's close, exits
    already booked retroactively) is drafted so the caller records it as expired. The
    newest closed candle is scan_strategy's. Nothing is drafted before the first scan.
    """
    account = paper_account(session, strategy.id)
    if account is None or account.last_scanned_candle_open_time is None:
        return []
    spec = strategy_spec(strategy)
    duration = timeframe_duration(spec.timeframe)
    newest_closed = containing_candle_open_time(now, spec.timeframe) - duration
    missed: list[datetime] = []
    candle_open_time = account.last_scanned_candle_open_time + duration
    while candle_open_time < newest_closed:
        missed.append(candle_open_time)
        candle_open_time += duration
    if len(missed) > MAX_MISSED_CANDLES:
        logger.warning(
            "scan_missed_candles_not_recorded",
            strategy_id=str(strategy.id),
            first=missed[0].isoformat(),
            count=len(missed) - MAX_MISSED_CANDLES,
        )
        missed = missed[-MAX_MISSED_CANDLES:]
    drafts: list[SignalDraft] = []
    for symbol in spec.symbols:
        for signal_candle_open_time in missed:
            evaluation = evaluate_last_bar(
                session,
                spec,
                symbol,
                last_open_time=signal_candle_open_time,
                funding_loader=funding_loader,
                open_interest_loader=open_interest_loader,
                long_short_loader=long_short_loader,
            )
            if (
                evaluation is None
                or evaluation.open_time != signal_candle_open_time
                or not evaluation.entry
                or position_held_at_close(session, strategy.id, symbol, signal_candle_open_time)
            ):
                continue
            if equity_estimate is None:
                equity_estimate = account_equity(
                    session, account, lambda marked: _latest_close(session, marked, spec.timeframe)
                )
            drafts.append(
                build_signal_draft(
                    spec,
                    symbol=symbol,
                    signal_candle_open_time=signal_candle_open_time,
                    reference_price=decimal_from_research_float(evaluation.close),
                    account_equity=equity_estimate,
                    max_order_notional=max_order_notional,
                )
            )
    return drafts


def build_signal_draft(
    spec: StrategySpec,
    *,
    symbol: str,
    signal_candle_open_time: datetime,
    reference_price: Decimal,
    account_equity: Decimal,
    max_order_notional: Decimal | None = None,
) -> SignalDraft:
    """Spec fractions are research floats; they enter the money contour via str() as well.

    The proposal is the entry the account would make if the fill came at the reference
    price plus slippage: equity_fraction of account_equity, entry fee included, and for a
    live proposal no more notional than max_order_notional (it only ever lowers the size).
    """
    stop_price = reference_price * (
        Decimal(1) - decimal_from_research_float(spec.stop_loss_fraction)
    )
    take_profit_price = (
        None
        if spec.take_profit_fraction is None
        else reference_price * (Decimal(1) + decimal_from_research_float(spec.take_profit_fraction))
    )
    fill_price = slipped_buy_price(reference_price)
    proposal = paper_entry_size(
        account_equity, decimal_from_research_float(spec.equity_fraction), fill_price
    )
    quantity = proposal.quantity
    if max_order_notional is not None:
        quantity = min(
            quantity,
            (max_order_notional / fill_price).quantize(QUANTITY_STEP, rounding=ROUND_DOWN),
        )
    return SignalDraft(
        symbol=symbol,
        timeframe=spec.timeframe,
        signal_candle_open_time=signal_candle_open_time,
        reference_price=reference_price,
        proposed_quantity=quantity,
        proposed_notional=fill_price * quantity,
        stop_price=stop_price,
        take_profit_price=take_profit_price,
        expires_at=signal_expires_at(signal_candle_open_time, spec.timeframe),
    )


def _latest_close(session: Session, symbol: str, timeframe: str) -> Decimal:
    close = latest_hot_candle_close(session, symbol, timeframe)
    if close is None:
        raise LookupError(f"no hot candle to mark the open {symbol} position at")
    return close


def _symbols_with_open_position_or_pending_signal(
    session: Session, strategy: Strategy, now: datetime
) -> dict[str, str]:
    """One position per strategy and symbol; create_signal's unique key guards exact repeats."""
    occupied = {
        signal.symbol: "pending_signal"
        for signal in pending_signals(session, now)
        if signal.strategy_id == strategy.id
    }
    occupied.update(
        {
            position.symbol: "open_position"
            for position in open_positions(session, *TRADING_MODES)
            if position.strategy_id == strategy.id
        }
    )
    return occupied
