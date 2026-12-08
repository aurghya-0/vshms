"""FastAPI application factory.

Run during development with:
    uv run uvicorn vshms.main:create_app --factory --reload --port 8710
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from vshms import __version__, i18n
from vshms.admin.setup import mount_admin
from vshms.api.deps import install_error_handlers
from vshms.billing.closing_runner import DayCloser
from vshms.config import Settings, get_settings
from vshms.core import auth, modules
from vshms.core.clock import system_clock
from vshms.core.hlc import HybridClock
from vshms.db import make_engine, make_session_factory
from vshms.masters import catalogue
from vshms.pharmacy.routes import router as pharmacy_router
from vshms.stock.routes import router as stock_router
from vshms.sync.runner import SyncRunner
from vshms.ui.access import install_denied_page
from vshms.ui.audit_routes import router as audit_ui_router
from vshms.ui.auth_routes import router as auth_ui_router
from vshms.ui.bills_routes import router as bills_ui_router
from vshms.ui.closing_routes import router as closing_ui_router
from vshms.ui.computers_routes import router as computers_ui_router
from vshms.ui.connect_routes import install_connect
from vshms.ui.doctor_routes import router as doctor_ui_router
from vshms.ui.drug_routes import router as drug_ui_router
from vshms.ui.first_signin_routes import router as first_signin_router
from vshms.ui.first_start import env_for_this_start, install_first_start
from vshms.ui.gateway import router as gateway_router
from vshms.ui.handover_routes import router as handover_ui_router
from vshms.ui.ipd_routes import router as ipd_ui_router
from vshms.ui.masters_routes import router as masters_ui_router
from vshms.ui.modules_ui import install_module_handler
from vshms.ui.modules_ui import router as modules_ui_router
from vshms.ui.nursing_routes import router as nursing_ui_router
from vshms.ui.opening_routes import router as opening_ui_router
from vshms.ui.orders_routes import router as orders_ui_router
from vshms.ui.patient_import_routes import router as patient_import_ui_router
from vshms.ui.people_routes import router as people_ui_router
from vshms.ui.pharmacy_routes import router as pharmacy_ui_router
from vshms.ui.printing import router as print_router
from vshms.ui.reports_routes import router as reports_ui_router
from vshms.ui.routes import router as ui_router
from vshms.ui.stock_routes import router as stock_ui_router
from vshms.ui.tariff_routes import router as tariff_ui_router
from vshms.ui.templating import PACKAGE_DIR
from vshms.ui.triage_routes import router as triage_ui_router
from vshms.ui.ward_routes import router as ward_ui_router


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """A new pharmacy-only install turns its modules to match (``Settings.edition``) once; an
    online install syncs in the background while the app runs; each computer closes its days as
    they end."""
    with app.state.session_factory() as session:
        if modules.start_as(session, edition=app.state.settings.edition,
                             now=getattr(app.state, "clock", system_clock)()):  # fmt: skip
            session.commit()
    runner = SyncRunner(app.state) if app.state.settings.online else None
    app.state.sync_runner = runner
    if runner is not None:
        runner.start()
    # The medicine catalogue loads on its own thread, so the first medicine search finds it
    # ready. Tests turn this off (``app.state.load_catalogue``) and load a small one themselves.
    app.state.catalogue_loader = None
    if getattr(app.state, "load_catalogue", True):
        app.state.catalogue_loader = catalogue.load_in_background(
            app.state.session_factory, lambda: getattr(app.state, "clock", system_clock)()
        )
    # Tests turn this off (``app.state.close_days``) so no thread writes to their database.
    closer = None
    if getattr(app.state, "close_days", True):
        closer = DayCloser(app.state, lambda: getattr(app.state, "clock", system_clock)())
        closer.start()
    yield
    if closer is not None:
        closer.stop()
    if runner is not None:
        runner.stop()


def create_app(settings: Settings | None = None, *, first_start_env: Path | None = None) -> FastAPI:
    """Build the app. Called with no settings (``uvicorn --factory``), it reads them itself and,
    if there is no ``.env`` yet, asks the first-start questions in the browser. A caller that
    passes settings (tests, the desktop launcher) asks only if it passes ``first_start_env``."""
    if settings is None:
        settings = get_settings()
        first_start_env = first_start_env or env_for_this_start()
    app = FastAPI(
        lifespan=_lifespan,
        title="VSHMS",
        version=__version__,
        docs_url="/api/docs" if settings.debug else None,
        redoc_url=None,
        dependencies=[Depends(auth.csrf_protect)],
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings)
    app.state.hlc = HybridClock(settings.device_code)
    app.state.session_factory = make_session_factory(
        app.state.engine,
        site_id=settings.site_code,
        device_id=settings.device_code,
        clock=app.state.hlc,
    )
    app.state.hasher = auth.new_hasher()
    app.state.translations = i18n.load_translations()
    app.state.authenticate = auth.session_authenticator
    # Session cookies are signed, not encrypted: they hold only an id, a time and a CSRF token.
    # No max_age, so the browser drops the cookie when it closes; HTTPS-only is off because the
    # app is served over plain HTTP on the local machine or hospital LAN.
    app.add_middleware(
        SessionMiddleware,
        secret_key=auth.load_session_secret(settings.data_dir),
        session_cookie=auth.SESSION_COOKIE,
        max_age=None,
        same_site="lax",
        https_only=False,
    )
    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "mode": settings.mode.value}

    install_error_handlers(app)
    install_denied_page(app)
    install_module_handler(app)
    install_first_start(app, first_start_env)
    install_connect(app)
    app.include_router(auth_ui_router)
    app.include_router(first_signin_router)
    app.include_router(stock_router)
    app.include_router(closing_ui_router)
    app.include_router(reports_ui_router)
    app.include_router(masters_ui_router)
    app.include_router(opening_ui_router)
    app.include_router(patient_import_ui_router)
    app.include_router(triage_ui_router)
    app.include_router(doctor_ui_router)
    app.include_router(people_ui_router)
    app.include_router(computers_ui_router)
    app.include_router(ward_ui_router)
    app.include_router(tariff_ui_router)
    app.include_router(ipd_ui_router)
    app.include_router(nursing_ui_router)
    app.include_router(handover_ui_router)
    app.include_router(drug_ui_router)
    app.include_router(bills_ui_router)
    app.include_router(stock_ui_router)
    app.include_router(pharmacy_ui_router)
    app.include_router(orders_ui_router)
    app.include_router(pharmacy_router)
    app.include_router(modules_ui_router)
    app.include_router(audit_ui_router)
    app.include_router(gateway_router)
    app.include_router(ui_router)
    app.include_router(print_router)
    mount_admin(app)
    return app
