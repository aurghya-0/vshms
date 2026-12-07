"""Sign-in, quick user switching with a PIN, and sign-out (task B3).

Routes stay thin: read the form, call ``vshms.core.auth``, commit, render. The PIN is four boxes
on the screen (``pin1`` to ``pin4``). There are no passwords on the local app.
"""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from vshms.admin import staff
from vshms.api.deps import DbSession, Now
from vshms.core import accounts, auth
from vshms.core.clock import INDIA
from vshms.core.permissions import CATALOGUE, Principal, current_user
from vshms.i18n import LANGUAGES, t
from vshms.ui import formparse
from vshms.ui.routes import render

router = APIRouter()


def safe_next(value: str) -> str:
    """Only a path inside this app: never another site, never a protocol-relative ``//host``."""
    if value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def _page(
    request: Request,
    db: DbSession,
    *,
    chosen: str = "",
    error: str = "",
    next_url: str = "",
    status_code: int = 200,
    setup: dict[str, str] | None = None,
) -> Response:
    people = auth.people_with_pin(db)
    locked = auth.locked_user_id(request)
    chosen = chosen or locked
    if not any(p.user_id == chosen for p in people):
        chosen = people[0].user_id if people else ""
    context = {
        "people": people,
        "chosen": chosen,
        "error": error,
        "next_url": next_url,
        "no_users": not auth.has_users(db),
        # Online and connected: a person new to this computer signs in with their password.
        "first_signin": bool(request.app.state.settings.online and request.app.state.enrolled),
        "locked_name": next((p.name for p in people if p.user_id == locked), ""),
        "setup": setup or {},
        "nav": "",
    }  # fmt: skip
    return render(request, "auth/login.html", context, status_code=status_code)


def _refusal(request: Request, error: auth.SignInError) -> tuple[str, int]:
    """Plain words for a refused sign-in, and the HTTP status."""
    if error.reason == "locked" and error.locked_until is not None:
        until = error.locked_until.astimezone(INDIA).strftime("%I:%M %p")
        text = t(request, "Too many wrong tries. This account is locked until %(time)s.")
        return text % {"time": until}, 429
    if error.reason == "wrong":
        left = error.attempts_left
        if left == 1:
            return t(request, "That PIN is not right. 1 try left."), 401
        return t(request, "That PIN is not right. %(left)d tries left.") % {"left": left}, 401
    return t(request, "That PIN is not right."), 401


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: DbSession, next: str = "") -> Response:
    return _page(request, db, next_url=safe_next(next))


@router.post("/login")
async def login_pin(request: Request, db: DbSession, now: Now) -> Response:
    form = await request.form()
    user_id = formparse.text(form, "user")
    pin = "".join(formparse.text(form, f"pin{i}") for i in range(1, auth.PIN_LENGTH + 1))
    next_url = safe_next(formparse.text(form, "next"))
    if not (pin.isascii() and pin.isdigit() and len(pin) == auth.PIN_LENGTH):
        return _page(request, db, chosen=user_id, next_url=next_url,
                     error=t(request, "Enter all 4 digits of the PIN."),
                     status_code=422)  # fmt: skip
    try:
        user = auth.sign_in_pin(db, request.app.state.hasher, user_id=user_id, pin=pin, now=now)
    except auth.SignInError as error:
        db.commit()  # keep the failure count and the audit event
        message, code = _refusal(request, error)
        return _page(request, db, chosen=user_id, next_url=next_url, error=message,
                     status_code=code)  # fmt: skip
    db.commit()
    auth.start_session(request, user.id, now)
    return RedirectResponse(next_url, status_code=303)


