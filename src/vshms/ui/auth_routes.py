"""Sign-in, quick user switching with a PIN, and sign-out (task B3).

Routes stay thin: read the form, call ``vshms.core.auth``, commit, render. The PIN is four boxes
on the screen (``pin1`` to ``pin4``); the password form is the fallback for people without a PIN.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now
from vshms.core import auth
from vshms.core.clock import INDIA
from vshms.ui import formparse
from vshms.ui.routes import render

router = APIRouter()


def safe_next(value: str) -> str:
    """Only a path inside this app: never another site, never a protocol-relative ``//host``."""
    if value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def _page(
    request: Request, db: DbSession, *, mode: str, chosen: str = "", error: str = "",
    next_url: str = "", status_code: int = 200,
) -> Response:  # fmt: skip
    people = auth.people_with_pin(db)
    locked = auth.locked_user_id(request)
    chosen = chosen or locked
    if not any(p.user_id == chosen for p in people):
        chosen = people[0].user_id if people else ""
    context = {
        "people": people,
        "chosen": chosen,
        "error": error,
        "mode": mode,
        "next_url": next_url,
        "no_users": not auth.has_users(db),
        "locked_name": next((p.name for p in people if p.user_id == locked), ""),
        "nav": "",
    }  # fmt: skip
    return render(request, "auth/login.html", context, status_code=status_code)


def _refusal(error: auth.SignInError, *, is_pin: bool) -> tuple[str, int]:
    """Plain words for a refused sign-in, and the HTTP status."""
    if error.reason == "locked" and error.locked_until is not None:
        until = error.locked_until.astimezone(INDIA).strftime("%I:%M %p")
        return f"Too many wrong tries. This account is locked until {until}.", 429
    if error.reason == "wrong" and is_pin:
        left = error.attempts_left
        return f"That PIN is not right. {left} {'try' if left == 1 else 'tries'} left.", 401
    if is_pin:
        return "That PIN is not right.", 401
    return "Wrong username or password.", 401


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: DbSession, mode: str = "pin", next: str = "") -> Response:
    return _page(request, db, mode="password" if mode == "password" else "pin",
                 next_url=safe_next(next))  # fmt: skip


@router.post("/login")
async def login_pin(request: Request, db: DbSession, now: Now) -> Response:
    form = await request.form()
    user_id = formparse.text(form, "user")
    pin = "".join(formparse.text(form, f"pin{i}") for i in range(1, auth.PIN_LENGTH + 1))
    next_url = safe_next(formparse.text(form, "next"))
    if not (pin.isascii() and pin.isdigit() and len(pin) == auth.PIN_LENGTH):
        return _page(request, db, mode="pin", chosen=user_id, next_url=next_url,
                     error=f"Enter all {auth.PIN_LENGTH} digits of the PIN.",
                     status_code=422)  # fmt: skip
    try:
        user = auth.sign_in_pin(db, request.app.state.hasher, user_id=user_id, pin=pin, now=now)
    except auth.SignInError as error:
        db.commit()  # keep the failure count and the audit event
        message, code = _refusal(error, is_pin=True)
        return _page(request, db, mode="pin", chosen=user_id, next_url=next_url, error=message,
                     status_code=code)  # fmt: skip
    db.commit()
    auth.start_session(request, user.id, now)
    return RedirectResponse(next_url, status_code=303)


@router.post("/login/password")
async def login_password(request: Request, db: DbSession, now: Now) -> Response:
    form = await request.form()
    next_url = safe_next(formparse.text(form, "next"))
    try:
        user = auth.sign_in_password(
            db, request.app.state.hasher, username=formparse.text(form, "username"),
            password=str(form.get("password") or ""), now=now,
        )  # fmt: skip
    except auth.SignInError as error:
        db.commit()
        message, code = _refusal(error, is_pin=False)
        return _page(request, db, mode="password", next_url=next_url, error=message,
                     status_code=code)  # fmt: skip
    db.commit()
    auth.start_session(request, user.id, now)
    return RedirectResponse(next_url, status_code=303)


@router.post("/logout")
def logout(request: Request, db: DbSession, now: Now) -> Response:
    principal = request.app.state.authenticate(request)
    if principal is not None:
        auth.sign_out(db, user_id=principal.user_id, now=now)
        db.commit()
    auth.end_session(request)
    return RedirectResponse("/login", status_code=303)
