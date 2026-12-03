"""FastAPI application factory.

Run during development with:
    uv run uvicorn vshms.main:create_app --factory --reload --port 8710
"""

from datetime import datetime

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from vshms import __version__
from vshms.config import Settings, get_settings
from vshms.db import make_engine, make_session_factory
from vshms.ui.demo import DemoStore
from vshms.ui.printing import router as print_router
from vshms.ui.routes import router as ui_router
from vshms.ui.templating import PACKAGE_DIR


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="VSHMS",
        version=__version__,
        docs_url="/api/docs" if settings.debug else None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings)
    app.state.session_factory = make_session_factory(app.state.engine)
    # Synthetic data behind the first screens, until the real models land (see vshms.ui.demo).
    app.state.demo = DemoStore(clock=datetime.now)
    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "mode": settings.mode.value}

    app.include_router(ui_router)
    app.include_router(print_router)
    return app
