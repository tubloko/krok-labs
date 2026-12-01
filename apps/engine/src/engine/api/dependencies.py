"""Per-request plumbing; tests replace the price source, the clock, the exchange adapter and
the risk limits via dependency_overrides."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx
import structlog
from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from engine.exchange.adapter import ExchangeAdapter
from engine.marketdata.binance import create_client, fetch_ticker_price
from engine.notify.telegram import TelegramNotifier
from engine.risk.limits import RiskLimits, load_risk_limits
from engine.settings import Settings

logger = structlog.get_logger()

PriceLookup = Callable[[str], Decimal]
Clock = Callable[[], datetime]
# Read when a live order is judged, not per request: paper requests never need the file.
RiskLimitsLoader = Callable[[], RiskLimits]


class PriceUnavailableError(RuntimeError):
    pass


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_session(request: Request) -> Iterator[Session]:
    """One session per request. Nothing commits implicitly: mutating endpoints commit
    explicitly before they build the response, so a failed commit is the response."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session


def get_session_factory(request: Request) -> sessionmaker[Session]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    return session_factory


def get_notifier(request: Request) -> TelegramNotifier | None:
    """None when Telegram is not configured."""
    notifier: TelegramNotifier | None = request.app.state.notifier
    return notifier


def binance_ticker_price(symbol: str) -> Decimal:
    try:
        with create_client() as client:
            return fetch_ticker_price(client, symbol)
    except (RuntimeError, httpx.HTTPError, KeyError, InvalidOperation) as error:
        logger.error("api_ticker_price_unavailable", symbol=symbol, error=str(error))
        raise PriceUnavailableError(
            f"could not fetch the current {symbol} price from Binance: {error}"
        ) from error


def get_price_lookup() -> PriceLookup:
    return binance_ticker_price


def utc_now() -> datetime:
    return datetime.now(UTC)


def get_clock() -> Clock:
    return utc_now


def get_exchange_adapter(request: Request) -> ExchangeAdapter | None:
    """None when no Binance credentials are configured; only live signals need one."""
    adapter: ExchangeAdapter | None = request.app.state.exchange_adapter
    return adapter


def get_risk_limits_loader(request: Request) -> RiskLimitsLoader:
    settings: Settings = request.app.state.settings
    return lambda: load_risk_limits(settings.risk_config_path)
