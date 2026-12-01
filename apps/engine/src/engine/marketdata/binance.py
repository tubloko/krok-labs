"""HTTP access to Binance public market data (no API key required)."""

import time
from datetime import date
from decimal import Decimal

import httpx
import structlog

logger = structlog.get_logger()

VISION_BASE_URL = "https://data.binance.vision/data/spot/monthly/klines"
REST_BASE_URL = "https://api.binance.com/api/v3"
REST_KLINE_LIMIT = 1000
# Funding rates come from the USDT-M perpetual futures market, not spot.
FUTURES_VISION_BASE_URL = "https://data.binance.vision/data/futures/um/monthly/fundingRate"
FUTURES_REST_BASE_URL = "https://fapi.binance.com/fapi/v1"
REST_FUNDING_LIMIT = 1000
# Open-interest and long/short history: daily "metrics" archives (5-minute rows) and the
# REST statistics endpoints, which serve only about the last 30 days.
FUTURES_VISION_DAILY_METRICS_URL = "https://data.binance.vision/data/futures/um/daily/metrics"
FUTURES_STATISTICS_REST_BASE_URL = "https://fapi.binance.com/futures/data"
STATISTICS_HISTORY_PERIOD = "5m"
REST_STATISTICS_HISTORY_LIMIT = 500
TRANSIENT_RETRY_ATTEMPTS = 3
TRANSIENT_RETRY_DELAY_SECONDS = 2.0


def create_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30.0))


