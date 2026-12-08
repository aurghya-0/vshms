"""The pharmacy daily report, sales by medicine and the Schedule H1, X and narcotics (NDPS)
registers (owner's decisions, 08-12-2026). Read-only views over the stock ledger and the
pharmacy register.

- Days are calendar days in Indian time, like the register's dates, not the hospital's 10 pm
  closing day: the pharmacy is outside the closing (docs/CLOSING.md).
- Money is the MRP each sale was made at (GST included). Counter money is kept apart from
  medicines charged to inpatients, which are paid on the IPD bill, so the counter figure is what
  the pharmacy's cash and UPI should come to.
- A voided sale or return is left out, as if it had never been made.
- Each read of a register is audited: it holds patients' names and addresses.
- The registers list what each sale recorded: date, patient and address, prescriber and
  registration number, prescription, medicine, batch, quantity, who dispensed it and, for a
  narcotic, who countersigned. The narcotics stock book (opening, received, given out, wasted,
  closing for each drug) that PLAN.md asks for is not built yet (owner's decision, 08-12-2026).
  TODO(compliance): verify these columns against Drugs and Cosmetics Rules 1945 rule 65 (H1, X)
  and the NDPS Rules with the mentor or a compliance consultant.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.accounts import User
from vshms.ipd.models import IpdCharge
from vshms.pharmacy.models import RegisterEntry
from vshms.reports.services import check_range, local_bounds, local_day
from vshms.reports.services import days as all_days
from vshms.stock.models import Batch, DrugSchedule, Item, MovementKind, StockMovement
from vshms.stock.queries import unit_price_paise


@dataclass(frozen=True)
class _Line:
    """One sale line or one return, with its money at the MRP the sale was made at."""

    day: date
    item_id: str
    units: int  # positive for a sale, negative for a return
    paise: int  # same sign as units
    sale_ref: str  # the sale (dispense) it belongs to
    inpatient: bool
    priced: bool


def _mrp(sale: StockMovement, batch: Batch) -> int:
    # Older sales did not store their MRP, but their batch's MRP could not change then.
    return batch.mrp_paise if sale.mrp_paise is None else sale.mrp_paise


def _lines(session: Session, first: date, last: date) -> list[_Line]:
    check_range(first, last)
    start, end = local_bounds(first, last)
    voided = set(session.scalars(
        select(StockMovement.amends_id).where(StockMovement.kind == MovementKind.VOID)
    ))  # fmt: skip
    inpatient = set(session.scalars(
        select(IpdCharge.stock_movement_id).where(IpdCharge.stock_movement_id.is_not(None))
    ))  # fmt: skip
    moved = session.scalars(
        select(StockMovement).where(
            StockMovement.kind.in_([MovementKind.SALE, MovementKind.RETURN_IN]),
            StockMovement.occurred_at >= start,
            StockMovement.occurred_at < end,
        )
    ).all()
    items: dict[str, Item] = {}
    out = []
    for movement in moved:
        if movement.id in voided:
            continue
        if movement.kind == MovementKind.SALE:
            sale = movement
        elif movement.reference.startswith("return:"):
            found = session.get(StockMovement, movement.reference.removeprefix("return:"))
            if found is None or found.id in voided:
                continue
            sale = found
        else:  # a ward's return to the hospital store, not a pharmacy sale
            continue
        batch = session.get(Batch, sale.batch_id)
        item = items.get(sale.item_id) or session.get(Item, sale.item_id)
        assert batch is not None and item is not None  # noqa: S101 - foreign keys
        items[item.id] = item
        units = -movement.quantity  # a sale removes stock: count it as units sold
        mrp = _mrp(sale, batch)
        sign = 1 if units > 0 else -1
        out.append(_Line(
            local_day(movement.occurred_at), item.id, units,
            sign * unit_price_paise(mrp, item.pack_size, abs(units)), sale.reference,
            sale.id in inpatient, mrp > 0,
        ))  # fmt: skip
    return out


# ---- by day --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayRow:
    day: date
    sales: int  # counter sales made that day (one sale may have several medicines)
    sold_paise: int  # counter sales at MRP
    returned_paise: int  # counter returns at the MRP sold at
    unpriced_lines: int  # counter sale lines from a batch with no MRP: no amount for them
    inpatient_paise: int  # issued to inpatients less returned, charged on the IPD bill

    @property
    def net_paise(self) -> int:
        return self.sold_paise - self.returned_paise


def days(session: Session, first: date, last: date) -> list[DayRow]:
    """One row for every day of the range, oldest first."""
    sales: dict[date, set[str]] = defaultdict(set)
    sold: dict[date, int] = defaultdict(int)
    returned: dict[date, int] = defaultdict(int)
    unpriced: dict[date, int] = defaultdict(int)
    inpatient: dict[date, int] = defaultdict(int)
    for line in _lines(session, first, last):
        if line.inpatient:
            inpatient[line.day] += line.paise
        elif line.units > 0:
            sales[line.day].add(line.sale_ref)
            sold[line.day] += line.paise
            unpriced[line.day] += not line.priced
        else:
            returned[line.day] -= line.paise
    return [
        DayRow(d, len(sales[d]), sold[d], returned[d], unpriced[d], inpatient[d])
        for d in all_days(first, last)
    ]


# ---- by medicine ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class MedicineRow:
    medicine: str
    schedule: str  # "" for an unscheduled medicine
    sold: int  # base units (tablets, ml ...), counter and inpatients together
    returned: int
    sold_paise: int
    returned_paise: int

    @property
    def net_units(self) -> int:
        return self.sold - self.returned

    @property
    def net_paise(self) -> int:
        return self.sold_paise - self.returned_paise


def medicines(session: Session, first: date, last: date) -> list[MedicineRow]:
    """Each medicine sold or returned in the range, the biggest net amount first."""
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for line in _lines(session, first, last):
        row = totals[line.item_id]
        if line.units > 0:
            row[0] += line.units
            row[2] += line.paise
        else:
            row[1] -= line.units
            row[3] -= line.paise
    rows = []
    for item_id, (sold, returned, sold_paise, returned_paise) in totals.items():
        item = session.get(Item, item_id)
        assert item is not None  # noqa: S101 - read above
        schedule = "" if item.schedule == DrugSchedule.NONE else str(item.schedule)
        rows.append(MedicineRow(item.name, schedule, sold, returned, sold_paise, returned_paise))
    return sorted(rows, key=lambda r: (-r.net_paise, -r.net_units, r.medicine))


# ---- Schedule H1, X and narcotics registers ------------------------------------------------------

REGISTERS = (DrugSchedule.H1, DrugSchedule.X, DrugSchedule.NDPS)


@dataclass(frozen=True)
class RegisterRow:
    day: date
    patient: str
    address: str
    prescriber: str
    prescriber_reg_no: str
    prescription_ref: str
    medicine: str
    batch_no: str
    quantity: int
    dispensed_by: str
    countersigned_by: str  # narcotics only: the second person who signed (a user, or as typed)


def register(
    session: Session, schedule: DrugSchedule, first: date, last: date, *, actor_id: str,
    now: datetime,
) -> list[RegisterRow]:  # fmt: skip
    """The H1, Schedule X or narcotics register for the range, oldest first. The read is audited;
    the caller commits."""
    if schedule not in REGISTERS:
        raise ValueError(f"There is no register for schedule {schedule}.")
    check_range(first, last)
    entries = session.scalars(
        select(RegisterEntry)
        .where(
            RegisterEntry.schedule == schedule,
            RegisterEntry.dispensed_on >= first,
            RegisterEntry.dispensed_on <= last,
        )
        .order_by(RegisterEntry.dispensed_on, RegisterEntry.created_at, RegisterEntry.id)
    ).all()
    names = {u.id: u.full_name for u in session.scalars(select(User))}
    rows = []
    for entry in entries:
        item = session.get(Item, entry.item_id)
        batch = session.get(Batch, entry.batch_id)
        assert item is not None and batch is not None  # noqa: S101 - foreign keys
        rows.append(RegisterRow(
            entry.dispensed_on, entry.patient_name, entry.patient_address, entry.prescriber_name,
            entry.prescriber_reg_no, entry.prescription_ref, item.name, batch.batch_no,
            entry.quantity, names.get(entry.dispensed_by, ""),
            names.get(entry.second_signer, entry.second_signer),  # a user, or a name as typed
        ))  # fmt: skip
    audit.record(session, action="pharmacy.register_read", now=now, actor_id=actor_id,
                 entity_type="pharmacy_register",
                 detail={"schedule": str(schedule), "first": first.isoformat(),
                         "last": last.isoformat(), "lines": len(rows)})  # fmt: skip
    return rows
