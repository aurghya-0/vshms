"""Settings → Audit log: who did what and when (vshms.core.audit_log), and a check that the log
has not been altered (vshms.core.audit.verify_chain). Needs "audit.view"."""

import csv
import io
from datetime import date
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from vshms.api.deps import DbSession
from vshms.core import audit, audit_log
from vshms.core.permissions import Principal
from vshms.ui import filters
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter()
Viewer = Annotated[Principal, Depends(require_ui("audit.view"))]


def _(text: str) -> str:  # marks a message for extraction; translated in the template
    return text


# What verify_chain reports, marked for translation.
REASONS = (
    _("an event is missing or out of order"),
    _("the link to the previous event is broken"),
    _("the event was changed"),
)


def _day(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _safe(text: str) -> str:
    """A cell a spreadsheet will not run as a formula."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text


@router.get("/settings/audit", response_class=HTMLResponse)
def audit_page(
    request: Request, db: DbSession, _: Viewer, since: str = "", until: str = "",
    who: str = "", area: str = "", page: int = 1, check: str = "",
) -> Response:  # fmt: skip
    found = audit_log.search(db, since=_day(since), until=_day(until), actor_id=who, area=area,
                             page=page)  # fmt: skip
    chosen = {"since": since, "until": until, "who": who, "area": area}
    return render(request, "settings/audit.html", {
        "found": found, "chosen": chosen, "filters": urlencode(chosen),
        "areas": audit_log.areas(db), "people": audit_log.people(db),
        "chain": audit.verify_chain(db) if check else None, "nav": "audit",
    })  # fmt: skip


@router.get("/settings/audit.csv")
def audit_csv(
    db: DbSession, _: Viewer, since: str = "", until: str = "", who: str = "", area: str = ""
) -> Response:
    found = audit_log.search(db, since=_day(since), until=_day(until), actor_id=who, area=area,
                             limit=audit_log.EXPORT_LIMIT)  # fmt: skip
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Date", "Time", "Person", "Action", "Record", "Record id", "Details",
                     "Computer chain", "Number in chain"])  # fmt: skip
    for entry in found.entries:
        e = entry.event
        writer.writerow([_safe(v) for v in (
            filters.dmy(entry.when), entry.when.strftime("%H:%M:%S"), entry.who, e.action,
            e.entity_type, e.entity_id, entry.detail, e.chain, str(e.seq),
        )])  # fmt: skip
    return Response(
        out.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )
