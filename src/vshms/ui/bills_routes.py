"""The bills list: find and reprint an earlier OPD or IPD bill. Thin: parse, call
``vshms.billing.register``, render."""

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from vshms.api.deps import DbSession, Now, enabled_for
from vshms.billing import register
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter()
Viewer = Annotated[Principal, Depends(require_ui("billing.view"))]
DEFAULT_DAYS = 30


def _day(text: str, fallback: date) -> date:
    try:
        return date.fromisoformat(text) if text else fallback
    except ValueError:
        return fallback


@router.get("/billing/bills", response_class=HTMLResponse)
def bills_page(
    request: Request, db: DbSession, user: Viewer, now: Now, start: str = "", end: str = "",
    q: str = "",
) -> Response:  # fmt: skip
    today = now.astimezone(INDIA).date()
    last = _day(end, today)
    first = _day(start, last - timedelta(days=DEFAULT_DAYS - 1))
    if first > last:
        first, last = last, first
    modules = enabled_for(request)
    found = register.bills(
        db, start=first, end=last, text=q, opd="opd" in modules,
        ipd="ipd" in modules and "ipd.view" in user.permissions, stay="ipdbill" in modules,
    )  # fmt: skip
    return render(request, "billing/list.html", {
        "nav": "bills", "found": found, "start": first, "end": last, "q": q,
        "kinds": {"opd": "OPD", "stay": "IPD", "interim": "IPD interim", "final": "IPD final"},
    })  # fmt: skip
