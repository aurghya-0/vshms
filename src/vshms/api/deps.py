"""Dependencies shared by the JSON routers."""

from datetime import date, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from vshms.config import Settings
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


def install_error_handlers(app: FastAPI) -> None:
    """A refused stock request is the caller's problem (4xx), never a 500."""

    @app.exception_handler(InsufficientStock)
    def insufficient(_request: Request, error: InsufficientStock) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(StockError)
    def refused(_request: Request, error: StockError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})
