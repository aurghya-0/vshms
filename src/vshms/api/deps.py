"""Dependencies shared by the JSON routers."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from vshms.config import Settings
from vshms.core import modules
from vshms.core.clock import now_utc, today_local
from vshms.db import get_session
from vshms.stock.errors import InsufficientStock, StockError

DbSession = Annotated[Session, Depends(get_session)]
Now = Annotated[datetime, Depends(now_utc)]
Today = Annotated[date, Depends(today_local)]


def get_settings_from_app(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


AppSettings = Annotated[Settings, Depends(get_settings_from_app)]


class ModuleOff(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


def enabled_for(request: Request) -> frozenset[str]:
    """Modules that are on, looked up once per request."""
    cached: frozenset[str] | None = getattr(request.state, "modules", None)
    if cached is None:
        with request.app.state.session_factory() as session:
            cached = modules.enabled_codes(session)
        request.state.modules = cached
    return cached


def require_module(code: str) -> Callable[[Request], None]:
    def check(request: Request) -> None:
        if code not in enabled_for(request):
            raise ModuleOff(code)

    return check


def require_any_module(*codes: str) -> Callable[[Request], None]:
    """Open when at least one of the modules is on (patient registration serves OPD and IPD
    billing alike)."""

    def check(request: Request) -> None:
        enabled = enabled_for(request)
        if not any(code in enabled for code in codes):
            raise ModuleOff(codes[0])

    return check


def install_error_handlers(app: FastAPI) -> None:
    """A refused stock request is the caller's problem (4xx), never a 500."""

    @app.exception_handler(InsufficientStock)
    def insufficient(_request: Request, error: InsufficientStock) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(StockError)
    def refused(_request: Request, error: StockError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})
