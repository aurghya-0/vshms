"""Close the day (docs/CLOSING.md, part 2b): this computer's money for one of the hospital's days,
its closing, and the printed closing slip.

With closing by itself (the default) the screen shows what the computer closed; with manual
closing the person at the computer enters the cash counted here. Thin: parse, call
``vshms.billing.closing``, render.
"""

import math
from datetime import date, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now
from vshms.billing import closing
from vshms.core.accounts import User
from vshms.core.permissions import Principal
from vshms.db import this_device
from vshms.ui import formparse, stockfmt
from vshms.ui.access import require_ui
from vshms.ui.printing import context as print_context
from vshms.ui.printing import wrapped_rows
from vshms.ui.routes import render

router = APIRouter()
Closer = Annotated[Principal, Depends(require_ui("billing.close"))]

SOURCES = {
    "opd_bill": "OPD bill",
    "opd_cancel": "OPD bill cancelled",
    "ipd_deposit": "IPD deposit",
    "ipd_refund": "IPD refund",
    "ipd_cancel": "IPD receipt cancelled",
}
PAPERS = {"80": "print/closing_80.html", "a4": "print/closing_a4.html"}


def slip_height_mm(state: dict[str, Any], hospital: dict[str, Any]) -> int:
    """Roll-paper length for the 80 mm slip. Browsers ignore an automatic page height, so it is
    worked out from the rows, fitted to slips measured in Edge (about 110 mm for the fixed rows,
    6.5 mm a money entry, 4.5 mm a line of wrapped text) and rounded up, with a few mm spare.
    Text is counted at 36 letters a line, so a longer translation does not run short."""
    text_lines = wrapped_rows(hospital["name"], 24) - 1 if hospital["name"] else -1
    current = state["current"]
    if current is None:
        text_lines += 1
    elif current.automatic:
        text_lines += wrapped_rows("Closed by this computer when the day ended, 00-00-0000 "
                                   "00:00 PM. No cash was counted.", 36)  # fmt: skip
    else:
        rows = 2 if current.difference_paise else 1  # cash counted, short or over
        text_lines += rows + wrapped_rows(f"Closed by {state['who'][current.closed_by_id]}, "
                                          "00-00-0000 00:00 PM", 36)  # fmt: skip
        text_lines += wrapped_rows(f"Reason: {current.reason}", 36) if current.reason else 0
    if state["stale"]:
        text_lines += 3
    entries = len(state["taken"].entries)
    return math.ceil(110 + 6.5 * entries + 4.5 * text_lines) + 5


def _day(text: str, fallback: date) -> date:
    try:
        return date.fromisoformat(text) if text else fallback
    except ValueError:
        return fallback


def _who(db: Session, user_id: str) -> str:
    if user_id == closing.SYSTEM:
        return "This computer, by itself"
    user = db.get(User, user_id) if user_id else None
    return user.full_name if user is not None else ""


def _state(db: Session, now: datetime, day_text: str) -> dict[str, Any]:
    """Everything the screen and the slip show for one day on this computer."""
    rule = closing.policy(db)
    today = closing.day_of(now, rule.day_ends_min)
    day = min(_day(day_text, today), today)
    device_id = this_device(db)
    taken = closing.takings(db, device_id=device_id, day=day)
    current = closing.current_closing(db, device_id=device_id, day=day)
    history = closing.history(db, device_id=device_id, day=day)
    return {
        "day": day, "today": today, "rule": rule, "taken": taken, "current": current,
        "stale": current is not None and closing.out_of_date(current, taken),
        "history": history, "who": {c.closed_by_id: _who(db, c.closed_by_id) for c in history},
        "starts": closing.day_end(day - timedelta(days=1), rule.day_ends_min),
        "ends": closing.day_end(day, rule.day_ends_min), "sources": SOURCES, "device": device_id,
        "prev": day - timedelta(days=1), "next": day + timedelta(days=1) if day < today else None,
        "unclosed": closing.days_to_close(db, now=now) if rule.manual else [],
    }  # fmt: skip


@router.get("/billing/closing", response_class=HTMLResponse)
def closing_page(
    request: Request, db: DbSession, _: Closer, now: Now, day: str = "", done: str = "",
    problem: str = "",
) -> Response:  # fmt: skip
    state = _state(db, now, day)
    return render(request, "billing/closing.html",
                  state | {"nav": "closing", "done": done, "problem": problem})  # fmt: skip


@router.post("/billing/closing")
async def close_by_hand(request: Request, db: DbSession, user: Closer, now: Now) -> Response:
    """Close the day with the cash counted (manual closing only)."""
    form = await request.form()
    rule = closing.policy(db)
    day = _day(formparse.text(form, "day"), closing.day_of(now, rule.day_ends_min))
    back = f"/billing/closing?day={day.isoformat()}"
    try:
        if not rule.manual:
            raise closing.ClosingError(
                "This computer closes the day by itself; manual closing is off in Settings."
            )
        counted = stockfmt.parse_paise(formparse.text(form, "counted"))
        closing.close_day(
            db, day=day, cash_counted_paise=counted, reason=formparse.text(form, "reason"),
            actor_id=user.user_id, now=now, today=closing.day_of(now, rule.day_ends_min),
        )  # fmt: skip
        db.commit()
    except (closing.ClosingError, ValueError) as error:
        db.rollback()
        return RedirectResponse(f"{back}&problem={quote(str(error))}", status_code=303)
    return RedirectResponse(f"{back}&done={quote('The day is closed.')}", status_code=303)


@router.get("/billing/closing/print", response_class=HTMLResponse)
def print_closing(
    request: Request, db: DbSession, _: Closer, now: Now, day: str = "", paper: str = "80"
) -> Response:
    state = _state(db, now, day)
    template = PAPERS.get(paper, PAPERS["80"])
    back = f"/billing/closing?day={state['day']}"
    ctx = print_context(request, back, **state)
    ctx["page_height_mm"] = slip_height_mm(state, ctx["hospital"])
    return render(request, template, ctx)