@router.post("/login/setup")
async def setup_first_admin(request: Request, db: DbSession, now: Now) -> Response:
    """The installed program's first administrator, made on the sign-in screen: only while no
    one has been set up on this computer (the same rule as ``vshms create-admin``), and not on
    a computer connected to the cloud, where people come from the hospital's records."""
    connected = bool(request.app.state.settings.online and request.app.state.enrolled)
    if auth.has_users(db) or connected:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    values = {key: formparse.text(form, key) for key in ("full_name", "username")}
    pin, again = formparse.text(form, "pin"), formparse.text(form, "pin_again")
    problem = ""
    if not values["full_name"] or not values["username"]:
        problem = t(request, "Enter the name and a username.")
    elif not (pin.isascii() and pin.isdigit() and len(pin) == auth.PIN_LENGTH):
        problem = t(request, "The PIN must be 4 digits.")
    elif pin != again:
        problem = t(request, "The two PINs do not match.")
    if not problem:
        try:
            user = auth.create_admin(
                db, request.app.state.hasher, username=values["username"],
                full_name=values["full_name"], pin=pin, now=now,
            )  # fmt: skip
        except (accounts.AccountError, auth.AuthError) as error:
            db.rollback()
            problem = str(error)
    if problem:
        return _page(request, db, error=problem, setup=values, status_code=422)
    db.commit()
    auth.start_session(request, user.id, now)
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request, db: DbSession, now: Now) -> Response:
    principal = request.app.state.authenticate(request)
    if principal is not None:
        auth.sign_out(db, user_id=principal.user_id, now=now)
        db.commit()
    auth.end_session(request)
    return RedirectResponse("/login", status_code=303)


@router.post("/account/language")
async def change_language(
    request: Request, db: DbSession, user: Annotated[Principal, Depends(current_user)]
) -> Response:
    """Each person chooses the language of their own screens."""
    form = await request.form()
    language = formparse.text(form, "lang")
    if language in LANGUAGES:
        accounts.set_language(db, user_id=user.user_id, language=language)
        db.commit()
    return RedirectResponse(safe_next(formparse.text(form, "next")), status_code=303)


# ---- my profile ----------------------------------------------------------------------------------

Me = Annotated[Principal, Depends(current_user)]


@router.get("/account", response_class=HTMLResponse)
def my_profile(request: Request, db: DbSession, user: Me) -> Response:
    """Each person's own page: who they are, what they may do, their language and PIN."""
    person = db.get(accounts.User, user.user_id)
    if person is None:  # pragma: no cover - a signed-in user always exists
        return RedirectResponse("/login", status_code=303)
    roles = {r.code: r.name for r in db.scalars(select(accounts.Role))}
    return render(request, "account/profile.html", {
        "person": person, "nav": "account",
        "roles": [roles.get(code, code) for code in accounts.role_codes_for(db, user.user_id)],
        "can_do": sorted(CATALOGUE[p] for p in user.permissions if p in CATALOGUE),
        "doctor": staff.doctor_for(db, user.user_id), "languages": LANGUAGES,
        "done": request.query_params.get("done", ""),
        "problem": request.query_params.get("problem", ""),
    })  # fmt: skip


@router.post("/account/pin")
async def change_my_pin(request: Request, db: DbSession, user: Me, now: Now) -> Response:
    form = await request.form()
    new, again = formparse.text(form, "new"), formparse.text(form, "again")
    if new != again:
        return _account(problem="The two new PINs do not match")
    try:
        auth.change_own_pin(db, request.app.state.hasher, user_id=user.user_id,
                            current=formparse.text(form, "current"), new=new, now=now)  # fmt: skip
    except auth.SignInError as error:
        db.commit()  # keep the failed try: it counts towards the lockout
        if error.reason == "locked":
            return _account(problem="Too many wrong PINs. Try again later")
        return _account(problem="The current PIN is wrong")
    except auth.AuthError as error:
        db.rollback()
        return _account(problem=str(error))
    db.commit()
    return _account(done="Your PIN is changed")


def _account(done: str = "", problem: str = "") -> Response:
    query = f"problem={quote(problem)}" if problem else f"done={quote(done)}"
    return RedirectResponse(f"/account?{query}", status_code=303)
