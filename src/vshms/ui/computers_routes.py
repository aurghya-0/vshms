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
from vshms.sync import clashes, device, inbox, logins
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
                   "parked": inbox.parked_reasons(db), "clashes": clashes.clashes(db),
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


@router.post(PATH + "/clashes/{parked_id}")
def rename_clash(
    request: Request, db: DbSession, admin: Admin, now: Now, parked_id: int,
    new_code: Annotated[str, Form()] = "",
) -> Response:  # fmt: skip
    """Give the row made here a new code, so the other computer's row with that code fits."""
    try:
        fitted = clashes.rename_ours(db, parked_id=parked_id, new_code=new_code,
                                     clock=request.app.state.hlc, actor_id=admin.user_id,
                                     now=now)  # fmt: skip
    except clashes.ClashError as refused:
        db.rollback()
        return RedirectResponse(f"{PATH}?problem={quote(t(request, str(refused)))}",
                                status_code=303)  # fmt: skip
    db.commit()
    runner = getattr(request.app.state, "sync_runner", None)
    if runner is not None:
        runner.wake()  # send the new code to the other computers now
    if fitted:
        done = t(request, "The code is changed and the other computer's record is saved here.")
    else:
        done = t(request, "The code is changed. The other record is saved at the next sync.")
    return RedirectResponse(f"{PATH}?done={quote(done)}", status_code=303)
