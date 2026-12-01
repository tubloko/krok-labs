"""The engine's internal HTTP API: the web app's only door to the database.

It has no authentication of its own. That is safe only because `serve` binds it to
127.0.0.1 by default and the web app (which holds the user's password) calls it server-side
from the same host. The one sanctioned exception is KROK_ENGINE_API_HOST=0.0.0.0 inside the
production container, whose compose network publishes no port for it; binding any other
reachable interface would expose trading actions to the network.
"""

import time
from collections.abc import Awaitable, Callable
from typing import Final

import structlog
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from engine.api.dependencies import PriceUnavailableError
from engine.api.routes import router
from engine.api.schemas import ErrorDetail, ErrorEnvelope
from engine.db.research import StatusTransitionError
from engine.db.session import create_database_engine, create_session_factory
from engine.db.strategies import StrategyNotFoundError
from engine.exchange.adapter import create_binance_adapter
from engine.notify.telegram import (
    TelegramNotifier,
    live_halt_message,
    telegram_notifier_from_settings,
)
from engine.settings import Settings
from engine.trading.live import (
    LiveEntryDeniedError,
    LiveHaltedError,
    LiveHaltSetError,
    LiveTradingError,
)
from engine.trading.paper import PaperTradingError, PositionNotFoundError, SignalNotFoundError

logger = structlog.get_logger()

ERROR_STATUS_CODES: Final[tuple[tuple[type[Exception], int, str], ...]] = (
    (SignalNotFoundError, 404, "not_found"),
    (PositionNotFoundError, 404, "not_found"),
    (StrategyNotFoundError, 404, "not_found"),
    (PaperTradingError, 409, "invalid_state"),
    (StatusTransitionError, 409, "invalid_state"),
    (PriceUnavailableError, 502, "price_unavailable"),
    (LiveEntryDeniedError, 409, "risk_denied"),
    (LiveHaltedError, 409, "live_halted"),
    (LiveTradingError, 409, "invalid_state"),
)
# The exchange failed (or answered unexpectedly) mid-action: the halt is set and alerted.
LIVE_HALT_SET_STATUS: Final = (502, "live_halt_set")


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Krok Labs engine API", version="1", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.session_factory = create_session_factory(
        create_database_engine(settings.database_url)
    )
    app.state.exchange_adapter = (
        create_binance_adapter(settings)
        if settings.binance_api_key is not None and settings.binance_api_secret is not None
        else None
    )
    # The same halt alert the scanner sends: a halt set by a BUY in the web app must not
    # wait for someone to look at the logs.
    app.state.notifier = telegram_notifier_from_settings(settings)
    app.include_router(router)
    _install_error_handlers(app)
    app.middleware("http")(_log_request)
    return app


def serve(settings: Settings, port: int) -> None:
    logger.info("api_serving", host=settings.engine_api_host, port=port)
    uvicorn.run(
        create_app(settings),
        host=settings.engine_api_host,
        port=port,
        # Requests are logged by our own structlog middleware; uvicorn's dictConfig and
        # access log would add a second, differently formatted log stream.
        log_config=None,
        access_log=False,
    )


def error_response(status_code: int, error_type: str, message: str) -> JSONResponse:
    envelope = ErrorEnvelope(error=ErrorDetail(type=error_type, message=message))
    return JSONResponse(status_code=status_code, content=envelope.model_dump())


def _install_error_handlers(app: FastAPI) -> None:
    for error_class, status_code, error_type in ERROR_STATUS_CODES:
        app.add_exception_handler(error_class, _domain_error_handler(status_code, error_type))
    app.add_exception_handler(LiveHaltSetError, _live_halt_set_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)


def _domain_error_handler(
    status_code: int, error_type: str
) -> Callable[[Request, Exception], Awaitable[Response]]:
    async def handle(request: Request, error: Exception) -> Response:
        logger.warning(
            "api_request_rejected",
            method=request.method,
            path=request.url.path,
            status=status_code,
            error_type=error_type,
            error=str(error),
        )
        return error_response(status_code, error_type, str(error))

    return handle


async def _live_halt_set_handler(request: Request, error: Exception) -> Response:
    """502 live_halt_set, after the Telegram halt alert; the notifier never raises (it logs
    a failed send), so the response is the same whether or not the alert went out."""
    notifier: TelegramNotifier | None = request.app.state.notifier
    if notifier is not None and isinstance(error, LiveHaltSetError):
        await run_in_threadpool(notifier.send, live_halt_message(error.reason))
    status_code, error_type = LIVE_HALT_SET_STATUS
    return await _domain_error_handler(status_code, error_type)(request, error)


async def _validation_error_handler(request: Request, error: Exception) -> Response:
    details = error.errors() if isinstance(error, RequestValidationError) else []
    message = "; ".join(
        f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}" for detail in details
    )
    return error_response(422, "validation_error", message or str(error))


async def _http_error_handler(request: Request, error: Exception) -> Response:
    if not isinstance(error, StarletteHTTPException):
        raise error
    return error_response(error.status_code, "http_error", str(error.detail))


async def _log_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # The outermost boundary: anything unhandled is logged with its traceback here and
        # becomes the generic 500 envelope, never a stack trace in the response body.
        logger.exception(
            "api_request_failed",
            method=request.method,
            path=request.url.path,
            status=500,
            duration_ms=_milliseconds_since(started),
        )
        return error_response(500, "internal_error", "internal server error")
    logger.info(
        "api_request",
        method=request.method,
        path=request.url.path,
        status=response.status_code,
        duration_ms=_milliseconds_since(started),
    )
    return response


def _milliseconds_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
