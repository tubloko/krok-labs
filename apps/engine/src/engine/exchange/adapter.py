"""The exchange behind one interface: the only module allowed to call ccxt (CONTRIBUTING.md).

ExchangeAdapter is the interface the live order lifecycle depends on; BinanceSpotAdapter
implements it on ccxt's binance client. It talks to Binance's raw spot REST endpoints
through ccxt's implicit API (signing, rate limiting, testnet URLs and error mapping stay
ccxt's job) instead of the unified order methods, because the raw endpoints exchange
decimal strings: every amount crosses this boundary as str -> Decimal, never as a float
(domain rule 1).

Every failure leaves as ExchangeError carrying the operation and its arguments (never the
credentials). Nothing here retries: the caller records, halts and alerts (domain rule 11).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal, Protocol, TypeVar

import ccxt

from engine.settings import Settings
from engine.utc import datetime_from_milliseconds, milliseconds_from_datetime

OrderStatus = Literal["new", "partially_filled", "filled", "canceled", "rejected", "expired"]
# No further fill can happen to an order in one of these.
TERMINAL_ORDER_STATUSES: Final[frozenset[OrderStatus]] = frozenset(
    {"filled", "canceled", "rejected", "expired"}
)
BINANCE_ORDER_STATUSES: Final[Mapping[str, OrderStatus]] = {
    "NEW": "new",
    "PARTIALLY_FILLED": "partially_filled",
    "FILLED": "filled",
    "CANCELED": "canceled",
    "REJECTED": "rejected",
    "EXPIRED": "expired",
    "EXPIRED_IN_MATCH": "expired",
}
# Binance's "Unknown order sent." on a cancel: the order is filled, canceled or unknown.
BINANCE_CANCEL_REJECTED_CODE: Final = '"code":-2011'
# Binance's rejections of an order type on a symbol ("Stop loss orders are not supported for
# this symbol.", "Market orders are not supported for this symbol.", -1014 "Unsupported
# order combination.") and of a stop whose price the market has already crossed.
BINANCE_ORDER_TYPE_UNSUPPORTED_MESSAGES: Final = (
    "not supported for this symbol",
    "Unsupported order combination",
)
BINANCE_STOP_WOULD_TRIGGER_MESSAGE: Final = "would trigger immediately"
# GET /api/v3/myTrades answers at most this many rows and spans at most 24 hours per call.
MY_TRADES_PAGE_LIMIT: Final = 1000
MY_TRADES_WINDOW: Final = timedelta(hours=24)

ResultType = TypeVar("ResultType")


class ExchangeError(Exception):
    """An exchange call that failed or answered something this adapter cannot read."""

    def __init__(
        self,
        operation: str,
        arguments: Mapping[str, str],
        message: str,
        *,
        cause_type: str | None = None,
    ) -> None:
        self.operation = operation
        self.arguments = dict(arguments)
        self.message = message
        self.cause_type = cause_type
        rendered = ", ".join(f"{name}={value}" for name, value in self.arguments.items())
        super().__init__(f"{operation}({rendered}) failed: {message}")

    def context(self) -> dict[str, Any]:
        """For audit payloads: what was attempted and how it failed."""
        return {
            "operation": self.operation,
            "arguments": self.arguments,
            "error": self.message,
            "error_type": self.cause_type,
        }


class OrderNotOpenError(ExchangeError):
    """A cancel the exchange refused because the order is not open (filled, gone, unknown)."""


class OrderTypeUnsupportedError(ExchangeError):
    """The exchange refused the order type for this symbol; nothing was placed."""


class StopWouldTriggerError(ExchangeError):
    """A stop refused because the market is already at or through its stop price; nothing
    was placed."""


class ExchangeConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class SymbolFilters:
    symbol: str
    base_asset: str
    quote_asset: str
    minimum_notional: Decimal
    quantity_step: Decimal
    price_step: Decimal


@dataclass(frozen=True)
class TradeFill:
    trade_id: str
    price: Decimal
    quantity: Decimal
    fee_amount: Decimal
    fee_asset: str
    executed_at: datetime


@dataclass(frozen=True)
class OrderResult:
    """The exchange's account of one order, amounts as the exchange reported them.

    fee_amount is in fee_asset (None while nothing filled); a buy without BNB pays its fee
    in the base asset, so the quantity received is filled_quantity - fee_amount then.
    limit_price and stop_price are None for a market order.
    """

    exchange_order_id: str
    client_order_id: str
    status: OrderStatus
    requested_quantity: Decimal
    filled_quantity: Decimal
    average_fill_price: Decimal | None
    fee_amount: Decimal
    fee_asset: str | None
    limit_price: Decimal | None
    stop_price: Decimal | None
    exchange_timestamp_milliseconds: int
    trades: tuple[TradeFill, ...]

    @property
    def timestamp(self) -> datetime:
        return datetime_from_milliseconds(self.exchange_timestamp_milliseconds)


OrderSide = Literal["buy", "sell"]


@dataclass(frozen=True)
class OpenOrder:
    """An order resting on the exchange, whoever placed it."""

    exchange_order_id: str
    client_order_id: str
    side: OrderSide
    order_type: str
    status: OrderStatus
    requested_quantity: Decimal
    filled_quantity: Decimal
    limit_price: Decimal | None
    stop_price: Decimal | None
    created_at: datetime


@dataclass(frozen=True)
class AccountTrade:
    """One fill on the account, whoever placed its order; the fee is in fee_asset."""

    trade_id: str
    exchange_order_id: str
    side: OrderSide
    price: Decimal
    quantity: Decimal
    fee_amount: Decimal
    fee_asset: str
    executed_at: datetime


@dataclass(frozen=True)
class AssetBalance:
    free: Decimal
    # Held by resting orders (a stop locks the base quantity it would sell).
    locked: Decimal

    @property
    def total(self) -> Decimal:
        return self.free + self.locked


class ExchangeAdapter(Protocol):
    def symbol_filters(self, symbol: str) -> SymbolFilters: ...

    def free_balance(self, asset: str) -> Decimal: ...

    def ticker_price(self, symbol: str) -> Decimal: ...

    def place_market_buy(
        self, symbol: str, quantity: Decimal, client_order_id: str
    ) -> OrderResult: ...

    def place_stop_loss_sell(
        self, symbol: str, quantity: Decimal, stop_price: Decimal, client_order_id: str
    ) -> OrderResult:
        """A stop-market sell: at the stop price it sells at the market, so a gap through
        the stop still fills. Raises OrderTypeUnsupportedError when the symbol does not
        take it, StopWouldTriggerError when the market is already at or below stop_price."""
        ...

    def place_stop_loss_limit_sell(
        self,
        symbol: str,
        quantity: Decimal,
        stop_price: Decimal,
        limit_price: Decimal,
        client_order_id: str,
    ) -> OrderResult:
        """The fallback stop: at the stop price it rests a limit sell at limit_price. Raises
        like place_stop_loss_sell."""
        ...

    def place_market_sell(
        self, symbol: str, quantity: Decimal, client_order_id: str
    ) -> OrderResult: ...

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        """Raises OrderNotOpenError when the order is no longer open (or never existed)."""
        ...

    def fetch_order(self, symbol: str, client_order_id: str) -> OrderResult | None:
        """None when the exchange does not know the client order id."""
        ...

    def list_open_orders(self, symbol: str) -> list[OpenOrder]:
        """Every order resting on the symbol, ours or not."""
        ...

    def list_my_trades(self, symbol: str, since: datetime) -> list[AccountTrade]:
        """Every fill on the symbol executed at or after since, oldest first, ours or not."""
        ...

    def asset_balance(self, asset: str) -> AssetBalance: ...


class BinanceSpotAdapter:
    def __init__(
        self,
        exchange: Any,
        *,
        secrets: Sequence[str] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.exchange = exchange
        self._secrets = tuple(secret for secret in secrets if secret)
        self._filters: dict[str, SymbolFilters] = {}
        self._clock = clock

    def symbol_filters(self, symbol: str) -> SymbolFilters:
        cached = self._filters.get(symbol)
        if cached is not None:
            return cached
        filters = self._call(
            "symbol_filters",
            {"symbol": symbol},
            lambda: _parse_symbol_filters(
                symbol, self.exchange.public_get_exchangeinfo({"symbol": symbol})
            ),
        )
        self._filters[symbol] = filters
        return filters

    def free_balance(self, asset: str) -> Decimal:
        def read() -> Decimal:
            account = self.exchange.private_get_account({"omitZeroBalances": "true"})
            for balance in account["balances"]:
                if balance["asset"] == asset:
                    return _decimal(balance["free"])
            return Decimal(0)

        return self._call("free_balance", {"asset": asset}, read)

    def asset_balance(self, asset: str) -> AssetBalance:
        def read() -> AssetBalance:
            account = self.exchange.private_get_account({"omitZeroBalances": "true"})
            for balance in account["balances"]:
                if balance["asset"] == asset:
                    return AssetBalance(_decimal(balance["free"]), _decimal(balance["locked"]))
            return AssetBalance(Decimal(0), Decimal(0))

        return self._call("asset_balance", {"asset": asset}, read)

    def list_open_orders(self, symbol: str) -> list[OpenOrder]:
        return self._call(
            "list_open_orders",
            {"symbol": symbol},
            lambda: [
                _parse_open_order(raw)
                for raw in self.exchange.private_get_openorders({"symbol": symbol})
            ],
        )

    def list_my_trades(self, symbol: str, since: datetime) -> list[AccountTrade]:
        """Read in 24-hour windows (the endpoint's limit); a full page is refused rather
        than silently truncated."""
        arguments = {"symbol": symbol, "since": since.isoformat()}

        def read() -> list[AccountTrade]:
            trades: list[AccountTrade] = []
            window_start = since
            now = self._clock()
            while window_start <= now:
                window_end = min(window_start + MY_TRADES_WINDOW - timedelta(milliseconds=1), now)
                rows = self.exchange.private_get_mytrades(
                    {
                        "symbol": symbol,
                        "startTime": str(milliseconds_from_datetime(window_start)),
                        "endTime": str(milliseconds_from_datetime(window_end)),
                        "limit": str(MY_TRADES_PAGE_LIMIT),
                    }
                )
                if len(rows) >= MY_TRADES_PAGE_LIMIT:
                    raise ValueError(
                        f"{len(rows)} trades between {window_start.isoformat()} and"
                        f" {window_end.isoformat()}: a full page may be truncated"
                    )
                trades.extend(_parse_account_trade(row) for row in rows)
                window_start = window_end + timedelta(milliseconds=1)
            return sorted(trades, key=lambda trade: (trade.executed_at, trade.trade_id))

        return self._call("list_my_trades", arguments, read)

    def ticker_price(self, symbol: str) -> Decimal:
        return self._call(
            "ticker_price",
            {"symbol": symbol},
            lambda: _decimal(self.exchange.public_get_ticker_price({"symbol": symbol})["price"]),
        )

    def place_market_buy(self, symbol: str, quantity: Decimal, client_order_id: str) -> OrderResult:
        return self._place_market_order(
            "place_market_buy", "BUY", symbol, quantity, client_order_id
        )

    def place_market_sell(
        self, symbol: str, quantity: Decimal, client_order_id: str
    ) -> OrderResult:
        return self._place_market_order(
            "place_market_sell", "SELL", symbol, quantity, client_order_id
        )

    def place_stop_loss_sell(
        self, symbol: str, quantity: Decimal, stop_price: Decimal, client_order_id: str
    ) -> OrderResult:
        request = {
            "symbol": symbol,
            "side": "SELL",
            "type": "STOP_LOSS",
            "quantity": _plain(quantity),
            "stopPrice": _plain(stop_price),
            "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL",
        }
        return self._place_stop("place_stop_loss_sell", request)

    def place_stop_loss_limit_sell(
        self,
        symbol: str,
        quantity: Decimal,
        stop_price: Decimal,
        limit_price: Decimal,
        client_order_id: str,
    ) -> OrderResult:
        request = {
            "symbol": symbol,
            "side": "SELL",
            "type": "STOP_LOSS_LIMIT",
            "timeInForce": "GTC",
            "quantity": _plain(quantity),
            "price": _plain(limit_price),
            "stopPrice": _plain(stop_price),
            "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL",
        }
        return self._place_stop("place_stop_loss_limit_sell", request)

    def _place_stop(self, operation: str, request: Mapping[str, str]) -> OrderResult:
        try:
            return self._call(
                operation,
                request,
                lambda: _parse_order(self.exchange.private_post_order(dict(request)), trades=None),
            )
        except ExchangeError as error:
            if any(text in error.message for text in BINANCE_ORDER_TYPE_UNSUPPORTED_MESSAGES):
                raise OrderTypeUnsupportedError(
                    operation, request, error.message, cause_type=error.cause_type
                ) from error
            if BINANCE_STOP_WOULD_TRIGGER_MESSAGE in error.message:
                raise StopWouldTriggerError(
                    operation, request, error.message, cause_type=error.cause_type
                ) from error
            raise

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        arguments = {"symbol": symbol, "client_order_id": client_order_id}
        try:
            self._call(
                "cancel_order",
                arguments,
                lambda: self.exchange.private_delete_order(
                    {"symbol": symbol, "origClientOrderId": client_order_id}
                ),
            )
        except ExchangeError as error:
            if error.cause_type == "OrderNotFound" or BINANCE_CANCEL_REJECTED_CODE in error.message:
                raise OrderNotOpenError(
                    "cancel_order", arguments, error.message, cause_type=error.cause_type
                ) from error
            raise

    def fetch_order(self, symbol: str, client_order_id: str) -> OrderResult | None:
        arguments = {"symbol": symbol, "client_order_id": client_order_id}

        def read() -> OrderResult | None:
            try:
                raw = self.exchange.private_get_order(
                    {"symbol": symbol, "origClientOrderId": client_order_id}
                )
            except ccxt.OrderNotFound:
                return None
            trades: list[Any] = []
            if _decimal(raw["executedQty"]) > 0:
                trades = self.exchange.private_get_mytrades(
                    {"symbol": symbol, "orderId": str(raw["orderId"])}
                )
            return _parse_order(raw, trades=trades)

        return self._call("fetch_order", arguments, read)

    def _place_market_order(
        self,
        operation: str,
        side: Literal["BUY", "SELL"],
        symbol: str,
        quantity: Decimal,
        client_order_id: str,
    ) -> OrderResult:
        request = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": _plain(quantity),
            "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL",
        }
        return self._call(
            operation,
            request,
            lambda: _parse_order(self.exchange.private_post_order(request), trades=None),
        )

    def _call(
        self, operation: str, arguments: Mapping[str, str], request: Callable[[], ResultType]
    ) -> ResultType:
        try:
            return request()
        except ccxt.BaseError as error:
            raise ExchangeError(
                operation, arguments, self._scrubbed(str(error)), cause_type=type(error).__name__
            ) from error
        # A response this adapter cannot read is as unknown as a failed call.
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError) as error:
            raise ExchangeError(
                operation,
                arguments,
                f"unreadable exchange response: {self._scrubbed(repr(error))}",
                cause_type=type(error).__name__,
            ) from error

    def _scrubbed(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text


def create_binance_adapter(settings: Settings) -> BinanceSpotAdapter:
    """Testnet unless KROK_BINANCE_TESTNET is explicitly false (it ships true)."""
    if settings.binance_api_key is None or settings.binance_api_secret is None:
        raise ExchangeConfigurationError(
            "KROK_BINANCE_API_KEY and KROK_BINANCE_API_SECRET must be set for live trading"
        )
    api_key = settings.binance_api_key.get_secret_value()
    api_secret = settings.binance_api_secret.get_secret_value()
    exchange = ccxt.binance(
        {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        }
    )
    if settings.binance_testnet:
        exchange.set_sandbox_mode(True)
    return BinanceSpotAdapter(exchange, secrets=(api_key, api_secret))


def _parse_symbol_filters(symbol: str, exchange_info: Mapping[str, Any]) -> SymbolFilters:
    (market,) = [entry for entry in exchange_info["symbols"] if entry["symbol"] == symbol]
    filters = {entry["filterType"]: entry for entry in market["filters"]}
    notional_filter = filters.get("NOTIONAL") or filters["MIN_NOTIONAL"]
    return SymbolFilters(
        symbol=symbol,
        base_asset=market["baseAsset"],
        quote_asset=market["quoteAsset"],
        minimum_notional=_decimal(notional_filter["minNotional"]),
        quantity_step=_decimal(filters["LOT_SIZE"]["stepSize"]),
        price_step=_decimal(filters["PRICE_FILTER"]["tickSize"]),
    )


def _parse_order(
    raw: Mapping[str, Any], *, trades: Sequence[Mapping[str, Any]] | None
) -> OrderResult:
    """trades None: the fills inline in an order response; else myTrades rows of the order."""
    status = BINANCE_ORDER_STATUSES.get(str(raw["status"]))
    if status is None:
        raise ValueError(f"unknown Binance order status {raw['status']!r}")
    timestamp = raw.get("transactTime") or raw.get("updateTime") or raw["time"]
    timestamp_milliseconds = int(timestamp)
    if trades is None:
        parsed_trades = tuple(
            TradeFill(
                trade_id=str(fill["tradeId"]),
                price=_decimal(fill["price"]),
                quantity=_decimal(fill["qty"]),
                fee_amount=_decimal(fill["commission"]),
                fee_asset=str(fill["commissionAsset"]),
                executed_at=datetime_from_milliseconds(timestamp_milliseconds),
            )
            for fill in raw.get("fills", [])
        )
    else:
        parsed_trades = tuple(
            TradeFill(
                trade_id=str(trade["id"]),
                price=_decimal(trade["price"]),
                quantity=_decimal(trade["qty"]),
                fee_amount=_decimal(trade["commission"]),
                fee_asset=str(trade["commissionAsset"]),
                executed_at=datetime_from_milliseconds(int(trade["time"])),
            )
            for trade in trades
        )
    fee_assets = {trade.fee_asset for trade in parsed_trades}
    if len(fee_assets) > 1:
        raise ValueError(f"order {raw['clientOrderId']} paid fees in several assets {fee_assets}")
    filled_quantity = _decimal(raw["executedQty"])
    quote_quantity = _decimal(raw["cummulativeQuoteQty"])
    return OrderResult(
        exchange_order_id=str(raw["orderId"]),
        client_order_id=str(raw["clientOrderId"]),
        status=status,
        requested_quantity=_decimal(raw["origQty"]),
        filled_quantity=filled_quantity,
        average_fill_price=quote_quantity / filled_quantity if filled_quantity > 0 else None,
        fee_amount=sum((trade.fee_amount for trade in parsed_trades), Decimal(0)),
        fee_asset=fee_assets.pop() if fee_assets else None,
        limit_price=_positive_or_none(raw.get("price")),
        stop_price=_positive_or_none(raw.get("stopPrice")),
        exchange_timestamp_milliseconds=timestamp_milliseconds,
        trades=parsed_trades,
    )


def _parse_open_order(raw: Mapping[str, Any]) -> OpenOrder:
    status = BINANCE_ORDER_STATUSES.get(str(raw["status"]))
    if status is None:
        raise ValueError(f"unknown Binance order status {raw['status']!r}")
    return OpenOrder(
        exchange_order_id=str(raw["orderId"]),
        client_order_id=str(raw["clientOrderId"]),
        side=_side(raw["side"]),
        order_type=str(raw["type"]),
        status=status,
        requested_quantity=_decimal(raw["origQty"]),
        filled_quantity=_decimal(raw["executedQty"]),
        limit_price=_positive_or_none(raw.get("price")),
        stop_price=_positive_or_none(raw.get("stopPrice")),
        created_at=datetime_from_milliseconds(int(raw["time"])),
    )


def _parse_account_trade(raw: Mapping[str, Any]) -> AccountTrade:
    is_buyer = raw["isBuyer"]
    if not isinstance(is_buyer, bool):
        raise TypeError(f"expected a boolean isBuyer from the exchange, got {is_buyer!r}")
    return AccountTrade(
        trade_id=str(raw["id"]),
        exchange_order_id=str(raw["orderId"]),
        side="buy" if is_buyer else "sell",
        price=_decimal(raw["price"]),
        quantity=_decimal(raw["qty"]),
        fee_amount=_decimal(raw["commission"]),
        fee_asset=str(raw["commissionAsset"]),
        executed_at=datetime_from_milliseconds(int(raw["time"])),
    )


def _side(value: Any) -> OrderSide:
    if value == "BUY":
        return "buy"
    if value == "SELL":
        return "sell"
    raise ValueError(f"unknown Binance order side {value!r}")


def _decimal(value: Any) -> Decimal:
    """Exchange amounts arrive as decimal strings; anything else (a float) is refused."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise TypeError(f"expected a decimal string from the exchange, got {value!r}")
    return Decimal(str(value))


def _positive_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    amount = _decimal(value)
    return amount if amount > 0 else None


def _plain(amount: Decimal) -> str:
    """Fixed-point text: Binance rejects exponent notation such as 1E-5."""
    return format(amount, "f")
