"""Reports (docs/CLOSING.md, part 3): every computer's closings, collections, the daily census,
doctor-wise revenue and outstanding dues, each over a date range, on screen, as a CSV file and
printed on A4. Needs ``reports.view``.

The pharmacy tabs (sales by day, sales by medicine, the Schedule H1, X and narcotics registers;
owner's decisions, 08-12-2026) show while the pharmacy is switched on, to ``reports.view`` and
also to whoever may dispense scheduled drugs (pharmacists), who see nothing else here. Their days
are calendar days.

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

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from vshms.api.deps import DbSession, Now
from vshms.billing import closing
from vshms.core import modules
from vshms.core.clock import INDIA
from vshms.core.permissions import Principal, current_user
from vshms.i18n import t
from vshms.reports import pharmacy
from vshms.reports import services as reports
from vshms.stock.models import DrugSchedule
from vshms.ui import filters, stockfmt
from vshms.ui.ipd_routes import room_gst
from vshms.ui.printing import context as print_context
from vshms.ui.routes import render

router = APIRouter()
Signed = Annotated[Principal, Depends(current_user)]
READERS = frozenset({"reports.view"})
PHARMACY_READERS = frozenset({"reports.view", "pharmacy.dispense_scheduled"})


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
    pharmacy: bool = False  # a pharmacy tab: calendar days, shown while the pharmacy is on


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
    Report("discounts", _("Discounts"),
           _("Every bill with a discount: who gave it and why. Cancelled bills are left out."),
           True),
    Report("dues", _("Outstanding dues"),
           _("What patients owe now: bills not fully paid, and stays whose charges are more than "
             "the deposits kept."), False),
    Report("pharmacy", _("Pharmacy sales"),
           _("Counter sales and returns at MRP by day, and medicines charged to inpatients."),
           True, pharmacy=True),
    Report("medicines", _("Sales by medicine"),
           _("Each medicine sold, returned and net over the days, counter and inpatients "
             "together."), True, pharmacy=True),
    Report("h1", _("Schedule H1 register"),
           _("Who was given each Schedule H1 medicine, on whose prescription. Every look at the "
             "register is recorded."), True, pharmacy=True),
    Report("x", _("Schedule X register"),
           _("Who was given each Schedule X medicine, on whose prescription. Every look at the "
             "register is recorded."), True, pharmacy=True),
    Report("ndps", _("Narcotics (NDPS) register"),
           _("Who was given each narcotic, on whose prescription, and who countersigned. Every "
             "look at the register is recorded."), True, pharmacy=True),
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


def _discounts(db: Session, first: date, last: date) -> Table:
    found = reports.discounts(db, first, last)
    rows: list[list[Cell]] = [
        [r.day, r.number, Word(r.kind), r.patient, r.uhid, r.doctor, r.billed_by,
         Money(r.subtotal_paise), Money(r.discount_paise), r.reason]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), len(rows), None, None, None, None, None,
                          _sum(rows, 7), _sum(rows, 8), None]  # fmt: skip
    return Table([_("Date"), _("Bill"), _("What"), _("Patient"), _("UHID"), _("Doctor"),
                  _("Billed by"), _("Bill before discount ₹"), _("Discount ₹"), _("Reason")],
                 rows, totals)  # fmt: skip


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


def _pharmacy(db: Session, first: date, last: date) -> Table:
    found = pharmacy.days(db, first, last)
    rows: list[list[Cell]] = [
        [r.day, r.sales, Money(r.sold_paise), Money(r.returned_paise), Money(r.net_paise),
         r.unpriced_lines, Money(r.inpatient_paise)]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), _count(rows, 1), *(_sum(rows, i) for i in (2, 3, 4)),
                          _count(rows, 5), _sum(rows, 6)]  # fmt: skip
    return Table([_("Day"), _("Sales"), _("Sales ₹"), _("Returns ₹"), _("Net ₹"),
                  _("Lines with no MRP"), _("To inpatients ₹")], rows, totals,
                 _("Sales, returns and net are counter money at the MRP sold at. Medicines for "
                   "inpatients are charged on their IPD bill instead."))  # fmt: skip


def _medicines(db: Session, first: date, last: date) -> Table:
    found = pharmacy.medicines(db, first, last)
    rows: list[list[Cell]] = [
        [r.medicine, r.schedule, r.sold, r.returned, r.net_units, Money(r.sold_paise),
         Money(r.returned_paise), Money(r.net_paise)]
        for r in found
    ]  # fmt: skip
    totals: list[Cell] = [Word(_("Total")), None, None, None, None,
                          *(_sum(rows, i) for i in (5, 6, 7))]  # fmt: skip
    return Table([_("Medicine"), _("Schedule"), _("Sold"), _("Returned"), _("Net"),
                  _("Sales ₹"), _("Returns ₹"), _("Net ₹")], rows, totals,
                 _("Quantities are in tablets, ml or pieces, not packs."))  # fmt: skip


REGISTERS = {"h1": DrugSchedule.H1, "x": DrugSchedule.X, "ndps": DrugSchedule.NDPS}


def _register(
    db: Session, schedule: DrugSchedule, first: date, last: date, user: Principal, now: datetime
) -> Table:
    found = pharmacy.register(db, schedule, first, last, actor_id=user.user_id, now=now)
    narcotics = schedule == DrugSchedule.NDPS  # a second person countersigns each line
    rows: list[list[Cell]] = [
        [r.day, r.patient, r.address, r.prescriber, r.prescriber_reg_no, r.prescription_ref,
         r.medicine, r.batch_no, r.quantity, r.dispensed_by,
         *([r.countersigned_by] if narcotics else [])]
        for r in found
    ]  # fmt: skip
    return Table([_("Date"), _("Patient"), _("Address"), _("Prescriber"), _("Registration no."),
                  _("Prescription"), _("Medicine"), _("Batch"), _("Quantity"),
                  _("Dispensed by"), *([_("Countersigned by")] if narcotics else [])],
                 rows)  # fmt: skip


BUILDERS: dict[str, Callable[[Session, date, date], Table]] = {
    "collections": _collections, "closings": _closings, "census": _census, "doctors": _doctors,
    "pharmacy": _pharmacy, "medicines": _medicines, "discounts": _discounts,
}  # fmt: skip


def _day(text: str, fallback: date) -> date:
    try:
        return date.fromisoformat(text) if text else fallback
    except ValueError:
        return fallback


def _visible(db: Session, user: Principal) -> list[Report]:
    """The tabs this person may open, in menu order."""
    pharmacy_on = "pharmacy" in modules.enabled_codes(db)
    return [
        r for r in REPORTS
        if (bool(user.permissions & PHARMACY_READERS) and pharmacy_on if r.pharmacy
            else bool(user.permissions & READERS))
    ]  # fmt: skip


def _pick(db: Session, user: Principal, kind: str) -> tuple[list[Report], Report]:
    """The tabs to show and the one asked for: 403 if this person may not open it, 404 if it is
    a pharmacy tab while the pharmacy is switched off."""
    visible = _visible(db, user)
    asked = BY_CODE.get(kind)
    if asked is not None and asked in visible:
        return visible, asked
    if asked is None and visible:
        return visible, visible[0]
    if asked is not None and asked.pharmacy and user.permissions & PHARMACY_READERS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The pharmacy is switched off")
    raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have permission")


def _choice(
    db: Session, user: Principal, now: datetime, kind: str, first: str, last: str
) -> dict[str, Any]:
    tabs, report = _pick(db, user, kind)
    today = (
        now.astimezone(INDIA).date() if report.pharmacy  # the pharmacy keeps calendar days
        else closing.day_of(now, closing.policy(db).day_ends_min)
    )  # fmt: skip
    end = _day(last, today)
    return {"report": report, "reports": tabs, "first": _day(first, end), "last": end,
            "today": today,
            "yesterday": today - timedelta(days=1),
            "month_start": today.replace(day=1)}  # fmt: skip


def _table(
    request: Request, db: Session, user: Principal, now: datetime, chosen: dict[str, Any]
) -> Table:
    report: Report = chosen["report"]
    if not report.dated:
        return _dues(db, now, request)
    if report.code in REGISTERS:
        table = _register(db, REGISTERS[report.code], chosen["first"], chosen["last"], user, now)
        db.commit()  # the audited read
        return table
    return BUILDERS[report.code](db, chosen["first"], chosen["last"])


def _query(chosen: dict[str, Any]) -> str:
    return f"first={chosen['first'].isoformat()}&last={chosen['last'].isoformat()}"


@router.get("/reports", response_class=HTMLResponse)
def reports_page(
    request: Request, db: DbSession, user: Signed, now: Now, kind: str = "", first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, user, now, kind, first, last)
    table, problem = None, ""
    try:
        table = _table(request, db, user, now, chosen)
    except reports.ReportError as error:
        problem = str(error)
    return render(request, "reports/index.html", chosen | {
        "nav": "reports", "problem": problem,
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
    request: Request, db: DbSession, user: Signed, now: Now, kind: str, first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, user, now, kind, first, last)
    try:
        table = _table(request, db, user, now, chosen)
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
    request: Request, db: DbSession, user: Signed, now: Now, kind: str, first: str = "",
    last: str = "",
) -> Response:  # fmt: skip
    chosen = _choice(db, user, now, kind, first, last)
    back = f"/reports?kind={chosen['report'].code}&{_query(chosen)}"
    try:
        table = _table(request, db, user, now, chosen)
    except reports.ReportError as error:
        return Response(t(request, str(error)), status_code=400)
    return render(request, "print/report_a4.html",
                  print_context(request, back, **chosen, table=_shown(request, table)))  # fmt: skip
