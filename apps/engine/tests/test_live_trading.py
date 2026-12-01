"""Live order lifecycle against an in-memory exchange: entries, stops, exits, idempotency,
halt semantics, order intents, account reconciliation and the account lock.

FakeExchange implements ExchangeAdapter like Binance spot behaves for our orders: a buy pays
its 0.1% fee in the base asset, a sell in the quote asset, a resting stop locks its base
quantity (so a market sell before the stop is canceled fails, as it would on the exchange),
an order is known by its client order id, and every fill lands in the account's trade
history under its order's exchange id. It can also act as the user on the exchange's own
UI (cancel an order, sell by hand, place an order the engine does not know). The database
tests use the scratch krok_test database from tests/conftest.py and skip when Postgres is
not up. No network anywhere.
"""

import itertools
import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs

from engine import cli
from engine.db.live import (
    LiveEnablementError,
    active_live_halts,
    clear_live_halts,
    disable_live_trading,
    enable_live_trading,
    set_live_halt,
)
from engine.db.models import (
    AccountSnapshot,
    AuditEvent,
    Fill,
    HotCandle,
    LiveHalt,
    LiveOrderIntent,
    Order,
    Position,
    ScannerRun,
    Signal,
    Strategy,
)
from engine.db.research import add_strategy, create_hypothesis
from engine.db.strategies import set_strategy_status
from engine.db.trading import scanned_strategies
from engine.exchange.adapter import (
    AccountTrade,
    AssetBalance,
    ExchangeError,
    OpenOrder,
    OrderNotOpenError,
    OrderResult,
    OrderStatus,
    OrderTypeUnsupportedError,
    StopWouldTriggerError,
    SymbolFilters,
    TradeFill,
)
from engine.notify.telegram import TelegramNotifier
from engine.risk.limits import RiskLimits
from engine.scanner.evaluate import build_signal_draft
from engine.scanner.run import notify_live_pass, run_scan
from engine.settings import MarketConfig, Settings
from engine.strategyspec.spec import StrategySpec
from engine.trading import live
from engine.trading.live import (
    LiveEntryDenied,
    LiveHaltedError,
    LiveHaltSetError,
    confirm_live_signal,
    entry_client_order_id,
    exit_client_order_id,
    fallback_stop_limit_price,
    live_entry_quantity,
    manage_live_positions,
    protective_stop_price,
    stop_client_order_id,
)
from engine.trading.paper import (
    CandlePrices,
    create_signal,
    max_holding_deadline,
    signal_expires_at,
)
from engine.utc import milliseconds_from_datetime

ENGINE_DIR = Path(__file__).resolve().parents[1]
MARKET_CONFIG = MarketConfig.load(ENGINE_DIR / "config" / "market.toml")
SPEC = StrategySpec.model_validate_json(
    (ENGINE_DIR / "tests" / "fixtures" / "learning-mean-reversion.json").read_text()
).model_copy(update={"equity_fraction": 0.5, "take_profit_fraction": 0.05})
TWO_SYMBOL_SPEC = SPEC.model_copy(update={"symbols": ["BTCUSDT", "ETHUSDT"]})
FOUR_HOURS = timedelta(hours=4)
LIVE_LIMITS = RiskLimits(live_trading_enabled=True)
BTCUSDT_FILTERS = SymbolFilters(
    symbol="BTCUSDT",
    base_asset="BTC",
    quote_asset="USDT",
    minimum_notional=Decimal("5"),
    quantity_step=Decimal("0.00001"),
    price_step=Decimal("0.01"),
)
ETHUSDT_FILTERS = SymbolFilters(
    symbol="ETHUSDT",
    base_asset="ETH",
    quote_asset="USDT",
    minimum_notional=Decimal("5"),
    quantity_step=Decimal("0.0001"),
    price_step=Decimal("0.01"),
)
FILTERS = {"BTCUSDT": BTCUSDT_FILTERS, "ETHUSDT": ETHUSDT_FILTERS}
TICKER = Decimal("80000")
ETH_TICKER = Decimal("2000")
# The fake buys 12.5 above the ticker: the recorded fill must be the exchange's, not ours.
BUY_SLIPPAGE = Decimal("12.5")
FILL_PRICE = Decimal("80012.5")
# Free 100 USDT, spec equity_fraction 0.5: 50 / 1.001 / (80000 * 1.0005) = 0.00062406...,
# down to the 0.00001 step. Fee 0.1% in BTC: 0.00062 - 0.00000062 = 0.00061938 received,
# 0.00061 sellable on the step.
BOUGHT = Decimal("0.00062")
POSITION_QUANTITY = Decimal("0.00061")
# 0.00000062 BTC at the 80012.5 fill.
ENTRY_FEE_IN_USDT = Decimal("0.04960775")
# 80012.5 * 0.97 = 77612.125 -> 77612.12; the fallback stop-limit's limit (only where the
# stop-market is refused): 77612.12 * 0.98 = 76059.8776 -> 76059.87.
STOP_PRICE = Decimal("77612.12")
FALLBACK_LIMIT_PRICE = Decimal("76059.87")
ORDER_OPERATIONS = ("fetch_order", "place_", "cancel_order")
OPEN_STATUSES = ("new", "partially_filled")
# Exchange order and trade ids are unique on the real account; every test module shares the
# scratch database, so the fakes draw them from one sequence.
EXCHANGE_IDS = itertools.count(1000)


@dataclass
class FakeOrder:
    result: OrderResult
    side: str
    symbol: str


