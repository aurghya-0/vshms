"""Reports (docs/CLOSING.md, part 3): every computer's closings, collections, the daily census,
doctor-wise revenue and outstanding dues, each over a date range, on screen, as a CSV file and
printed on A4. Needs ``reports.view``.

Each report becomes one ``Table`` (headings, typed cells, a totals row) so the screen, the CSV
file and the printout always show the same thing. Thin: parse, call
``vshms.reports.services``, render.
"""

import csv
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now
from vshms.billing import closing
from vshms.core.permissions import Principal
from vshms.i18n import t
from vshms.reports import services as reports
from vshms.ui import filters, stockfmt
from vshms.ui.access import require_ui
from vshms.ui.ipd_routes import room_gst
from vshms.ui.printing import context as print_context
from vshms.ui.routes import render

router = APIRouter()
Viewer = Annotated[Principal, Depends(require_ui("reports.view"))]


def _(text: str) -> str:  # marks text for message extraction; the template or t() translates it
    return text


@dataclass(frozen=True)
class Money:
    paise: int


@dataclass(frozen=True)
class Word:
    """Text to translate; a plain ``str`` (a name, a number) is shown as it is."""

    text: str


Cell = str | int | date | Money | Word | None

# Words the reports service returns, marked here so they are extracted for translation.
SERVICE_WORDS = (
    _("OPD bills"), _("IPD bills"), _("IPD deposits and refunds"), _("OPD bill"), _("IPD bill"),
    _("IPD stay"), _("No doctor named"), _("This computer, by itself"),
)  # fmt: skip


@dataclass(frozen=True)
class Table:
    headings: list[str]
    rows: list[list[Cell]]
    totals: list[Cell] | None = None
    note: str = ""


@dataclass(frozen=True)
class Report:
    code: str
    title: str
    about: str
    dated: bool  # False: the report is "as of now" and takes no date range


REPORTS = [
    Report("collections", _("Collections"),
           _("Money taken less money given back, by day, computer and what it was for."), True),
    Report("closings", _("Closings"),
           _("Each computer's closing for each day, and whether cash was counted."), True),
    Report("census", _("Daily census"),
           _("OPD visits, new patients, admissions, discharges and patients in hospital at "
             "midnight."), True),
    Report("doctors", _("Doctor-wise revenue"),
           _("Amounts billed by doctor (billed, not collected). Cancelled bills are left out."),
           True),
    Report("dues", _("Outstanding dues"),
           _("What patients owe now: bills not fully paid, and stays whose charges are more than "
             "the deposits kept."), False),
]  # fmt: skip
BY_CODE = {r.code: r for r in REPORTS}


def _sum(rows: Sequence[Sequence[Cell]], column: int) -> Money:
    return Money(sum(c.paise for row in rows if isinstance(c := row[column], Money)))


def _count(rows: Sequence[Sequence[Cell]], column: int) -> int:
    return sum(c for row in rows if isinstance(c := row[column], int))


def _collections(db: Session, first: date, last: date) -> Table:
    found = reports.collections(db, first, last)
    rows: list[list[Cell]] = [
        [r.day, r.computer, Word(r.source), Money(r.cash_paise), Money(r.upi_paise),
         Money(r.card_paise), Money(r.total_paise), r.entries]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), None, None, *(_sum(rows, i) for i in range(3, 7)),
                          _count(rows, 7)]  # fmt: skip
    return Table([_("Day"), _("Computer"), _("For"), _("Cash ₹"), _("UPI ₹"), _("Card ₹"),
                  _("Total ₹"), _("Entries")], rows, totals,
                 _("The day ends at the time set for closing."))  # fmt: skip


def _closings(db: Session, first: date, last: date) -> Table:
    found = reports.closings(db, first, last)
    rows: list[list[Cell]] = []
    for r in found:
        counted: Cell = (
            Word(_("Not counted")) if r.counted_paise is None else Money(r.counted_paise)
        )
        difference = None if r.difference_paise is None else Money(r.difference_paise)
        rows.append([r.day, r.computer, Money(r.cash_paise), Money(r.upi_paise),
                     Money(r.card_paise), Money(r.total_paise), counted, difference,
                     Word(r.closed_by) if r.automatic else r.closed_by,
                     r.reason])  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), None, *(_sum(rows, i) for i in range(2, 6)),
                          _sum(rows, 6), _sum(rows, 7), None, None]  # fmt: skip
    return Table([_("Day"), _("Computer"), _("Cash ₹"), _("UPI ₹"), _("Card ₹"), _("Total ₹"),
                  _("Cash counted ₹"), _("Short or over ₹"), _("Closed by"), _("Reason")],
                 rows, totals,
                 _("A day with no money on a computer has no closing."))  # fmt: skip


def _census(db: Session, first: date, last: date) -> Table:
    found = reports.census(db, first, last)
    rows: list[list[Cell]] = [
        [r.day, r.opd_visits, r.new_patients, r.admissions, r.discharges, r.in_hospital]
        for r in found
    ]
    totals: list[Cell] = [Word(_("Total")), *(_count(rows, i) for i in range(1, 5)), None]
    return Table([_("Day"), _("OPD visits"), _("First visits"), _("Admissions"),
                  _("Discharges"), _("In hospital at midnight")], rows, totals)  # fmt: skip


