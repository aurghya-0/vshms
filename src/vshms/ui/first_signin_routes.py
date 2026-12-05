"""First sign-in on this computer with a password, for online installs (docs/SYNC.md, part 4).

Three steps, kept in the signed session cookie for at most ten minutes: the password (checked
by the relay), a new password if the one typed was temporary, and a PIN for this computer.
The cookie holds only the person's id and the relay's one-time change ticket, never a password.
Someone who forgot their PIN uses the same steps to choose a new one.
"""

import time
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now
from vshms.core import accounts, auth
from vshms.i18n import t
from vshms.sync import device, signin
from vshms.ui.connect_routes import relay_for
from vshms.ui.routes import render

router = APIRouter()
KEY = "first_signin"
MINUTES = 10

MESSAGES = {
    "wrong_password": "That username or password is not right.",
    "locked": "Too many wrong passwords. This account is locked until %(until)s.",
    "inactive": "This account is switched off. Ask a hospital administrator.",
    "not_here_yet": "Your account has not reached this computer yet. Wait a few minutes for "
    "the computer to sync, then try again.",
    "username_clash": "Someone on this computer already has that username. Ask your VSHMS "
    "provider.",
    "offline": "Signing in for the first time on a computer needs the internet, and the cloud "
    "could not be reached. Sign in with your PIN on a computer you have used before, or try "
    "again when the internet is back.",
    "device_revoked": "This computer has been disconnected from the hospital. Ask a hospital "
    "administrator.",
    "mismatch": "The two passwords are not the same.",
    "too_short": "A password needs at least 8 characters.",
    "same_password": "Choose a password different from the temporary one.",
    "ticket_expired": "That took too long. Sign in with your password again.",
    "bad_request": "Type your username and password.",
}


def _message(request: Request, code: str, until: str = "") -> str:
    text = MESSAGES.get(code, "The cloud refused the sign-in (%(code)s). Try again.")
    return t(request, text) % {"until": until[:16].replace("T", " "), "code": code}


def _usable(request: Request, db: DbSession) -> bool:
    return bool(request.app.state.settings.online and device.current(db) is not None)


def _pending(request: Request) -> dict[str, Any] | None:
    found = request.session.get(KEY)
    if not isinstance(found, dict) or found.get("until", 0) < time.time():
        request.session.pop(KEY, None)
        return None
    return found


def _page(request: Request, step: str, status_code: int = 200, **context: Any) -> Response:
    return render(request, "auth/first.html",
                  {"step": step, "error": "", "username": "", "nav": "", **context},
                  status_code=status_code)  # fmt: skip


@router.get("/login/first", response_class=HTMLResponse)
def first_page(request: Request, db: DbSession) -> Response:
    if not _usable(request, db):
        return RedirectResponse("/login", status_code=303)
    return _page(request, "password")


@router.post("/login/first", response_class=HTMLResponse)
def first_password(
    request: Request, db: DbSession, now: Now,
    username: Annotated[str, Form()] = "", password: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    if not _usable(request, db):
        return RedirectResponse("/login", status_code=303)
    try:
        checked = signin.check_password(db, relay_for(request, db), username=username,
                                        password=password, now=now)  # fmt: skip
    except signin.FirstSignInError as error:
        db.rollback()
        return _page(request, "password", 422, username=username,
                     error=_message(request, error.code, error.until))  # fmt: skip
    db.commit()
    request.session[KEY] = {
        "uid": checked.user_id, "username": checked.username, "ticket": checked.change_ticket,
        "until": time.time() + MINUTES * 60,
    }  # fmt: skip
    step = "/login/first/password" if checked.must_change else "/login/first/pin"
    return RedirectResponse(step, status_code=303)


@router.get("/login/first/password", response_class=HTMLResponse)
def change_page(request: Request) -> Response:
    if _pending(request) is None:
        return RedirectResponse("/login/first", status_code=303)
    return _page(request, "change")


@router.post("/login/first/password", response_class=HTMLResponse)
def change_temporary(
    request: Request, db: DbSession,
    new: Annotated[str, Form()] = "", repeated: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    pending = _pending(request)
    if pending is None or not pending.get("ticket"):
        return RedirectResponse("/login/first", status_code=303)
    try:
        signin.change_temporary_password(
            relay_for(request, db), username=pending["username"], ticket=pending["ticket"],
            new=new, repeated=repeated,
        )  # fmt: skip
    except signin.FirstSignInError as error:
        if error.code == "ticket_expired":
            request.session.pop(KEY, None)
        return _page(request, "change", 422, error=_message(request, error.code, error.until))
    request.session[KEY] = {**pending, "ticket": ""}
    return RedirectResponse("/login/first/pin", status_code=303)


@router.get("/login/first/pin", response_class=HTMLResponse)
def pin_page(request: Request) -> Response:
    pending = _pending(request)
    if pending is None:
        return RedirectResponse("/login/first", status_code=303)
    if pending.get("ticket"):
        return RedirectResponse("/login/first/password", status_code=303)
    return _page(request, "pin")


@router.post("/login/first/pin", response_class=HTMLResponse)
def choose_pin(
    request: Request, db: DbSession, now: Now,
    pin: Annotated[str, Form()] = "", repeated: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    pending = _pending(request)
    if pending is None or pending.get("ticket"):
        return RedirectResponse("/login/first", status_code=303)
    user = db.get(accounts.User, pending["uid"])
    if user is None or not user.active or user.deleted:
        request.session.pop(KEY, None)
        return RedirectResponse("/login/first", status_code=303)
    if pin != repeated:
        return _page(request, "pin", 422, error=t(request, "The two PINs are not the same."))
    try:
        auth.set_pin(db, request.app.state.hasher, user, pin, now=now, actor_id=user.id)
    except auth.AuthError as error:
        db.rollback()
        return _page(request, "pin", 422, error=t(request, str(error)))
    db.commit()
    request.session.pop(KEY, None)
    auth.start_session(request, user.id, now)
    return RedirectResponse("/", status_code=303)
