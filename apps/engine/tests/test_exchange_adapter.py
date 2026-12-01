"""The Binance adapter's boundary: testnet by default, decimal strings only, wrapped errors.

ccxt's client is replaced by a stub answering with canned raw Binance payloads; nothing
here touches the network.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import ccxt
import pytest
from pydantic import SecretStr

from engine.exchange.adapter import (
    BinanceSpotAdapter,
    ExchangeConfigurationError,
    ExchangeError,
    OrderNotOpenError,
    OrderTypeUnsupportedError,
    StopWouldTriggerError,
    create_binance_adapter,
)
from engine.settings import Settings

API_KEY = "test-key-abc"
API_SECRET = "test-secret-xyz"

MARKET_BUY_RESPONSE = {
    "symbol": "BTCUSDT",
    "orderId": 28,
    "clientOrderId": "le-entry",
    "transactTime": 1762588800123,
    "price": "0.00000000",
    "origQty": "0.00050000",
    "executedQty": "0.00050000",
    "cummulativeQuoteQty": "40.00500000",
    "status": "FILLED",
    "type": "MARKET",
    "side": "BUY",
    "fills": [
        {
            "price": "80000.00000000",
            "qty": "0.00030000",
            "commission": "0.00000030",
            "commissionAsset": "BTC",
            "tradeId": 56,
        },
        {
            "price": "80025.00000000",
            "qty": "0.00020000",
            "commission": "0.00000020",
            "commissionAsset": "BTC",
            "tradeId": 57,
        },
    ],
}


class AnswersInTurn(list[Any]):
    """One canned answer per call, in order."""


class StubBinance:
    def __init__(self, **responses: Any) -> None:
        self.responses = responses
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def _answer(self, name: str, request: dict[str, Any]) -> Any:
        self.requests.append((name, request))
        answer = self.responses[name]
        if isinstance(answer, AnswersInTurn):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def private_post_order(self, request: dict[str, Any]) -> Any:
        return self._answer("private_post_order", request)

    def private_get_order(self, request: dict[str, Any]) -> Any:
        return self._answer("private_get_order", request)

    def private_delete_order(self, request: dict[str, Any]) -> Any:
        return self._answer("private_delete_order", request)

    def private_get_mytrades(self, request: dict[str, Any]) -> Any:
        return self._answer("private_get_mytrades", request)

    def public_get_ticker_price(self, request: dict[str, Any]) -> Any:
        return self._answer("public_get_ticker_price", request)

    def private_get_openorders(self, request: dict[str, Any]) -> Any:
        return self._answer("private_get_openorders", request)

    def private_get_account(self, request: dict[str, Any]) -> Any:
        return self._answer("private_get_account", request)


NOW = datetime(2025, 11, 8, 12, tzinfo=UTC)


def adapter_answering(**responses: Any) -> tuple[BinanceSpotAdapter, StubBinance]:
    stub = StubBinance(**responses)
    return BinanceSpotAdapter(stub, secrets=(API_KEY, API_SECRET), clock=lambda: NOW), stub


def credentials(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        binance_api_key=SecretStr(API_KEY),
        binance_api_secret=SecretStr(API_SECRET),
        **overrides,
    )


def test_the_adapter_trades_the_testnet_unless_mainnet_is_chosen_explicitly() -> None:
    testnet = create_binance_adapter(credentials())
    assert testnet.exchange.urls["api"]["private"] == "https://testnet.binance.vision/api/v3"
    mainnet = create_binance_adapter(credentials(binance_testnet=False))
    assert mainnet.exchange.urls["api"]["private"] == "https://api.binance.com/api/v3"
    with pytest.raises(ExchangeConfigurationError, match="KROK_BINANCE_API_KEY"):
        create_binance_adapter(Settings(_env_file=None))


def test_a_market_buy_sends_fixed_point_text_and_reads_the_fill_as_exact_decimals() -> None:
    adapter, stub = adapter_answering(private_post_order=MARKET_BUY_RESPONSE)

    result = adapter.place_market_buy("BTCUSDT", Decimal("5E-4"), "le-entry")

    ((_, request),) = stub.requests
    assert request == {
        "symbol": "BTCUSDT",
        "side": "BUY",
        "type": "MARKET",
        "quantity": "0.0005",
        "newClientOrderId": "le-entry",
        "newOrderRespType": "FULL",
    }
    assert (result.status, result.exchange_order_id, result.client_order_id) == (
        "filled",
        "28",
        "le-entry",
    )
    assert result.filled_quantity == Decimal("0.0005")
    # 40.005 quote / 0.0005 base, exactly.
    assert result.average_fill_price == Decimal("80010")
    assert (result.fee_amount, result.fee_asset) == (Decimal("0.0000005"), "BTC")
    assert [trade.trade_id for trade in result.trades] == ["56", "57"]
    assert result.limit_price is None
    assert result.timestamp.isoformat() == "2025-11-08T08:00:00.123000+00:00"


def test_a_float_amount_from_the_exchange_is_refused_not_rounded() -> None:
    adapter, _ = adapter_answering(public_get_ticker_price={"symbol": "BTCUSDT", "price": 80000.1})
    with pytest.raises(ExchangeError, match="expected a decimal string") as raised:
        adapter.ticker_price("BTCUSDT")
    assert raised.value.operation == "ticker_price"


def test_fetch_order_reads_an_unknown_client_order_id_as_none_and_a_fill_with_its_trades() -> None:
    unknown, _ = adapter_answering(
        private_get_order=ccxt.OrderNotFound('binance {"code":-2013,"msg":"Order does not exist."}')
    )
    assert unknown.fetch_order("BTCUSDT", "ls-stop") is None

    filled_stop = {
        **MARKET_BUY_RESPONSE,
        "clientOrderId": "ls-stop",
        "type": "STOP_LOSS_LIMIT",
        "side": "SELL",
        "price": "77210.00000000",
        "stopPrice": "77600.00000000",
        "cummulativeQuoteQty": "38.80000000",
        "time": 1762592400000,
        "updateTime": 1762596000000,
    }
    del filled_stop["transactTime"], filled_stop["fills"]
    trades = [
        {"id": 90, "price": "77600.00000000", "qty": "0.00050000", "commission": "0.03880000",
         "commissionAsset": "USDT", "time": 1762596000000},
    ]  # fmt: skip
    adapter, stub = adapter_answering(private_get_order=filled_stop, private_get_mytrades=trades)

    result = adapter.fetch_order("BTCUSDT", "ls-stop")

    assert result is not None
    assert [name for name, _ in stub.requests] == ["private_get_order", "private_get_mytrades"]
    assert stub.requests[1][1] == {"symbol": "BTCUSDT", "orderId": "28"}
    assert (result.status, result.stop_price, result.limit_price) == (
        "filled",
        Decimal("77600"),
        Decimal("77210"),
    )
    assert (result.fee_amount, result.fee_asset) == (Decimal("0.0388"), "USDT")


def test_the_protective_stop_is_a_stop_market_sell_with_no_limit_price() -> None:
    accepted = {
        "symbol": "BTCUSDT", "orderId": 40, "clientOrderId": "ls-stop",
        "transactTime": 1762588800123, "price": "0.00000000", "origQty": "0.00061000",
        "executedQty": "0.00000000", "cummulativeQuoteQty": "0.00000000", "status": "NEW",
        "type": "STOP_LOSS", "side": "SELL", "stopPrice": "77612.12000000", "fills": [],
    }  # fmt: skip
    adapter, stub = adapter_answering(private_post_order=accepted)

    result = adapter.place_stop_loss_sell(
        "BTCUSDT", Decimal("0.00061"), Decimal("77612.12"), "ls-stop"
    )

    ((_, request),) = stub.requests
    assert request == {
        "symbol": "BTCUSDT",
        "side": "SELL",
        "type": "STOP_LOSS",
        "quantity": "0.00061",
        "stopPrice": "77612.12",
        "newClientOrderId": "ls-stop",
        "newOrderRespType": "FULL",
    }
    assert (result.status, result.stop_price, result.limit_price) == (
        "new", Decimal("77612.12"), None,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("binance_error", "expected"),
    [
        (
            ccxt.InvalidOrder(
                'binance {"code":-1013,"msg":"Stop loss orders are not supported for this symbol."}'
            ),
            OrderTypeUnsupportedError,
        ),
        (
            ccxt.InvalidOrder('binance {"code":-1014,"msg":"Unsupported order combination."}'),
            OrderTypeUnsupportedError,
        ),
        (
            ccxt.OrderImmediatelyFillable(
                'binance {"code":-2010,"msg":"Stop price would trigger immediately."}'
            ),
            StopWouldTriggerError,
        ),
    ],
    ids=["stop-market-unsupported", "unsupported-combination", "would-trigger-immediately"],
)
def test_stop_rejections_the_lifecycle_answers_are_their_own_errors(
    binance_error: ccxt.BaseError, expected: type[ExchangeError]
) -> None:
    adapter, _ = adapter_answering(private_post_order=binance_error)
    with pytest.raises(expected) as raised:
        adapter.place_stop_loss_sell("BTCUSDT", Decimal("0.00061"), Decimal("77612.12"), "ls-x")
    assert raised.value.operation == "place_stop_loss_sell"

    timeout, _ = adapter_answering(private_post_order=ccxt.RequestTimeout("binance timed out"))
    with pytest.raises(ExchangeError) as plain:
        timeout.place_stop_loss_sell("BTCUSDT", Decimal("0.00061"), Decimal("77612.12"), "ls-x")
    assert not isinstance(plain.value, OrderTypeUnsupportedError | StopWouldTriggerError)


def test_cancel_of_an_order_that_is_no_longer_open_is_its_own_error() -> None:
    adapter, _ = adapter_answering(
        private_delete_order=ccxt.OperationRejected(
            'binance {"code":-2011,"msg":"Unknown order sent."}'
        )
    )
    with pytest.raises(OrderNotOpenError):
        adapter.cancel_order("BTCUSDT", "ls-stop")


def test_exchange_failures_carry_operation_and_arguments_but_never_the_credentials() -> None:
    adapter, _ = adapter_answering(
        private_post_order=ccxt.RequestTimeout(f"binance POST timed out apiKey={API_KEY}")
    )
    with pytest.raises(ExchangeError) as raised:
        adapter.place_market_sell("BTCUSDT", Decimal("0.0005"), "lxt-exit")
    error = raised.value
    assert not isinstance(error, OrderNotOpenError)
    assert error.context()["operation"] == "place_market_sell"
    assert error.context()["arguments"]["newClientOrderId"] == "lxt-exit"
    assert error.cause_type == "RequestTimeout"
    assert API_KEY not in str(error)
    assert API_KEY not in error.message


def test_open_orders_are_read_with_their_side_type_and_exact_amounts() -> None:
    resting_stop = {
        "symbol": "BTCUSDT", "orderId": 31, "clientOrderId": "web_manual", "price": "77210.00",
        "origQty": "0.00050000", "executedQty": "0.00000000", "cummulativeQuoteQty": "0.0",
        "status": "NEW", "timeInForce": "GTC", "type": "STOP_LOSS_LIMIT", "side": "SELL",
        "stopPrice": "77600.00", "time": 1762588800123, "updateTime": 1762588800123,
    }  # fmt: skip
    adapter, stub = adapter_answering(private_get_openorders=[resting_stop])

    (order,) = adapter.list_open_orders("BTCUSDT")

    assert stub.requests == [("private_get_openorders", {"symbol": "BTCUSDT"})]
    assert (order.client_order_id, order.side, order.order_type, order.status) == (
        "web_manual", "sell", "STOP_LOSS_LIMIT", "new",
    )  # fmt: skip
    assert (order.requested_quantity, order.stop_price) == (Decimal("0.0005"), Decimal("77600"))


def test_my_trades_are_read_in_24_hour_windows_and_a_full_page_is_refused() -> None:
    manual_sale = {
        "id": 77, "orderId": 31, "price": "81000.00", "qty": "0.00030000",
        "commission": "0.02430000", "commissionAsset": "USDT", "time": 1762560000000,
        "isBuyer": False, "isMaker": False,
    }  # fmt: skip
    since = NOW - timedelta(hours=30)
    adapter, stub = adapter_answering(private_get_mytrades=AnswersInTurn([[manual_sale], []]))

    (trade,) = adapter.list_my_trades("BTCUSDT", since)

    first_window_end = since + timedelta(hours=24) - timedelta(milliseconds=1)
    assert [request for _, request in stub.requests] == [
        {
            "symbol": "BTCUSDT",
            "startTime": str(int(since.timestamp() * 1000)),
            "endTime": str(int(first_window_end.timestamp() * 1000)),
            "limit": "1000",
        },
        {
            "symbol": "BTCUSDT",
            "startTime": str(int((first_window_end.timestamp() + 0.001) * 1000)),
            "endTime": str(int(NOW.timestamp() * 1000)),
            "limit": "1000",
        },
    ]
    assert (trade.side, trade.exchange_order_id, trade.quantity, trade.fee_amount) == (
        "sell", "31", Decimal("0.0003"), Decimal("0.0243"),
    )  # fmt: skip

    full_page, _ = adapter_answering(private_get_mytrades=[manual_sale] * 1000)
    with pytest.raises(ExchangeError, match="truncated"):
        full_page.list_my_trades("BTCUSDT", NOW - timedelta(hours=1))


def test_an_asset_balance_counts_what_resting_orders_lock() -> None:
    account = {"balances": [{"asset": "BTC", "free": "0.00000938", "locked": "0.00061000"}]}
    adapter, _ = adapter_answering(private_get_account=account)

    balance = adapter.asset_balance("BTC")

    assert (balance.free, balance.locked, balance.total) == (
        Decimal("0.00000938"), Decimal("0.00061"), Decimal("0.00061938"),
    )  # fmt: skip
    assert adapter.asset_balance("ETH").total == 0