class FakeExchange:
    def __init__(self, *, free_usdt: Decimal = Decimal("100"), clock: datetime) -> None:
        self.balances = {"USDT": free_usdt, "BTC": Decimal(0), "ETH": Decimal(0)}
        self.locked = {"BTC": Decimal(0), "ETH": Decimal(0)}
        self.prices = {"BTCUSDT": TICKER, "ETHUSDT": ETH_TICKER}
        self.orders: dict[str, FakeOrder] = {}
        self.trades: list[tuple[str, AccountTrade]] = []
        self.foreign_open_orders: list[OpenOrder] = []
        self.calls: list[tuple[str, str]] = []
        self.failures: dict[str, ExchangeError] = {}
        self.fill_stop_on_cancel_at: Decimal | None = None
        # Symbols whose pair refuses the stop-market (no MARKET permission on it).
        self.stop_market_unsupported: set[str] = set()
        # A market buy fills only this fraction (on the step) and stays open for the rest.
        self.partial_buy_fraction: Decimal | None = None
        # Called with the client order id right before any order is accepted.
        self.before_order_sent: Callable[[str], None] | None = None
        self.clock = clock

    def order_calls(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0].startswith(ORDER_OPERATIONS)]

    def symbol_filters(self, symbol: str) -> SymbolFilters:
        self._record("symbol_filters", symbol)
        return FILTERS[symbol]

    def free_balance(self, asset: str) -> Decimal:
        self._record("free_balance", asset)
        return self._free(asset)

    def asset_balance(self, asset: str) -> AssetBalance:
        self._record("asset_balance", asset)
        return AssetBalance(self._free(asset), self.locked.get(asset, Decimal(0)))

    def ticker_price(self, symbol: str) -> Decimal:
        self._record("ticker_price", symbol)
        return self.prices[symbol]

    def place_market_buy(self, symbol: str, quantity: Decimal, client_order_id: str) -> OrderResult:
        self._record("place_market_buy", client_order_id)
        self._announce_send(client_order_id)
        price = self.prices[symbol] + BUY_SLIPPAGE
        if quantity * price > self._free("USDT"):
            raise ExchangeError("place_market_buy", {}, "insufficient balance")
        filled = quantity
        if self.partial_buy_fraction is not None:
            step = FILTERS[symbol].quantity_step
            filled = (quantity * self.partial_buy_fraction / step).to_integral_value() * step
        base = FILTERS[symbol].base_asset
        fee = filled * Decimal("0.001")
        self.balances["USDT"] -= filled * price
        self.balances[base] += filled - fee
        result = self._fill(symbol, client_order_id, "BUY", filled, price, fee, base)
        if filled < quantity:
            result = replace(result, status="partially_filled", requested_quantity=quantity)
            self.orders[client_order_id] = FakeOrder(result, "BUY", symbol)
        return result

    def place_market_sell(
        self, symbol: str, quantity: Decimal, client_order_id: str
    ) -> OrderResult:
        self._record("place_market_sell", client_order_id)
        self._announce_send(client_order_id)
        if quantity > self._free(FILTERS[symbol].base_asset):
            raise ExchangeError("place_market_sell", {}, "insufficient balance")
        return self._sell(symbol, client_order_id, quantity, self.prices[symbol])

    def place_stop_loss_sell(
        self, symbol: str, quantity: Decimal, stop_price: Decimal, client_order_id: str
    ) -> OrderResult:
        self._record("place_stop_loss_sell", client_order_id)
        self._announce_send(client_order_id)
        if symbol in self.stop_market_unsupported:
            raise OrderTypeUnsupportedError(
                "place_stop_loss_sell",
                {},
                '{"code":-1013,"msg":"Stop loss orders are not supported for this symbol."}',
            )
        return self._rest_stop(symbol, quantity, stop_price, None, client_order_id)

    def place_stop_loss_limit_sell(
        self,
        symbol: str,
        quantity: Decimal,
        stop_price: Decimal,
        limit_price: Decimal,
        client_order_id: str,
    ) -> OrderResult:
        self._record("place_stop_loss_limit_sell", client_order_id)
        self._announce_send(client_order_id)
        return self._rest_stop(symbol, quantity, stop_price, limit_price, client_order_id)

    def move_price(self, symbol: str, price: Decimal) -> None:
        """The market trades to price at once (a gap): every resting stop at or above it
        triggers. A stop-market sells at the market; a stop-limit sells only if the market
        is still at or above its limit, else it rests unfilled under the market."""
        self.prices[symbol] = price
        for client_order_id, order in list(self.orders.items()):
            stop = order.result
            if (
                order.symbol != symbol
                or stop.status != "new"
                or stop.stop_price is None
                or stop.stop_price < price
            ):
                continue
            if stop.limit_price is None or price >= stop.limit_price:
                self.fill_stop(client_order_id, price)

    def fill_stop_in_part(
        self, client_order_id: str, quantity: Decimal, price: Decimal, *, still_open: bool
    ) -> None:
        """The triggered stop sells only quantity: it then rests for the rest (still_open,
        a stop-limit) or expires with the rest unsold (a stop-market out of liquidity)."""
        order = self.orders[client_order_id]
        base = FILTERS[order.symbol].base_asset
        self.locked[base] -= quantity
        sold = self._sell(order.symbol, client_order_id, quantity, price)
        if not still_open:
            self.locked[base] -= order.result.requested_quantity - quantity
        self.orders[client_order_id] = FakeOrder(
            replace(
                sold,
                status="partially_filled" if still_open else "expired",
                requested_quantity=order.result.requested_quantity,
                limit_price=order.result.limit_price,
                stop_price=order.result.stop_price,
            ),
            "SELL",
            order.symbol,
        )

    def _rest_stop(
        self,
        symbol: str,
        quantity: Decimal,
        stop_price: Decimal,
        limit_price: Decimal | None,
        client_order_id: str,
    ) -> OrderResult:
        if stop_price >= self.prices[symbol]:
            raise StopWouldTriggerError(
                "place_stop", {}, '{"code":-2010,"msg":"Stop price would trigger immediately."}'
            )
        base = FILTERS[symbol].base_asset
        if quantity > self._free(base):
            raise ExchangeError("place_stop", {}, "insufficient balance")
        self.locked[base] += quantity
        result = self._result(client_order_id, "new", quantity, Decimal(0), None, ())
        result = replace(result, limit_price=limit_price, stop_price=stop_price)
        self.orders[client_order_id] = FakeOrder(result, "SELL", symbol)
        return result

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        self._record("cancel_order", client_order_id)
        order = self.orders.get(client_order_id)
        if order is not None and self.fill_stop_on_cancel_at is not None:
            self.fill_stop(client_order_id, self.fill_stop_on_cancel_at)
        if order is None or self.orders[client_order_id].result.status not in OPEN_STATUSES:
            raise OrderNotOpenError("cancel_order", {}, '{"code":-2011,"msg":"Unknown order"}')
        self._cancel(client_order_id)

    def fetch_order(self, symbol: str, client_order_id: str) -> OrderResult | None:
        self._record("fetch_order", client_order_id)
        order = self.orders.get(client_order_id)
        return None if order is None else order.result

    def list_open_orders(self, symbol: str) -> list[OpenOrder]:
        self._record("list_open_orders", symbol)
        ours = [
            OpenOrder(
                exchange_order_id=order.result.exchange_order_id,
                client_order_id=order.result.client_order_id,
                side="buy" if order.side == "BUY" else "sell",
                order_type=(
                    "MARKET"
                    if order.result.stop_price is None
                    else "STOP_LOSS_LIMIT"
                    if order.result.limit_price is not None
                    else "STOP_LOSS"
                ),
                status=order.result.status,
                requested_quantity=order.result.requested_quantity,
                filled_quantity=order.result.filled_quantity,
                limit_price=order.result.limit_price,
                stop_price=order.result.stop_price,
                created_at=order.result.timestamp,
            )
            for order in self.orders.values()
            if order.symbol == symbol and order.result.status in OPEN_STATUSES
        ]
        return ours + [order for order in self.foreign_open_orders if symbol == "BTCUSDT"]

    def list_my_trades(self, symbol: str, since: datetime) -> list[AccountTrade]:
        self._record("list_my_trades", symbol)
        return [
            trade
            for trade_symbol, trade in self.trades
            if trade_symbol == symbol and trade.executed_at >= since
        ]

    def fill_stop(self, client_order_id: str, price: Decimal) -> None:
        """The exchange triggers and fills the resting stop at price."""
        order = self.orders[client_order_id]
        self.locked[FILTERS[order.symbol].base_asset] -= order.result.requested_quantity
        filled = self._sell(order.symbol, client_order_id, order.result.requested_quantity, price)
        self.orders[client_order_id] = FakeOrder(
            replace(
                filled, limit_price=order.result.limit_price, stop_price=order.result.stop_price
            ),
            "SELL",
            order.symbol,
        )

    def cancel_outside_the_engine(self, client_order_id: str) -> None:
        """The user cancels an order on the exchange's own UI."""
        self._cancel(client_order_id)

    def sell_outside_the_engine(self, symbol: str, quantity: Decimal, price: Decimal) -> None:
        """The user sells by hand on the exchange (an order the engine never saw)."""
        base = FILTERS[symbol].base_asset
        assert quantity <= self._free(base), "the exchange would refuse this manual sale"
        fee = quantity * price * Decimal("0.001")
        self.balances[base] -= quantity
        self.balances["USDT"] += quantity * price - fee
        self.trades.append(
            (
                symbol,
                AccountTrade(
                    trade_id=f"manual-trade-{next(EXCHANGE_IDS)}",
                    exchange_order_id=str(next(EXCHANGE_IDS)),
                    side="sell",
                    price=price,
                    quantity=quantity,
                    fee_amount=fee,
                    fee_asset="USDT",
                    executed_at=self.clock,
                ),
            )
        )

    def _cancel(self, client_order_id: str) -> None:
        order = self.orders[client_order_id]
        if order.side == "SELL":
            unfilled = order.result.requested_quantity - order.result.filled_quantity
            self.locked[FILTERS[order.symbol].base_asset] -= unfilled
        self.orders[client_order_id] = replace(
            order, result=replace(order.result, status="canceled")
        )

    def _free(self, asset: str) -> Decimal:
        return self.balances.get(asset, Decimal(0)) - self.locked.get(asset, Decimal(0))

    def _announce_send(self, client_order_id: str) -> None:
        if self.before_order_sent is not None:
            self.before_order_sent(client_order_id)

    def _sell(
        self, symbol: str, client_order_id: str, quantity: Decimal, price: Decimal
    ) -> OrderResult:
        fee = quantity * price * Decimal("0.001")
        self.balances[FILTERS[symbol].base_asset] -= quantity
        self.balances["USDT"] += quantity * price - fee
        return self._fill(symbol, client_order_id, "SELL", quantity, price, fee, "USDT")

    def _fill(
        self,
        symbol: str,
        client_order_id: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        fee_asset: str,
    ) -> OrderResult:
        trade = TradeFill(
            trade_id=f"trade-{next(EXCHANGE_IDS)}",
            price=price,
            quantity=quantity,
            fee_amount=fee,
            fee_asset=fee_asset,
            executed_at=self.clock,
        )
        result = self._result(client_order_id, "filled", quantity, quantity, price, (trade,))
        result = replace(result, fee_amount=fee, fee_asset=fee_asset)
        existing = self.orders.get(client_order_id)
        if existing is not None:
            # A resting order that fills keeps its exchange order id.
            result = replace(result, exchange_order_id=existing.result.exchange_order_id)
        self.orders[client_order_id] = FakeOrder(result, side, symbol)
        self.trades.append(
            (
                symbol,
                AccountTrade(
                    trade_id=trade.trade_id,
                    exchange_order_id=result.exchange_order_id,
                    side="buy" if side == "BUY" else "sell",
                    price=price,
                    quantity=quantity,
                    fee_amount=fee,
                    fee_asset=fee_asset,
                    executed_at=self.clock,
                ),
            )
        )
        return result

    def _result(
        self,
        client_order_id: str,
        status: OrderStatus,
        requested: Decimal,
        filled: Decimal,
        price: Decimal | None,
        trades: tuple[TradeFill, ...],
    ) -> OrderResult:
        return OrderResult(
            exchange_order_id=str(next(EXCHANGE_IDS)),
            client_order_id=client_order_id,
            status=status,
            requested_quantity=requested,
            filled_quantity=filled,
            average_fill_price=price,
            fee_amount=Decimal(0),
            fee_asset=None,
            limit_price=None,
            stop_price=None,
            exchange_timestamp_milliseconds=milliseconds_from_datetime(self.clock),
            trades=trades,
        )

    def _record(self, operation: str, argument: str) -> None:
        self.calls.append((operation, argument))
        failure = self.failures.pop(operation, None)
        if failure is not None:
            raise failure