def _get_with_retries(
    client: httpx.Client, url: str, params: dict[str, str | int] | None = None
) -> httpx.Response:
    last_error: Exception | None = None
    for attempt in range(1, TRANSIENT_RETRY_ATTEMPTS + 1):
        try:
            response = client.get(url, params=params)
            if response.status_code in (429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError(
                    f"transient status {response.status_code}",
                    request=response.request,
                    response=response,
                )
            return response
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            last_error = error
            logger.warning("binance_request_retry", url=url, attempt=attempt, error=str(error))
            time.sleep(TRANSIENT_RETRY_DELAY_SECONDS * attempt)
    raise RuntimeError(f"binance request failed after retries: {url}") from last_error


def fetch_monthly_klines_zip(
    client: httpx.Client, symbol: str, year: int, month: int
) -> bytes | None:
    """Download one monthly 1m klines archive; None when the month is not published."""
    url = f"{VISION_BASE_URL}/{symbol}/1m/{symbol}-1m-{year:04d}-{month:02d}.zip"
    response = _get_with_retries(client, url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.content


def fetch_klines(
    client: httpx.Client,
    symbol: str,
    start_milliseconds: int,
    end_milliseconds: int,
) -> list[list[object]]:
    """Fetch 1m klines [start, end) from the REST API, paginating past the 1000-row limit."""
    rows: list[list[object]] = []
    cursor = start_milliseconds
    while cursor < end_milliseconds:
        response = _get_with_retries(
            client,
            f"{REST_BASE_URL}/klines",
            params={
                "symbol": symbol,
                "interval": "1m",
                "startTime": cursor,
                "endTime": end_milliseconds - 1,
                "limit": REST_KLINE_LIMIT,
            },
        )
        response.raise_for_status()
        page: list[list[object]] = response.json()
        if not page:
            break
        rows.extend(page)
        last_open_time = int(str(page[-1][0]))
        cursor = last_open_time + 1
        if len(page) < REST_KLINE_LIMIT:
            break
    return rows


def fetch_first_candle_open_milliseconds(client: httpx.Client, symbol: str) -> int:
    """Open time of the symbol's very first 1m candle — its effective listing moment."""
    response = _get_with_retries(
        client,
        f"{REST_BASE_URL}/klines",
        params={"symbol": symbol, "interval": "1m", "startTime": 0, "limit": 1},
    )
    response.raise_for_status()
    rows: list[list[object]] = response.json()
    if not rows:
        raise RuntimeError(f"no candles returned for {symbol}; is the symbol valid?")
    return int(str(rows[0][0]))


def fetch_ticker_price(client: httpx.Client, symbol: str) -> Decimal:
    """Latest traded price; Binance sends it as a string, so it never passes through float."""
    response = _get_with_retries(client, f"{REST_BASE_URL}/ticker/price", params={"symbol": symbol})
    response.raise_for_status()
    payload: dict[str, object] = response.json(parse_float=Decimal)
    return Decimal(str(payload["price"]))


def fetch_order_book(
    client: httpx.Client, symbol: str, limit: int
) -> tuple[list[list[str]], list[list[str]]]:
    """Spot order book as ([price, quantity] bids best first, asks best first), strings kept."""
    response = _get_with_retries(
        client, f"{REST_BASE_URL}/depth", params={"symbol": symbol, "limit": limit}
    )
    response.raise_for_status()
    payload: dict[str, list[list[str]]] = response.json()
    return payload["bids"], payload["asks"]


def fetch_open_interest_contracts(client: httpx.Client, symbol: str) -> Decimal:
    """Open interest of the USDT-M perpetual, in base-asset units (contracts outstanding)."""
    response = _get_with_retries(
        client, f"{FUTURES_REST_BASE_URL}/openInterest", params={"symbol": symbol}
    )
    response.raise_for_status()
    payload: dict[str, object] = response.json(parse_float=Decimal)
    return Decimal(str(payload["openInterest"]))


def fetch_monthly_funding_zip(
    client: httpx.Client, symbol: str, year: int, month: int
) -> bytes | None:
    """Download one monthly funding-rate archive; None when the month is not published."""
    url = f"{FUTURES_VISION_BASE_URL}/{symbol}/{symbol}-fundingRate-{year:04d}-{month:02d}.zip"
    response = _get_with_retries(client, url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.content


def fetch_funding_rates(
    client: httpx.Client,
    symbol: str,
    start_milliseconds: int,
    end_milliseconds: int,
) -> list[dict[str, object]]:
    """Funding settlements with fundingTime in [start, end), paginating past the row limit."""
    rows: list[dict[str, object]] = []
    cursor = start_milliseconds
    while cursor < end_milliseconds:
        response = _get_with_retries(
            client,
            f"{FUTURES_REST_BASE_URL}/fundingRate",
            params={
                "symbol": symbol,
                "startTime": cursor,
                "endTime": end_milliseconds - 1,
                "limit": REST_FUNDING_LIMIT,
            },
        )
        response.raise_for_status()
        page: list[dict[str, object]] = response.json()
        if not page:
            break
        rows.extend(page)
        cursor = int(str(page[-1]["fundingTime"])) + 1
        if len(page) < REST_FUNDING_LIMIT:
            break
    return rows


def fetch_recent_funding_rates(
    client: httpx.Client, symbol: str, limit: int
) -> list[dict[str, object]]:
    """The newest `limit` funding settlements, oldest first."""
    response = _get_with_retries(
        client, f"{FUTURES_REST_BASE_URL}/fundingRate", params={"symbol": symbol, "limit": limit}
    )
    response.raise_for_status()
    rows: list[dict[str, object]] = response.json()
    return rows


def fetch_daily_metrics_zip(client: httpx.Client, symbol: str, day: date) -> bytes | None:
    """Download one daily futures metrics archive; None when the day is not published."""
    url = f"{FUTURES_VISION_DAILY_METRICS_URL}/{symbol}/{symbol}-metrics-{day.isoformat()}.zip"
    response = _get_with_retries(client, url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.content


def fetch_open_interest_history(
    client: httpx.Client,
    symbol: str,
    start_milliseconds: int,
    end_milliseconds: int,
) -> list[dict[str, object]]:
    """5-minute open-interest rows with timestamp in [start, end), oldest first."""
    return _fetch_statistics_history(
        client, "openInterestHist", symbol, start_milliseconds, end_milliseconds
    )


def fetch_top_trader_position_ratio_history(
    client: httpx.Client,
    symbol: str,
    start_milliseconds: int,
    end_milliseconds: int,
) -> list[dict[str, object]]:
    """5-minute top-trader long/short position ratios with timestamp in [start, end)."""
    return _fetch_statistics_history(
        client, "topLongShortPositionRatio", symbol, start_milliseconds, end_milliseconds
    )


def _fetch_statistics_history(
    client: httpx.Client,
    endpoint: str,
    symbol: str,
    start_milliseconds: int,
    end_milliseconds: int,
) -> list[dict[str, object]]:
    """Rows of one futures statistics endpoint with timestamp in [start, end), oldest first.

    Pages forward from start; the endpoints refuse a startTime older than their
    retention (about 30 days), so callers keep the span inside it. Both bounds are
    always sent: given a startTime alone the endpoints answer with the newest rows.
    """
    rows: list[dict[str, object]] = []
    cursor = start_milliseconds
    while cursor < end_milliseconds:
        response = _get_with_retries(
            client,
            f"{FUTURES_STATISTICS_REST_BASE_URL}/{endpoint}",
            params={
                "symbol": symbol,
                "period": STATISTICS_HISTORY_PERIOD,
                "startTime": cursor,
                "endTime": end_milliseconds - 1,
                "limit": REST_STATISTICS_HISTORY_LIMIT,
            },
        )
        response.raise_for_status()
        page: list[dict[str, object]] = response.json()
        if not page:
            break
        rows.extend(page)
        cursor = int(str(page[-1]["timestamp"])) + 1
        if len(page) < REST_STATISTICS_HISTORY_LIMIT:
            break
    return rows


def fetch_first_funding_milliseconds(client: httpx.Client, symbol: str) -> int:
    """Time of the perpetual's very first funding settlement.

    startTime=1, not 0: the endpoint treats startTime=0 as absent and returns the
    newest settlements instead of the oldest.
    """
    response = _get_with_retries(
        client,
        f"{FUTURES_REST_BASE_URL}/fundingRate",
        params={"symbol": symbol, "startTime": 1, "limit": 1},
    )
    response.raise_for_status()
    rows: list[dict[str, object]] = response.json()
    if not rows:
        raise RuntimeError(f"no funding settlements returned for {symbol}; is the perpetual valid?")
    return int(str(rows[0]["fundingTime"]))
