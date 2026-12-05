"""Connect this computer to its hospital's cloud sync (docs/SYNC.md, part 3).

On an online install (``VSHMS_CLOUD_URL`` set) that is not enrolled yet, every page goes to
``/connect`` until a hospital administrator connects the computer with the hospital code and
hospital password. The password is sent to the relay over HTTPS and never stored. Once
connected, the relay's branch and device codes replace the ``.env`` ones at once (no restart).
Offline installs never see this screen.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now
from vshms.core import audit
from vshms.core.hlc import HybridClock
from vshms.db import make_session_factory
from vshms.i18n import t
from vshms.sync import device
from vshms.sync.relay import RelayClient
from vshms.ui.routes import render

PATH = "/connect"
# Pages that work before the computer is connected: this screen, styles, health, first start.
PASSED = ("/static/", "/health", PATH, "/first-start")

router = APIRouter()


def apply_enrolment(app: FastAPI, enrolment: device.Enrolment) -> None:
    """Use the relay's codes from now on: new rows, UHIDs and document numbers carry them."""
    settings = app.state.settings.model_copy(
        update={"site_code": enrolment.site_code, "device_code": enrolment.device_code,
                "hospital_name": enrolment.hospital_name}
    )  # fmt: skip
    app.state.settings = settings
    app.state.hlc = HybridClock(settings.device_code)
    app.state.session_factory = make_session_factory(
        app.state.engine, site_id=settings.site_code, device_id=settings.device_code,
        clock=app.state.hlc,
    )  # fmt: skip
    app.state.enrolled = True


def load_enrolment(app: FastAPI) -> None:
    """At start-up: an online install that is already connected uses the relay's codes."""
    app.state.enrolled = False
    if not app.state.settings.online:
        return
    try:
        with app.state.session_factory() as session:
            found = device.current(session)
    except OperationalError:  # the database is not migrated yet: the connect screen says so
        return
    if found is not None:
        apply_enrolment(app, found)
        _follow_moved_relay(app, found)


def _follow_moved_relay(app: FastAPI, found: device.Enrolment) -> None:
    """The relay's address is set in VSHMS_CLOUD_URL; if it changed since this computer
    connected (the hospital's relay moved), use the new one. The device token stays valid."""
    wanted = app.state.settings.cloud_url.rstrip("/")
    if not wanted or wanted == found.relay_url:
        return
    with app.state.session_factory() as session:
        enrolment = device.current(session)
        if enrolment is None:  # disconnected in the meantime
            return
        old, enrolment.relay_url = enrolment.relay_url, wanted
        audit.record(session, action="sync.relay_moved", now=datetime.now(UTC),
                     entity_type="device", entity_id=enrolment.device_id,
                     detail={"from": old, "to": wanted})  # fmt: skip
        session.commit()


def relay_client(request: Request) -> RelayClient:
    """For enrolling: no device token yet."""
    state = request.app.state
    return RelayClient(state.settings.cloud_url, transport=getattr(state, "relay_transport", None))


def relay_for(request: Request, db: Session) -> RelayClient:
    """As this enrolled computer: its relay address and device token."""
    enrolment = device.current(db)
    if enrolment is None:
        return relay_client(request)
    return RelayClient(enrolment.relay_url, token=enrolment.token,
                       transport=getattr(request.app.state, "relay_transport", None))  # fmt: skip


def install_connect(app: FastAPI) -> None:
    load_enrolment(app)

    @app.middleware("http")
    async def send_to_connect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        state = request.app.state
        if (
            state.settings.online
            and not state.enrolled
            and request.method == "GET"
            and not request.url.path.startswith(PASSED)
        ):
            return RedirectResponse(PATH, status_code=303)
        return await call_next(request)

    app.include_router(router)


MESSAGES = {
    "wrong_password": "The hospital code or hospital password is not right.",
    "locked": "Too many wrong passwords. Connecting is locked until %(until)s.",
    "unknown_site": "Choose a branch from the list.",
    "has_data_refused": "This computer already has records, and the hospital already has a "
    "computer that joined with records, or this branch already has computers. Ask your VSHMS "
    "provider; this computer can join only after it is set up again, empty.",
    "hospital_not_ready": "The hospital is not ready on the cloud yet. Try again in a few "
    "minutes, or ask your VSHMS provider.",
    "too_many_devices": "The hospital has as many computers as it can have. Ask your VSHMS "
    "provider.",
    "offline": "The cloud could not be reached. Check the internet connection and try again.",
    "bad_request": "Fill in the hospital code, the hospital password and a name for this computer.",
}


def _message(request: Request, error: device.ConnectError) -> str:
    text = MESSAGES.get(error.code, "The cloud refused the connection (%(code)s). Try again, "
                       "or ask your VSHMS provider.")  # fmt: skip
    return t(request, text) % {"until": error.until[:16].replace("T", " "), "code": error.code}


def _page(request: Request, db: DbSession, status_code: int = 200, **context: Any) -> Response:
    values = {"hospital": request.app.state.settings.hospital_code, "label": "", "site": ""}
    values.update(context.pop("values", {}))
    return render(
        request, "connect.html",
        {"enrolment": device.current(db), "values": values, "sites": [], "error": "",
         "has_records": device.has_records(db), "relay_url": request.app.state.settings.cloud_url,
         **context},
        status_code=status_code,
    )  # fmt: skip


@router.get(PATH, response_class=HTMLResponse)
def connect_page(request: Request, db: DbSession) -> Response:
    if not request.app.state.settings.online:
        return RedirectResponse("/", status_code=303)
    return _page(request, db)


@router.post(PATH, response_class=HTMLResponse)
def connect_answer(
    request: Request,
    db: DbSession,
    now: Now,
    hospital: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    label: Annotated[str, Form()] = "",
    site: Annotated[str, Form()] = "",
) -> Response:
    if not request.app.state.settings.online or device.current(db) is not None:
        return RedirectResponse(PATH, status_code=303)
    values = {"hospital": hospital, "label": label, "site": site}
    try:
        answer = device.connect(
            db, relay_client(request), hospital=hospital, password=password, label=label,
            site=site, current_device_code=request.app.state.settings.device_code, now=now,
            current_site_code=request.app.state.settings.site_code,
        )  # fmt: skip
    except device.ConnectError as error:
        db.commit()
        return _page(request, db, 422, values=values, error=_message(request, error))
    if isinstance(answer, device.ChooseSite):
        return _page(request, db, values=values, sites=answer.sites)
    db.commit()
    apply_enrolment(request.app, answer)
    runner = getattr(request.app.state, "sync_runner", None)
    if runner is not None:
        runner.wake()  # send what this computer already holds
    return RedirectResponse(PATH, status_code=303)
