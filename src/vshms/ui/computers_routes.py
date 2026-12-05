"""Settings → Computers (permission ``admin.masters``), on connected online installs: the
hospital's enrolled computers, from the relay, and revoking a lost or stolen one. A revoked
computer's token stops working at once, so it can no longer push or pull (docs/SYNC.md)."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vshms.api.deps import DbSession, Now
from vshms.core import accounts
from vshms.core.permissions import Principal
from vshms.i18n import t
from vshms.sync import device, inbox, logins
from vshms.ui import relay_words
from vshms.ui.access import require_ui
from vshms.ui.connect_routes import relay_for
from vshms.ui.routes import render

router = APIRouter()
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]
PATH = "/settings/computers"


@router.get(PATH, response_class=HTMLResponse)
def computers_page(
    request: Request, db: DbSession, _: Admin, now: Now, done: str = "", problem: str = ""
) -> Response:
    enrolment = device.current(db)
    if not request.app.state.settings.online or enrolment is None:
        return RedirectResponse("/", status_code=303)
    found: list[logins.Computer] = []
    error = ""
    try:
        found = logins.computers(db, relay_for(request, db), now)
    except logins.LoginError as refused:
        db.commit()  # keeps a "revoked" note, if that was the reason
        error = relay_words.message(request, refused.code, refused.until)
    return render(request, "settings/computers.html",
                  {"computers": found, "enrolment": enrolment, "error": error, "done": done,
                   "parked": inbox.parked_reasons(db),
                   "problem": problem, "nav": "computers"})  # fmt: skip


@router.post(PATH + "/{device_id}/revoke")
def revoke_computer(
    request: Request, db: DbSession, admin: Admin, now: Now, device_id: str,
    my_password: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    actor = db.get(accounts.User, admin.user_id)
    if actor is None or device.current(db) is None:
        return RedirectResponse(PATH, status_code=303)
    try:
        logins.revoke(db, relay_for(request, db), actor=actor, actor_password=my_password,
                      device_id=device_id, now=now)  # fmt: skip
    except logins.LoginError as refused:
        db.commit()
        problem = relay_words.message(request, refused.code, refused.until)
        return RedirectResponse(f"{PATH}?problem={quote(problem)}", status_code=303)
    db.commit()
    return RedirectResponse(f"{PATH}?done={quote(t(request, 'The computer is revoked.'))}",
                            status_code=303)  # fmt: skip