@dataclass(frozen=True)
class LiveSetup:
    strategy_id: uuid.UUID
    signal_id: uuid.UUID
    signal_candle_open: datetime

    @property
    def confirm_time(self) -> datetime:
        return self.signal_candle_open + FOUR_HOURS + timedelta(minutes=3)

    @property
    def max_holding_until(self) -> datetime:
        return max_holding_deadline(self.signal_candle_open, "4h", SPEC.max_hold_candles)


@pytest.fixture
def live_db(session_factory: sessionmaker[Session]) -> sessionmaker[Session]:
    """Each test starts with no halt, no live-enabled strategy, no open live trade and no
    unresolved order intent."""
    reset_at = datetime(2026, 1, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        clear_live_halts(session, now=reset_at, actor="test")
        session.execute(
            update(LiveOrderIntent)
            .where(LiveOrderIntent.resolved_at.is_(None))
            .values(resolved_at=reset_at, outcome="failed")
        )
        session.execute(update(Strategy).values(live_enabled=False))
        session.execute(
            update(Position)
            .where(Position.mode == "live", Position.status == "open")
            .values(
                status="closed",
                closed_at=reset_at,
                exit_reason="manual",
                realized_pnl=0,
                exit_candle_open_time=reset_at,
            )
        )
        session.execute(
            update(Signal)
            .where(Signal.mode == "live", Signal.status == "pending")
            .values(status="expired", decided_at=reset_at)
        )
    return session_factory


def live_setup(
    session_factory: sessionmaker[Session],
    signal_candle_open: datetime,
    spec: StrategySpec = SPEC,
) -> LiveSetup:
    """A live-enabled strategy, the closed signal candle in hot_candles, a pending signal."""
    with session_factory.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="live", rationale="plumbing", success_criteria={}
        )
        strategy = add_strategy(session, hypothesis.id, spec.name, spec)
        set_strategy_status(session, strategy.id, "live", actor="user", paper_test=True)
        enable_live_trading(session, strategy.id, actor="user")
        session.add(
            HotCandle(
                symbol="BTCUSDT", timeframe="4h", open_time=signal_candle_open,
                open=Decimal("84000"), high=Decimal("84000"), low=Decimal("79900"),
                close=TICKER, volume=Decimal("1"),
            )
        )  # fmt: skip
        signal = create_signal(
            session,
            strategy=strategy,
            mode="live",
            symbol="BTCUSDT",
            timeframe="4h",
            signal_candle_open_time=signal_candle_open,
            reference_price=TICKER,
            proposed_quantity=BOUGHT,
            proposed_notional=BOUGHT * TICKER,
            stop_price=TICKER * Decimal("0.97"),
            take_profit_price=TICKER * Decimal("1.05"),
            expires_at=signal_expires_at(signal_candle_open, "4h"),
            actor="scanner",
        )
        assert signal is not None
        return LiveSetup(strategy.id, signal.id, signal_candle_open)


def extra_live_signal(
    session_factory: sessionmaker[Session],
    strategy_id: uuid.UUID,
    signal_candle_open: datetime,
    symbol: str = "BTCUSDT",
) -> uuid.UUID:
    reference_price = {"BTCUSDT": TICKER, "ETHUSDT": ETH_TICKER}[symbol]
    with session_factory.begin() as session:
        signal = create_signal(
            session,
            strategy=session.get_one(Strategy, strategy_id),
            mode="live",
            symbol=symbol,
            timeframe="4h",
            signal_candle_open_time=signal_candle_open,
            reference_price=reference_price,
            proposed_quantity=BOUGHT,
            proposed_notional=BOUGHT * reference_price,
            stop_price=reference_price * Decimal("0.97"),
            take_profit_price=None,
            expires_at=signal_expires_at(signal_candle_open, "4h"),
            actor="scanner",
        )
        assert signal is not None
        return signal.id


def confirm(
    session_factory: sessionmaker[Session],
    exchange: FakeExchange,
    setup: LiveSetup,
    limits: RiskLimits = LIVE_LIMITS,
) -> Position | LiveEntryDenied:
    with session_factory() as session:
        return confirm_live_signal(
            session, exchange, setup.signal_id, now=setup.confirm_time, actor="user", limits=limits
        )


def confirmed_position(
    session_factory: sessionmaker[Session], exchange: FakeExchange, setup: LiveSetup
) -> Position:
    outcome = confirm(session_factory, exchange, setup)
    assert isinstance(outcome, Position), outcome
    return outcome


def manage(
    session_factory: sessionmaker[Session],
    exchange: FakeExchange,
    now: datetime,
    minute_range: Callable[[str, datetime, datetime], CandlePrices | None] | None = None,
) -> live.LivePassOutcome:
    exchange.clock = now
    with session_factory() as session:
        return manage_live_positions(
            session, exchange, now=now, actor="scanner", minute_range=minute_range
        )


def events_of(session: Session, entity_id: uuid.UUID) -> list[str]:
    return list(
        session.scalars(
            select(AuditEvent.event_type)
            .where(AuditEvent.entity_id == entity_id)
            .order_by(AuditEvent.id)
        )
    )


def orders_of(session: Session, position_id: uuid.UUID) -> dict[str, Order]:
    return {
        order.client_order_id: order
        for order in session.scalars(select(Order).where(Order.position_id == position_id))
    }


def test_client_order_ids_are_deterministic_and_fit_binance() -> None:
    identifier = uuid.UUID("0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")
    ids = [
        entry_client_order_id(identifier),
        stop_client_order_id(identifier),
        *(exit_client_order_id(identifier, reason) for reason in live.EXIT_REASON_CODES),
    ]
    assert ids[0] == "le-Dx4tPEtaaXiHlqW0w9Lh8A"
    assert exit_client_order_id(identifier, "take_profit") == "lxp-Dx4tPEtaaXiHlqW0w9Lh8A"
    assert len(set(ids)) == len(ids)
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:/-")
    assert all(
        len(client_order_id) <= 36 and set(client_order_id) <= allowed for client_order_id in ids
    )


def test_the_stop_and_the_fallback_limit_sit_on_the_price_step() -> None:
    assert protective_stop_price(FILL_PRICE, Decimal("0.03"), Decimal("0.01")) == STOP_PRICE
    assert fallback_stop_limit_price(STOP_PRICE, Decimal("0.01")) == FALLBACK_LIMIT_PRICE
    # 0.97 * 0.98 = 0.9506: rounded down, never up onto a price nearer the stop.
    assert fallback_stop_limit_price(Decimal("0.97"), Decimal("0.01")) == Decimal("0.95")


def test_an_allowed_entry_buys_records_the_exchange_fill_and_rests_a_stop_from_it(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 2, 2, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)

    position = confirmed_position(live_db, exchange, setup)

    entry_id = entry_client_order_id(setup.signal_id)
    stop_id = stop_client_order_id(position.id)
    assert exchange.order_calls() == [
        ("fetch_order", entry_id),
        ("place_market_buy", entry_id),
        ("fetch_order", stop_id),
        ("place_stop_loss_sell", stop_id),
    ]
    resting_stop = exchange.orders[stop_id].result
    assert (resting_stop.requested_quantity, resting_stop.stop_price, resting_stop.limit_price) == (
        POSITION_QUANTITY,
        STOP_PRICE,
        None,
    )
    with live_db.begin() as session:
        stored = session.get_one(Position, position.id)
        assert (stored.mode, stored.status, stored.quantity) == ("live", "open", POSITION_QUANTITY)
        assert stored.average_entry_price == FILL_PRICE
        assert stored.stop_price == STOP_PRICE
        assert stored.take_profit_price == Decimal("84013.125")
        assert stored.fees_total == ENTRY_FEE_IN_USDT
        assert stored.entry_candle_open_time == setup.signal_candle_open + FOUR_HOURS
        assert stored.max_holding_until == setup.max_holding_until
        orders = orders_of(session, position.id)
        entry = orders[entry_id]
        assert (entry.status, entry.purpose, entry.side, entry.signal_id) == (
            "filled", "entry", "buy", setup.signal_id,
        )  # fmt: skip
        assert entry.requested_quantity == BOUGHT
        assert entry.risk_check_result is not None
        assert entry.risk_check_result["verdict"] == "allowed"
        assert entry.risk_check_result["state"]["free_cash"] == "100"
        (fill,) = session.scalars(select(Fill).where(Fill.order_id == entry.id))
        assert (fill.price, fill.quantity, fill.fee, fill.fee_asset) == (
            FILL_PRICE, BOUGHT, Decimal("0.00000062"), "BTC",
        )  # fmt: skip
        stop = orders[stop_id]
        assert (stop.status, stop.type, stop.requested_price) == ("submitted", "stop_loss", None)
        assert session.get_one(Signal, setup.signal_id).status == "confirmed"
        assert events_of(session, entry.id) == ["order_filled"]
        assert events_of(session, stop.id) == ["order_submitted"]
        assert events_of(session, position.id) == ["position_opened"]
        assert events_of(session, setup.signal_id)[-1] == "signal_confirmed"
        filled_event = session.scalars(
            select(AuditEvent.payload).where(
                AuditEvent.entity_id == entry.id, AuditEvent.event_type == "order_filled"
            )
        ).one()
        assert (filled_event["reference_price"], filled_event["average_fill_price"]) == (
            "80000",
            "80012.5",
        )