def _doctors(db: Session, first: date, last: date) -> Table:
    found = reports.doctor_revenue(db, first, last)
    rows: list[list[Cell]] = [
        [Word(r.doctor) if r.doctor == reports.NO_DOCTOR else r.doctor, r.opd_bills,
         Money(r.opd_paise), r.ipd_bills, Money(r.ipd_bill_paise), Money(r.ipd_charges_paise),
         Money(r.total_paise)]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), _count(rows, 1), _sum(rows, 2), _count(rows, 3),
                          _sum(rows, 4), _sum(rows, 5), _sum(rows, 6)]  # fmt: skip
    return Table([_("Doctor"), _("OPD bills"), _("OPD ₹"), _("IPD bills"), _("IPD bills ₹"),
                  _("Ward charges ₹"), _("Total ₹")], rows, totals,
                 _("Ward charges are for stays in a bed, under the admitting doctor, by the day "
                   "they are for."))  # fmt: skip


def _dues(db: Session, now: datetime, request: Request) -> Table:
    found = reports.dues(db, now=now, room_gst=room_gst(request))
    rows: list[list[Cell]] = [
        [r.day, Word(r.kind), r.number, r.patient, r.uhid, Money(r.billed_paise),
         Money(r.paid_paise), Money(r.owed_paise), Word(_("In hospital")) if r.in_hospital else ""]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), None, None, None, None, _sum(rows, 5), _sum(rows, 6),
                          _sum(rows, 7), None]  # fmt: skip
    return Table([_("Date"), _("What"), _("Number"), _("Patient"), _("UHID"), _("Billed ₹"),
                  _("Paid ₹"), _("Owed ₹"), _("Now")], rows, totals,
                 _("For a stay, paid is the deposits kept."))  # fmt: skip


BUILDERS: dict[str, Callable[[Session, date, date], Table]] = {
    "collections": _collections, "closings": _closings, "census": _census, "doctors": _doctors,
}  # fmt: skip


def _day(text: str, fallback: date) -> date:
    try:
        return date.fromisoformat(text) if text else fallback
    except ValueError:
        return fallback


def _choice(db: Session, now: datetime, kind: str, first: str, last: str) -> dict[str, Any]:
    report = BY_CODE.get(kind, REPORTS[0])
    today = closing.day_of(now, closing.policy(db).day_ends_min)
    end = _day(last, today)
    return {"report": report, "first": _day(first, end), "last": end, "today": today,
            "yesterday": today - timedelta(days=1),
            "month_start": today.replace(day=1)}  # fmt: skip


def _table(request: Request, db: Session, now: datetime, chosen: dict[str, Any]) -> Table:
    report: Report = chosen["report"]
    if not report.dated:
        return _dues(db, now, request)
    return BUILDERS[report.code](db, chosen["first"], chosen["last"])


def _query(chosen: dict[str, Any]) -> str:
    return f"first={chosen['first'].isoformat()}&last={chosen['last'].isoformat()}"


@router.get("/reports", response_class=HTMLResponse)
def reports_page(
    request: Request, db: DbSession, _v: Viewer, now: Now, kind: str = "", first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, now, kind, first, last)
    table, problem = None, ""
    try:
        table = _table(request, db, now, chosen)
    except reports.ReportError as error:
        problem = str(error)
    return render(request, "reports/index.html", chosen | {
        "nav": "reports", "reports": REPORTS, "problem": problem,
        "table": _shown(request, table) if table is not None else None,
        "range_query": _query(chosen),
    })  # fmt: skip


def _csv_cell(request: Request, cell: Cell) -> str:
    if isinstance(cell, Money):
        return f"{Decimal(cell.paise) / 100:.2f}"  # plain figures for a spreadsheet
    return _text(request, cell)


def _text(request: Request, cell: Cell) -> str:
    if isinstance(cell, Money):
        return filters.inr(stockfmt.paise_to_rupees(cell.paise))
    if isinstance(cell, Word):
        return t(request, cell.text)
    if isinstance(cell, date):
        return filters.dmy(cell)
    return "" if cell is None else str(cell)


def _shown(request: Request, table: Table) -> dict[str, Any]:
    """The table as the screen and the printout show it: text, and which columns are figures."""
    sample = [*table.rows, *([table.totals] if table.totals else [])]
    numeric = [
        any(isinstance(row[i], Money | int) and not isinstance(row[i], bool) for row in sample)
        for i in range(len(table.headings))
    ]
    return {
        "headings": [t(request, h) for h in table.headings], "numeric": numeric,
        "rows": [[_text(request, c) for c in row] for row in table.rows],
        "totals": [_text(request, c) for c in table.totals] if table.totals else None,
        "note": t(request, table.note) if table.note else "",
    }  # fmt: skip


@router.get("/reports/{kind}.csv")
def reports_csv(
    request: Request, db: DbSession, _v: Viewer, now: Now, kind: str, first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, now, kind, first, last)
    try:
        table = _table(request, db, now, chosen)
    except reports.ReportError as error:
        return Response(t(request, str(error)), status_code=400)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([t(request, h) for h in table.headings])
    for row in [*table.rows, *([table.totals] if table.totals else [])]:
        writer.writerow([_csv_cell(request, c) for c in row])
    report: Report = chosen["report"]
    name = (f"{report.code}-{chosen['first'].isoformat()}-to-{chosen['last'].isoformat()}"
            if report.dated else f"{report.code}-{chosen['today'].isoformat()}")  # fmt: skip
    return Response(
        out.getvalue().encode("utf-8-sig"),  # the BOM lets Excel read Indian scripts
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


@router.get("/reports/{kind}/print", response_class=HTMLResponse)
def reports_print(
    request: Request, db: DbSession, _v: Viewer, now: Now, kind: str, first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, now, kind, first, last)
    back = f"/reports?kind={chosen['report'].code}&{_query(chosen)}"
    try:
        table = _table(request, db, now, chosen)
    except reports.ReportError as error:
        return Response(t(request, str(error)), status_code=400)
    return render(request, "print/report_a4.html",
                  print_context(request, back, **chosen, table=_shown(request, table)))  # fmt: skip