def test_a_denied_entry_is_recorded_and_never_reaches_the_exchange_as_an_order(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 2, 9, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)

    # The shipped limits: live_trading_enabled = false, the kill switch.
    outcome = confirm(live_db, exchange, setup, limits=RiskLimits())

    assert isinstance(outcome, LiveEntryDenied)
    assert outcome.rule == "kill_switch"
    assert exchange.order_calls() == [("fetch_order", entry_client_order_id(setup.signal_id))]
    with live_db.begin() as session:
        signal = session.get_one(Signal, setup.signal_id)
        assert (signal.status, signal.decided_at) == ("rejected_by_risk", setup.confirm_time)
        order = session.scalars(select(Order).where(Order.signal_id == setup.signal_id)).one()
        assert (order.status, order.position_id, order.exchange_order_id) == (
            "rejected_by_risk", None, None,
        )  # fmt: skip
        assert order.risk_check_result is not None
        assert (order.risk_check_result["verdict"], order.risk_check_result["rule"]) == (
            "denied",
            "kill_switch",
        )
        assert events_of(session, order.id) == ["risk_rejected"]
        assert events_of(session, signal.id)[-1] == "signal_rejected_by_risk"
        assert not session.scalars(select(Position).where(Position.signal_id == signal.id)).all()


def test_a_second_confirm_returns_the_same_position_without_buying_again(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 2, 16, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)

    first = confirmed_position(live_db, exchange, setup)
    calls_after_first = len(exchange.calls)
    second = confirmed_position(live_db, exchange, setup)

    assert second.id == first.id
    assert exchange.calls[calls_after_first:] == []
    with live_db.begin() as session:
        assert (
            len(
                session.scalars(select(Position).where(Position.signal_id == setup.signal_id)).all()
            )
            == 1
        )


def crash_once_after_the_buy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process dies right after the exchange filled the buy, before anything commits."""
    record_entry = live._record_entry
    crashed: list[bool] = []

    def dying_record_entry(*arguments: Any, **keywords: Any) -> Position:
        if not crashed:
            crashed.append(True)
            raise RuntimeError("process died after the send")
        return record_entry(*arguments, **keywords)

    monkeypatch.setattr(live, "_record_entry", dying_record_entry)


def test_a_restart_after_the_send_reconciles_the_buy_from_the_exchange(
    live_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = live_setup(live_db, datetime(2026, 2, 23, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    crash_once_after_the_buy(monkeypatch)

    with pytest.raises(RuntimeError, match="process died"):
        confirm(live_db, exchange, setup)
    with live_db.begin() as session:
        assert session.get_one(Signal, setup.signal_id).status == "pending"
        assert not session.scalars(select(Order).where(Order.signal_id == setup.signal_id)).all()

    position = confirmed_position(live_db, exchange, setup)

    entry_id = entry_client_order_id(setup.signal_id)
    assert [call for call in exchange.order_calls() if call[0] == "place_market_buy"] == [
        ("place_market_buy", entry_id)
    ]
    assert (position.quantity, position.average_entry_price) == (POSITION_QUANTITY, FILL_PRICE)
    with live_db.begin() as session:
        entry = session.scalars(select(Order).where(Order.client_order_id == entry_id)).one()
        assert entry.risk_check_result is None
        payload = session.scalars(
            select(AuditEvent.payload).where(AuditEvent.entity_id == entry.id)
        ).one()
        assert payload["reconciled"] is True
        assert orders_of(session, position.id)[stop_client_order_id(position.id)].status == (
            "submitted"
        )


def test_an_expired_signal_whose_buy_reached_the_exchange_becomes_its_position(
    live_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = live_setup(live_db, datetime(2026, 3, 2, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    crash_once_after_the_buy(monkeypatch)
    with pytest.raises(RuntimeError, match="process died"):
        confirm(live_db, exchange, setup)
    never_sent_id = extra_live_signal(
        live_db, setup.strategy_id, setup.signal_candle_open - FOUR_HOURS
    )

    after_expiry = signal_expires_at(setup.signal_candle_open, "4h") + timedelta(hours=1)
    outcome = manage(live_db, exchange, after_expiry)

    # The signal that never reached the exchange expires, with the exchange checked first.
    assert (outcome.entries_reconciled, outcome.signals_expired) == (1, 1)
    assert ("fetch_order", entry_client_order_id(never_sent_id)) in exchange.calls
    with live_db.begin() as session:
        assert session.get_one(Signal, setup.signal_id).status == "confirmed"
        assert session.get_one(Signal, never_sent_id).status == "expired"
        position = session.scalars(
            select(Position).where(Position.signal_id == setup.signal_id)
        ).one()
        assert (position.status, position.quantity) == ("open", POSITION_QUANTITY)
        assert stop_client_order_id(position.id) in exchange.orders


def test_a_failed_stop_halts_entries_and_the_next_halted_pass_protects_the_position(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 3, 9, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    exchange.failures["place_stop_loss_sell"] = ExchangeError(
        "place_stop_loss_sell", {"symbol": "BTCUSDT"}, "request timed out"
    )

    with pytest.raises(LiveHaltSetError, match="request timed out"):
        confirm(live_db, exchange, setup)

    with live_db.begin() as session:
        position = session.scalars(
            select(Position).where(Position.signal_id == setup.signal_id)
        ).one()
        assert (position.status, position.quantity) == ("open", POSITION_QUANTITY)
        stop = orders_of(session, position.id)[stop_client_order_id(position.id)]
        assert (stop.status, stop.exchange_order_id) == ("failed", None)
        assert events_of(session, position.id) == ["position_opened", "live_position_unprotected"]
        (halt,) = active_live_halts(session)
        halt_payload = session.scalars(
            select(AuditEvent.payload).where(AuditEvent.entity_id == halt.id)
        ).one()
        assert halt_payload["stage"] == "protect"
        assert halt_payload["operation"] == "place_stop_loss_sell"
        assert halt_payload["position_id"] == str(position.id)
        position_id = position.id

    # Fix wave 1a: the halt stops entries, never protection. The very next pass, still
    # halted, finds the stop's intent unknown to the exchange and places a new stop.
    outcome = manage(live_db, exchange, setup.confirm_time + timedelta(minutes=10))

    assert outcome.halts == ()
    replacement_id = stop_client_order_id(position_id, 1)
    assert exchange.orders[replacement_id].result.status == "new"
    assert exchange.orders[replacement_id].result.requested_quantity == POSITION_QUANTITY
    with live_db.begin() as session:
        orders = orders_of(session, position_id)
        assert orders[stop_client_order_id(position_id)].status == "failed"
        assert orders[replacement_id].status == "submitted"
        intents = {
            intent.client_order_id: intent.outcome
            for intent in session.scalars(
                select(LiveOrderIntent).where(LiveOrderIntent.position_id == position_id)
            )
        }
        assert intents == {stop_client_order_id(position_id): "failed", replacement_id: "recorded"}
        # Only a human clears a halt; entries stay refused until then.
        assert len(active_live_halts(session)) == 1
    another_signal = extra_live_signal(
        live_db, setup.strategy_id, setup.signal_candle_open, symbol="ETHUSDT"
    )
    with pytest.raises(LiveHaltedError, match="resume-after-halt"), live_db() as session:
        confirm_live_signal(
            session, exchange, another_signal, now=setup.confirm_time, actor="user",
            limits=LIVE_LIMITS,
        )  # fmt: skip


def test_a_due_time_exit_cancels_the_stop_verifies_it_then_sells_at_the_market(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 3, 16, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    exchange.calls.clear()
    exchange.prices["BTCUSDT"] = Decimal("81000")

    outcome = manage(live_db, exchange, setup.max_holding_until + timedelta(minutes=1))

    stop_id = stop_client_order_id(position.id)
    exit_id = exit_client_order_id(position.id, "time")
    assert outcome.positions_closed == 1
    assert exchange.order_calls() == [
        ("fetch_order", stop_id),
        ("fetch_order", exit_id),
        ("fetch_order", stop_id),
        ("cancel_order", stop_id),
        ("fetch_order", stop_id),
        ("place_market_sell", exit_id),
    ]
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "time")
        assert closed.exit_candle_open_time == setup.max_holding_until
        # Exit fee 0.00061 * 81000 * 0.001 = 0.04941; pnl (81000 - 80012.5) * 0.00061 - fees.
        assert closed.fees_total == ENTRY_FEE_IN_USDT + Decimal("0.04941")
        assert closed.realized_pnl == Decimal("0.50335725")
        orders = orders_of(session, position.id)
        assert orders[stop_id].status == "canceled"
        assert (orders[exit_id].status, orders[exit_id].purpose) == ("filled", "exit_time")
        assert events_of(session, orders[stop_id].id) == ["order_submitted", "order_canceled"]
        assert events_of(session, position.id)[-1] == "position_closed"


def test_a_stop_filled_on_the_exchange_is_recorded_from_its_fill(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 3, 23, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    stop_id = stop_client_order_id(position.id)
    exchange.fill_stop(stop_id, Decimal("77500"))
    exchange.calls.clear()

    outcome = manage(live_db, exchange, setup.confirm_time + timedelta(hours=5))

    assert outcome.positions_closed == 1
    assert exchange.order_calls() == [("fetch_order", stop_id)]
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "stop")
        # The fill candle: the stop filled at the confirm moment, 3 minutes into it.
        assert closed.exit_candle_open_time == setup.signal_candle_open + FOUR_HOURS
        # Exit fee 0.00061 * 77500 * 0.001 = 0.0472750; (77500 - 80012.5) * 0.00061 = -1.5326250.
        assert closed.realized_pnl == Decimal("-1.5326250") - ENTRY_FEE_IN_USDT - Decimal(
            "0.0472750"
        )
        stop = orders_of(session, position.id)[stop_id]
        assert stop.status == "filled"
        (fill,) = session.scalars(select(Fill).where(Fill.order_id == stop.id))
        assert (fill.price, fill.fee_asset) == (Decimal("77500"), "USDT")


def test_a_stop_that_fills_while_being_canceled_is_recorded_and_not_sold_again(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 3, 30, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    exchange.fill_stop_on_cancel_at = Decimal("77600")
    exchange.calls.clear()

    outcome = manage(live_db, exchange, setup.max_holding_until + timedelta(minutes=1))

    stop_id = stop_client_order_id(position.id)
    assert outcome.positions_closed == 1
    assert exchange.order_calls() == [
        ("fetch_order", stop_id),
        ("fetch_order", exit_client_order_id(position.id, "time")),
        ("fetch_order", stop_id),
        ("cancel_order", stop_id),
        ("fetch_order", stop_id),
    ]
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "stop")
        assert orders_of(session, position.id)[stop_id].status == "filled"
        assert active_live_halts(session) == []


def binance_with_no_new_data() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])))


def test_a_halted_scanner_still_records_a_stop_fill_but_scans_the_live_strategy_only_after_resume(
    live_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = live_setup(live_db, datetime(2026, 4, 6, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    with live_db.begin() as session:
        for strategy in scanned_strategies(session):
            if strategy.id != setup.strategy_id:
                set_strategy_status(session, strategy.id, "paused", actor="user")
        set_live_halt(
            session, reason="operator check", context={"stage": "manual"},
            now=setup.confirm_time, actor="user",
        )  # fmt: skip
    exchange.fill_stop(stop_client_order_id(position.id), Decimal("77500"))
    exchange.calls.clear()
    pass_time = setup.confirm_time + timedelta(hours=1)
    settings = Settings(_env_file=None)

    with binance_with_no_new_data() as client:
        halted = run_scan(
            live_db, client, MARKET_CONFIG, settings, now=pass_time, exchange_adapter=exchange
        )

    # Protection and exits run while halted; the live strategy (new entries) does not.
    assert halted.live_positions_closed == 1
    assert (halted.strategies_evaluated, halted.live_signals_created) == (0, 0)
    # The one free-cash read is the pass's live equity snapshot (watching the money goes on
    # while halted); the live strategy's sizing estimate, which reads it too, never ran.
    assert exchange.calls.count(("free_balance", "USDT")) == 1
    assert not [call for call in exchange.calls if call[0] == "place_market_buy"]
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "stop")
        assert len(active_live_halts(session)) == 1

    monkeypatch.setattr(cli, "_connect_to_database", lambda database_url: live_db)
    cli.main(["live", "resume-after-halt", "--note", "exchange inspected"])

    with live_db.begin() as session:
        assert active_live_halts(session) == []
        (cleared,) = session.scalars(
            select(LiveHalt).where(LiveHalt.reason == "operator check")
        ).all()
        payload = session.scalars(
            select(AuditEvent.payload).where(
                AuditEvent.entity_id == cleared.id, AuditEvent.event_type == "live_halt_cleared"
            )
        ).one()
        assert payload["note"] == "exchange inspected"

    exchange.calls.clear()
    with binance_with_no_new_data() as client:
        resumed = run_scan(
            live_db,
            client,
            MARKET_CONFIG,
            settings,
            now=pass_time + timedelta(hours=1),
            exchange_adapter=exchange,
        )

    assert exchange.calls.count(("free_balance", "USDT")) == 2
    assert resumed.strategies_evaluated == 1
    with live_db.begin() as session:
        runs = session.scalars(
            select(ScannerRun.status)
            .where(ScannerRun.started_at.in_([pass_time, pass_time + timedelta(hours=1)]))
            .order_by(ScannerRun.started_at)
        ).all()
        assert list(runs) == ["ok", "ok"]


def test_a_pass_records_the_live_equity_and_an_exchange_failure_only_skips_the_point(
    live_db: sessionmaker[Session],
) -> None:
    """Disabled after the BUY, so the open position alone keeps live in play and the only
    free-cash read of a pass is the snapshot's. Dated before every other test's day: the
    risk check's entries-today count reaches forward in time."""
    setup = live_setup(live_db, datetime(2026, 1, 19, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    confirmed_position(live_db, exchange, setup)
    with live_db.begin() as session:
        for strategy in scanned_strategies(session):
            if strategy.id != setup.strategy_id:
                set_strategy_status(session, strategy.id, "paused", actor="user")
        disable_live_trading(session, setup.strategy_id, actor="user")
    pass_time = setup.confirm_time + timedelta(hours=1)
    settings = Settings(_env_file=None)

    with binance_with_no_new_data() as client:
        run_scan(live_db, client, MARKET_CONFIG, settings, now=pass_time, exchange_adapter=exchange)
        exchange.failures["free_balance"] = ExchangeError("free_balance", {}, "timeout")
        failed_read = run_scan(
            live_db,
            client,
            MARKET_CONFIG,
            settings,
            now=pass_time + timedelta(hours=1),
            exchange_adapter=exchange,
        )

    free_cash = Decimal(100) - BOUGHT * FILL_PRICE
    with live_db.begin() as session:
        (snapshot,) = session.scalars(
            select(AccountSnapshot).where(
                AccountSnapshot.mode == "live",
                AccountSnapshot.taken_at.in_([pass_time, pass_time + timedelta(hours=1)]),
            )
        )
        assert snapshot.taken_at == pass_time
        assert snapshot.total_value_usdt == free_cash + POSITION_QUANTITY * TICKER
        assert snapshot.balances == {"USDT": {"free": str(free_cash), "locked": "0"}}
        # Monitoring never halts: the failed read cost one curve point, nothing else.
        assert active_live_halts(session) == []
    assert failed_read.live_positions_closed == 0


def test_live_work_without_an_exchange_adapter_halts_the_live_side_of_the_pass(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 4, 13, tzinfo=UTC))
    with live_db.begin() as session:
        for strategy in scanned_strategies(session):
            if strategy.id != setup.strategy_id:
                set_strategy_status(session, strategy.id, "paused", actor="user")
    pass_time = setup.confirm_time

    with binance_with_no_new_data() as client, pytest.raises(LiveHaltSetError, match="adapter"):
        run_scan(live_db, client, MARKET_CONFIG, Settings(_env_file=None), now=pass_time)

    with live_db.begin() as session:
        assert len(active_live_halts(session)) == 1
        (run,) = session.scalars(select(ScannerRun).where(ScannerRun.started_at == pass_time))
        assert run.status == "failed"
        assert "adapter" in (run.error or "")


def test_only_one_strategy_may_be_live_enabled(live_db: sessionmaker[Session]) -> None:
    first = live_setup(live_db, datetime(2026, 4, 20, tzinfo=UTC))
    with live_db.begin() as session:
        hypothesis = create_hypothesis(
            session, source="human", title="second", rationale="r", success_criteria={}
        )
        second = add_strategy(session, hypothesis.id, SPEC.name, SPEC)
        set_strategy_status(session, second.id, "live", actor="user", paper_test=True)
        second_id = second.id
    with pytest.raises(LiveEnablementError, match="only one strategy"), live_db.begin() as session:
        enable_live_trading(session, second_id, actor="user")
    # The database refuses it as well, whoever writes the flag.
    with pytest.raises(IntegrityError), live_db.begin() as session:
        session.execute(update(Strategy).where(Strategy.id == second_id).values(live_enabled=True))
    with live_db.begin() as session:
        assert session.get_one(Strategy, first.strategy_id).live_enabled


def intents_by_client_order_id(session: Session) -> dict[str, LiveOrderIntent]:
    return {intent.client_order_id: intent for intent in session.scalars(select(LiveOrderIntent))}


def test_every_live_order_is_announced_by_a_committed_intent_before_it_is_sent(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 5, 4, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    seen_before_send: list[tuple[str, str | None]] = []

    def look_from_another_connection(client_order_id: str) -> None:
        # A separate session sees only what was committed before the exchange call.
        with live_db() as observer:
            intent = observer.scalars(
                select(LiveOrderIntent).where(LiveOrderIntent.client_order_id == client_order_id)
            ).one_or_none()
            seen_before_send.append(
                (client_order_id, None if intent is None else intent.outcome or "unresolved")
            )

    exchange.before_order_sent = look_from_another_connection
    position = confirmed_position(live_db, exchange, setup)
    manage(live_db, exchange, setup.max_holding_until + timedelta(minutes=1))

    entry_id = entry_client_order_id(setup.signal_id)
    stop_id = stop_client_order_id(position.id)
    exit_id = exit_client_order_id(position.id, "time")
    assert seen_before_send == [
        (entry_id, "unresolved"),
        (stop_id, "unresolved"),
        (exit_id, "unresolved"),
    ]
    with live_db.begin() as session:
        intents = intents_by_client_order_id(session)
        assert {client_order_id: intents[client_order_id].outcome for client_order_id in (
            entry_id, stop_id, exit_id
        )} == {entry_id: "recorded", stop_id: "recorded", exit_id: "recorded"}  # fmt: skip
        assert intents[entry_id].signal_id == setup.signal_id
        assert intents[exit_id].position_id == position.id
        assert events_of(session, intents[entry_id].id) == [
            "live_order_intent_created",
            "live_order_intent_resolved",
        ]


def test_a_crash_after_the_buy_is_found_by_the_next_pass_long_before_the_signal_expires(
    live_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = live_setup(live_db, datetime(2026, 5, 11, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    crash_once_after_the_buy(monkeypatch)
    with pytest.raises(RuntimeError, match="process died"):
        confirm(live_db, exchange, setup)

    # Minutes later, hours before the signal's expiry at the fill candle's close.
    next_pass = setup.confirm_time + timedelta(minutes=10)
    assert next_pass < signal_expires_at(setup.signal_candle_open, "4h") - timedelta(hours=3)
    outcome = manage(live_db, exchange, next_pass)

    assert (outcome.entries_reconciled, outcome.intents_resolved, outcome.halts) == (1, 1, ())
    with live_db.begin() as session:
        position = session.scalars(
            select(Position).where(Position.signal_id == setup.signal_id)
        ).one()
        assert (position.status, position.quantity) == ("open", POSITION_QUANTITY)
        intent = intents_by_client_order_id(session)[entry_client_order_id(setup.signal_id)]
        assert (intent.outcome, intent.resolved_at) == ("reconciled", next_pass)
        assert orders_of(session, position.id)[stop_client_order_id(position.id)].status == (
            "submitted"
        )
    assert [call for call in exchange.order_calls() if call[0] == "place_market_buy"] == [
        ("place_market_buy", entry_client_order_id(setup.signal_id))
    ]


def test_a_halted_pass_still_executes_a_due_exit_while_entries_stay_refused(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 5, 18, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    with live_db.begin() as session:
        set_live_halt(
            session, reason="operator check", context={"stage": "manual"},
            now=setup.confirm_time, actor="user",
        )  # fmt: skip

    outcome = manage(live_db, exchange, setup.max_holding_until + timedelta(minutes=1))

    assert (outcome.positions_closed, outcome.halts) == (1, ())
    assert ("place_market_sell", exit_client_order_id(position.id, "time")) in exchange.calls
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "time")
        assert len(active_live_halts(session)) == 1
    later_signal = extra_live_signal(
        live_db, setup.strategy_id, setup.signal_candle_open, symbol="ETHUSDT"
    )
    with pytest.raises(LiveHaltedError), live_db() as session:
        confirm_live_signal(
            session, exchange, later_signal, now=setup.confirm_time, actor="user",
            limits=LIVE_LIMITS,
        )  # fmt: skip


def recording_notifier(sent: list[str]) -> TelegramNotifier:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    return TelegramNotifier(
        bot_token=SecretStr("123:token"),
        chat_id="42",
        public_url=None,
        transport=httpx.MockTransport(handle),
    )


def test_an_order_the_engine_did_not_place_is_flagged_and_alerted_once_and_left_alone(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 5, 25, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    confirmed_position(live_db, exchange, setup)
    exchange.foreign_open_orders.append(
        OpenOrder(
            exchange_order_id=str(next(EXCHANGE_IDS)),
            client_order_id="web_9f8e7d6c",
            side="sell",
            order_type="LIMIT",
            status="new",
            requested_quantity=Decimal("0.0001"),
            filled_quantity=Decimal(0),
            limit_price=Decimal("90000"),
            stop_price=None,
            created_at=setup.confirm_time,
        )
    )

    first = manage(live_db, exchange, setup.confirm_time + timedelta(hours=1))
    second = manage(live_db, exchange, setup.confirm_time + timedelta(hours=2))

    assert [order.client_order_id for order in first.unknown_orders] == ["web_9f8e7d6c"]
    assert (second.unknown_orders, first.halts, second.halts) == ((), (), ())
    assert not [call for call in exchange.calls if call == ("cancel_order", "web_9f8e7d6c")]
    with live_db.begin() as session:
        (payload,) = session.scalars(
            select(AuditEvent.payload).where(AuditEvent.event_type == "live_unknown_order")
        ).all()
        assert (payload["client_order_id"], payload["side"], payload["symbol"]) == (
            "web_9f8e7d6c", "sell", "BTCUSDT",
        )  # fmt: skip
    sent: list[str] = []
    notify_live_pass(recording_notifier(sent), first)
    notify_live_pass(recording_notifier(sent), second)
    assert len(sent) == 1
    assert "Unknown order" in sent[0] and "web_9f8e7d6c" in sent[0]


def test_a_manual_sale_on_the_exchange_shrinks_then_closes_the_position_honestly(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 6, 1, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    first_stop = stop_client_order_id(position.id)
    # By hand on Binance: cancel the engine's stop (it locks the coins), sell 0.0003 BTC.
    exchange.clock = setup.confirm_time + timedelta(minutes=20)
    exchange.cancel_outside_the_engine(first_stop)
    exchange.sell_outside_the_engine("BTCUSDT", Decimal("0.0003"), Decimal("81000"))

    shrunk = manage(live_db, exchange, setup.confirm_time + timedelta(hours=1))

    # Holding 0.00061938 - 0.0003 = 0.00031938 BTC against the position's 0.00061: the
    # 0.00029062 shortfall leaves 0.00031 on the step, so 0.0003 counts as sold at 81000.
    # The sale's 0.0243 USDT fee is shared by the shortfall's part of it: 0.02354022.
    (reduction,) = shrunk.external_reductions
    assert (reduction.reduced_quantity, reduction.remaining_quantity, reduction.closed) == (
        Decimal("0.0003"), Decimal("0.00031"), False,
    )  # fmt: skip
    assert shrunk.halts == ()
    first_fee_share = Decimal("0.02354022")
    realized_after_first_sale = (
        (Decimal("81000") - FILL_PRICE) * Decimal("0.0003") - ENTRY_FEE_IN_USDT - first_fee_share
    )
    replacement = stop_client_order_id(position.id, 1)
    assert exchange.orders[replacement].result.status == "new"
    assert exchange.orders[replacement].result.requested_quantity == Decimal("0.00031")
    with live_db.begin() as session:
        stored = session.get_one(Position, position.id)
        assert (stored.status, stored.quantity) == ("open", Decimal("0.00031"))
        assert stored.realized_pnl == realized_after_first_sale
        assert stored.fees_total == ENTRY_FEE_IN_USDT + first_fee_share
        orders = orders_of(session, position.id)
        assert (orders[first_stop].status, orders[replacement].status) == ("canceled", "submitted")
        assert "live_externally_reduced" in events_of(session, position.id)

    exchange.clock = setup.confirm_time + timedelta(hours=1, minutes=30)
    exchange.cancel_outside_the_engine(replacement)
    exchange.sell_outside_the_engine("BTCUSDT", Decimal("0.00031"), Decimal("82000"))

    closed = manage(live_db, exchange, setup.confirm_time + timedelta(hours=2))

    # 0.00000938 BTC dust is left; the 0.00030062 shortfall closes the 0.00031 position at
    # 82000, with that share of the 0.02542 USDT fee: 0.02542 x 0.00030062 / 0.00031.
    (final,) = closed.external_reductions
    assert (final.reduced_quantity, final.remaining_quantity, final.closed) == (
        Decimal("0.00031"), Decimal(0), True,
    )  # fmt: skip
    second_fee_share = Decimal("0.02465084")
    with live_db.begin() as session:
        stored = session.get_one(Position, position.id)
        assert (stored.status, stored.exit_reason) == ("closed", "manual")
        assert stored.realized_pnl == (
            realized_after_first_sale
            + (Decimal("82000") - FILL_PRICE) * Decimal("0.00031")
            - second_fee_share
        )
        assert stored.fees_total == ENTRY_FEE_IN_USDT + first_fee_share + second_fee_share
        assert orders_of(session, position.id)[replacement].status == "canceled"
        assert events_of(session, position.id)[-2:] == [
            "live_externally_reduced",
            "position_closed",
        ]
        assert active_live_halts(session) == []


def test_a_partially_filled_entry_becomes_a_position_of_the_filled_part_without_a_halt(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 6, 8, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    exchange.partial_buy_fraction = Decimal("0.5")

    position = confirmed_position(live_db, exchange, setup)

    # Half of 0.00062 filled: 0.00031 less the 0.00000031 BTC fee, 0.00030 on the step.
    entry_id = entry_client_order_id(setup.signal_id)
    stop_id = stop_client_order_id(position.id)
    assert position.quantity == Decimal("0.00030")
    assert exchange.order_calls() == [
        ("fetch_order", entry_id),
        ("place_market_buy", entry_id),
        ("cancel_order", entry_id),
        ("fetch_order", entry_id),
        ("fetch_order", stop_id),
        ("place_stop_loss_sell", stop_id),
    ]
    assert exchange.orders[stop_id].result.requested_quantity == Decimal("0.00030")
    with live_db.begin() as session:
        assert intents_by_client_order_id(session)[entry_id].outcome == "partially_filled"
        opened = session.scalars(
            select(AuditEvent.payload).where(
                AuditEvent.entity_id == position.id, AuditEvent.event_type == "position_opened"
            )
        ).one()
        assert (opened["requested_quantity"], opened["filled_quantity"]) == ("0.00062", "0.00031")
        assert opened["partially_filled"] is True
        assert active_live_halts(session) == []


def advisory_lock_waiters(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        return (
            session.scalar(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            )
            or 0
        )


def wait_until(condition: Callable[[], bool], *, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_two_concurrent_confirmations_cannot_both_pass_the_account_limits(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 6, 15, tzinfo=UTC), spec=TWO_SYMBOL_SPEC)
    eth_signal = extra_live_signal(
        live_db, setup.strategy_id, setup.signal_candle_open, symbol="ETHUSDT"
    )
    with live_db.begin() as session:
        session.add(
            HotCandle(
                symbol="ETHUSDT", timeframe="4h", open_time=setup.signal_candle_open,
                open=Decimal("2100"), high=Decimal("2100"), low=Decimal("1990"),
                close=ETH_TICKER, volume=Decimal("1"),
            )
        )  # fmt: skip
    exchange = FakeExchange(clock=setup.confirm_time)
    one_entry_a_day = RiskLimits(live_trading_enabled=True, max_entries_per_day=1)
    first_buy_in_flight = threading.Event()
    release_first_buy = threading.Event()

    def hold_the_first_buy(client_order_id: str) -> None:
        if client_order_id == entry_client_order_id(setup.signal_id):
            first_buy_in_flight.set()
            release_first_buy.wait(timeout=10)

    exchange.before_order_sent = hold_the_first_buy
    outcomes: dict[str, Position | LiveEntryDenied | Exception] = {}

    def confirm_in_its_own_session(name: str, signal_id: uuid.UUID) -> None:
        with live_db() as session:
            try:
                outcomes[name] = confirm_live_signal(
                    session, exchange, signal_id, now=setup.confirm_time, actor="user",
                    limits=one_entry_a_day,
                )  # fmt: skip
            except Exception as error:  # surfaced by the assertions below
                outcomes[name] = error

    first = threading.Thread(target=confirm_in_its_own_session, args=("btc", setup.signal_id))
    second = threading.Thread(target=confirm_in_its_own_session, args=("eth", eth_signal))
    first.start()
    assert first_buy_in_flight.wait(timeout=10)
    second.start()
    second_waited_for_the_lock = (
        wait_until(
            lambda: advisory_lock_waiters(live_db) > 0 or not second.is_alive(), timeout_seconds=10
        )
        and second.is_alive()
    )
    release_first_buy.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert second_waited_for_the_lock
    assert isinstance(outcomes["btc"], Position), outcomes["btc"]
    assert isinstance(outcomes["eth"], LiveEntryDenied), outcomes["eth"]
    assert outcomes["eth"].rule == "entries_per_day"
    assert [call for call in exchange.calls if call[0] == "place_market_buy"] == [
        ("place_market_buy", entry_client_order_id(setup.signal_id))
    ]


def test_live_status_reconciles_an_entry_that_crashed_after_its_buy(
    live_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = live_setup(live_db, datetime(2026, 6, 22, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    crash_once_after_the_buy(monkeypatch)
    with pytest.raises(RuntimeError, match="process died"):
        confirm(live_db, exchange, setup)
    monkeypatch.setattr(cli, "_connect_to_database", lambda database_url: live_db)
    monkeypatch.setattr(cli, "_exchange_adapter_or_none", lambda settings: exchange)

    cli.main(["live", "status"])

    with live_db.begin() as session:
        position = session.scalars(
            select(Position).where(Position.signal_id == setup.signal_id)
        ).one()
        assert position.status == "open"
        intent = intents_by_client_order_id(session)[entry_client_order_id(setup.signal_id)]
        assert intent.outcome == "reconciled"
    assert exchange.orders[stop_client_order_id(position.id)].result.status == "new"


def test_a_gap_through_the_stop_still_fills_the_stop_market_sell(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 7, 6, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    stop_id = stop_client_order_id(position.id)
    # The market gaps from 80000 to 75000, 2387 below the 77612.12 stop: a stop-limit
    # would be left resting under the market; the stop-market sells at 75000.
    exchange.clock = setup.confirm_time + timedelta(minutes=30)
    exchange.move_price("BTCUSDT", Decimal("75000"))
    assert exchange.orders[stop_id].result.status == "filled"

    outcome = manage(live_db, exchange, setup.confirm_time + timedelta(hours=1))

    assert (outcome.positions_closed, outcome.halts) == (1, ())
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "stop")
        stop = orders_of(session, position.id)[stop_id]
        assert (stop.status, stop.type) == ("filled", "stop_loss")
        (fill,) = session.scalars(select(Fill).where(Fill.order_id == stop.id))
        assert (fill.price, fill.quantity) == (Decimal("75000"), POSITION_QUANTITY)


def test_a_symbol_refusing_the_stop_market_gets_a_wider_stop_limit_without_a_halt(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 7, 13, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    exchange.stop_market_unsupported.add("BTCUSDT")

    with capture_logs() as logs:
        position = confirmed_position(live_db, exchange, setup)

    stop_id = stop_client_order_id(position.id)
    # Nothing was placed under the refused id, so the fallback reuses it.
    assert exchange.order_calls()[-3:] == [
        ("fetch_order", stop_id),
        ("place_stop_loss_sell", stop_id),
        ("place_stop_loss_limit_sell", stop_id),
    ]
    resting = exchange.orders[stop_id].result
    assert (resting.status, resting.stop_price, resting.limit_price) == (
        "new", STOP_PRICE, FALLBACK_LIMIT_PRICE,
    )  # fmt: skip
    assert [
        log["client_order_id"] for log in logs if log["event"] == "stop_market_unsupported"
    ] == [stop_id]
    with live_db.begin() as session:
        stop = orders_of(session, position.id)[stop_id]
        assert (stop.status, stop.type, stop.requested_price) == (
            "submitted", "stop_loss_limit", FALLBACK_LIMIT_PRICE,
        )  # fmt: skip
        assert intents_by_client_order_id(session)[stop_id].outcome == "recorded"
        assert active_live_halts(session) == []


@pytest.mark.parametrize("still_open", [False, True], ids=["expired-in-part", "resting-in-part"])
def test_a_partly_filled_stop_shrinks_the_position_and_protects_the_rest_without_a_halt(
    live_db: sessionmaker[Session], still_open: bool
) -> None:
    setup = live_setup(live_db, datetime(2026, 7, 20 + (7 if still_open else 0), tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    first_stop = stop_client_order_id(position.id)
    exchange.clock = setup.confirm_time + timedelta(minutes=30)
    exchange.fill_stop_in_part(
        first_stop, Decimal("0.0003"), Decimal("77600"), still_open=still_open
    )
    # The market recovers above the stop, so the rest can be protected again.
    exchange.prices["BTCUSDT"] = Decimal("78000")

    with capture_logs() as logs:
        shrunk = manage(live_db, exchange, setup.confirm_time + timedelta(hours=1))

    assert (shrunk.positions_closed, shrunk.halts, shrunk.external_reductions) == (0, (), ())
    replacement = stop_client_order_id(position.id, 1)
    assert exchange.orders[replacement].result.status == "new"
    assert exchange.orders[replacement].result.requested_quantity == Decimal("0.00031")
    if still_open:
        assert ("cancel_order", first_stop) in exchange.calls
    assert [log["event"] for log in logs].count("live_stop_partially_filled") == 1
    # Sold 0.0003 at 77600, fee 0.0003 x 77600 x 0.001 = 0.02328 USDT.
    partial_fee = Decimal("0.02328")
    realized_after_part = (
        (Decimal("77600") - FILL_PRICE) * Decimal("0.0003") - ENTRY_FEE_IN_USDT - partial_fee
    )
    with live_db.begin() as session:
        stored = session.get_one(Position, position.id)
        assert (stored.status, stored.quantity) == ("open", Decimal("0.00031"))
        assert stored.realized_pnl == realized_after_part
        assert stored.fees_total == ENTRY_FEE_IN_USDT + partial_fee
        orders = orders_of(session, position.id)
        assert (orders[first_stop].status, orders[replacement].status) == ("canceled", "submitted")
        (part_fill,) = session.scalars(select(Fill).where(Fill.order_id == orders[first_stop].id))
        assert (part_fill.price, part_fill.quantity) == (Decimal("77600"), Decimal("0.0003"))
        assert "live_stop_partially_filled" in events_of(session, position.id)
        assert intents_by_client_order_id(session)[replacement].outcome == "recorded"
        assert active_live_halts(session) == []

    exchange.clock = setup.confirm_time + timedelta(hours=1, minutes=30)
    exchange.fill_stop(replacement, Decimal("77500"))
    closed = manage(live_db, exchange, setup.confirm_time + timedelta(hours=2))

    assert (closed.positions_closed, closed.halts) == (1, ())
    with live_db.begin() as session:
        stored = session.get_one(Position, position.id)
        assert (stored.status, stored.exit_reason) == ("closed", "stop")
        # The rest: 0.00031 at 77500, fee 0.00031 x 77500 x 0.001 = 0.024025 USDT.
        assert stored.realized_pnl == (
            realized_after_part
            + (Decimal("77500") - FILL_PRICE) * Decimal("0.00031")
            - Decimal("0.024025")
        )


def test_a_market_already_through_the_stop_is_sold_at_once_instead_of_left_unprotected(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 8, 3, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    first_stop = stop_client_order_id(position.id)
    # The stop disappears (canceled by hand) and the market falls through its price.
    exchange.cancel_outside_the_engine(first_stop)
    exchange.prices["BTCUSDT"] = Decimal("77000")

    outcome = manage(live_db, exchange, setup.confirm_time + timedelta(hours=1))

    replacement = stop_client_order_id(position.id, 1)
    exit_id = exit_client_order_id(position.id, "stop")
    assert (outcome.positions_closed, outcome.halts) == (1, ())
    assert replacement not in exchange.orders
    assert exchange.orders[exit_id].result.status == "filled"
    with live_db.begin() as session:
        closed = session.get_one(Position, position.id)
        assert (closed.status, closed.exit_reason) == ("closed", "stop")
        assert closed.exit_candle_open_time == setup.signal_candle_open + FOUR_HOURS
        intents = intents_by_client_order_id(session)
        assert (intents[replacement].outcome, intents[exit_id].outcome) == ("failed", "recorded")
        assert active_live_halts(session) == []


def test_a_live_fill_candle_is_judged_on_its_post_entry_minutes_only(
    live_db: sessionmaker[Session],
) -> None:
    setup = live_setup(live_db, datetime(2026, 8, 10, tzinfo=UTC))
    exchange = FakeExchange(clock=setup.confirm_time)
    position = confirmed_position(live_db, exchange, setup)
    fill_candle_open = setup.signal_candle_open + FOUR_HOURS
    with live_db.begin() as session:
        # The fill candle's 77000 low (under the 77612.12 stop) printed in its first
        # 3 minutes, before the BUY; the market never came back down to the stop.
        session.add(
            HotCandle(
                symbol="BTCUSDT", timeframe="4h", open_time=fill_candle_open,
                open=Decimal("79000"), high=Decimal("80500"), low=Decimal("77000"),
                close=Decimal("80100"), volume=Decimal("1"),
            )
        )  # fmt: skip
    asked: list[tuple[str, datetime, datetime]] = []

    def post_entry_minutes(symbol: str, start: datetime, end: datetime) -> CandlePrices:
        asked.append((symbol, start, end))
        return CandlePrices(Decimal("80000"), Decimal("80500"), Decimal("79800"), Decimal("80100"))

    outcome = manage(
        live_db, exchange, fill_candle_open + FOUR_HOURS + timedelta(minutes=1), post_entry_minutes
    )

    assert asked == [("BTCUSDT", setup.confirm_time, fill_candle_open + FOUR_HOURS)]
    assert (outcome.positions_closed, outcome.halts) == (0, ())
    assert not [call for call in exchange.calls if call[0] == "place_market_sell"]
    with live_db.begin() as session:
        assert session.get_one(Position, position.id).status == "open"


def test_a_small_account_trades_at_the_order_cap_instead_of_being_denied(
    live_db: sessionmaker[Session],
) -> None:
    pilot_spec = SPEC.model_copy(update={"equity_fraction": 0.2})
    setup = live_setup(live_db, datetime(2026, 8, 17, tzinfo=UTC), spec=pilot_spec)
    # Example: a $300 account x 0.2 = $60 proposed against the $50 max_order_notional_usdt,
    # 0.00074 BTC = $59.20 at the 80000 ticker, which the risk engine denied.
    exchange = FakeExchange(free_usdt=Decimal("300"), clock=setup.confirm_time)

    position = confirmed_position(live_db, exchange, setup)

    entry_id = entry_client_order_id(setup.signal_id)
    assert ("place_market_buy", entry_id) in exchange.calls
    with live_db.begin() as session:
        entry = orders_of(session, position.id)[entry_id]
        assert entry.risk_check_result is not None
        assert entry.risk_check_result["verdict"] == "allowed"
        # 50 / 80000 = 0.000625 -> 0.00062 on the step: $49.60, inside the cap.
        assert entry.requested_quantity == Decimal("0.00062")
        assert entry.risk_check_result["request"]["notional"] == "49.60000"


def test_the_order_cap_only_ever_lowers_the_fraction_size() -> None:
    step = BTCUSDT_FILTERS.quantity_step
    fraction = Decimal("0.2")
    unbounded = Decimal("1000000")
    # $300: the fraction buys $59.20, the cap $49.60.
    assert live_entry_quantity(Decimal("300"), fraction, TICKER, step, unbounded) == Decimal(
        "0.00074"
    )
    assert live_entry_quantity(Decimal("300"), fraction, TICKER, step, Decimal("50")) == Decimal(
        "0.00062"
    )
    # $100: the fraction's $20 is under the cap, which changes nothing.
    assert live_entry_quantity(Decimal("100"), fraction, TICKER, step, Decimal("50")) == (
        live_entry_quantity(Decimal("100"), fraction, TICKER, step, unbounded)
    )
    # The live proposal shown to the human is capped the same way; paper proposals are not.
    pilot_spec = SPEC.model_copy(update={"equity_fraction": 0.2})
    capped = build_signal_draft(
        pilot_spec, symbol="BTCUSDT", signal_candle_open_time=datetime(2026, 8, 17, tzinfo=UTC),
        reference_price=TICKER, account_equity=Decimal("300"), max_order_notional=Decimal("50"),
    )  # fmt: skip
    uncapped = build_signal_draft(
        pilot_spec, symbol="BTCUSDT", signal_candle_open_time=datetime(2026, 8, 17, tzinfo=UTC),
        reference_price=TICKER, account_equity=Decimal("300"),
    )  # fmt: skip
    assert capped.proposed_notional <= Decimal("50") < uncapped.proposed_notional
