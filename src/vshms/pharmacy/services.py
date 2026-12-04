"""Pharmacy services: dispensing against a prescription or over the counter, returns, registers.

Dispensing builds on the stock ledger (``vshms.stock``): FEFO picking, one SALE movement per
batch, and for Schedule H1, X and NDPS drugs an append-only register entry in the same
transaction, so a sale can never exist without its register line.

The caller commits. Billing (task C6) will turn the returned lines into an invoice.
"""

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core.ids import uuid7
from vshms.pharmacy.models import RegisterEntry
from vshms.stock.errors import StockError
from vshms.stock.models import (
    Batch,
    DrugSchedule,
    Item,
    MovementKind,
    StockMovement,
    Store,
    StoreKind,
)
from vshms.stock.queries import unit_price_paise
from vshms.stock.services import Allocation, draw_fefo, record_movement

# TODO(compliance): verify with the mentor which schedules need a prescription reference and
# which need a register line. PLAN.md names H1, X (registers) and NDPS (double sign-off); a
# prescription for plain Schedule H is the usual rule and is assumed here.
NEEDS_PRESCRIPTION = frozenset({DrugSchedule.H, DrugSchedule.H1, DrugSchedule.X, DrugSchedule.NDPS})
NEEDS_REGISTER = frozenset({DrugSchedule.H1, DrugSchedule.X, DrugSchedule.NDPS})


@dataclass(frozen=True)
class Prescriber:
    name: str
    registration_no: str


@dataclass(frozen=True)
class PatientRef:
    patient_id: str
    name: str
    address: str = ""


@dataclass(frozen=True)
class DispenseRequest:
    item_id: str
    quantity: int  # base units (tablets, ml ...)


@dataclass(frozen=True)
class DispensedLine:
    item_id: str
    item_name: str
    batch_id: str
    batch_no: str
    expiry: date
    quantity: int
    mrp_paise_per_pack: int
    pack_size: int
    amount_paise: int  # MRP for this quantity, GST-inclusive
    gst_rate_bp: int
    movement_id: str


@dataclass
class Dispense:
    dispense_id: str
    lines: list[DispensedLine] = field(default_factory=list)

    @property
    def total_paise(self) -> int:
        return sum(line.amount_paise for line in self.lines)


def _store(session: Session, store_id: str) -> Store:
    store = session.get(Store, store_id)
    if store is None or store.kind != StoreKind.PHARMACY:
        raise StockError("Dispensing needs a pharmacy store")
    return store


def dispense(
    session: Session,
    *,
    store_id: str,
    requests: list[DispenseRequest],
    pharmacist_id: str,
    today: date,
    now: datetime,
    patient: PatientRef | None = None,
    prescriber: Prescriber | None = None,
    prescription_ref: str = "",
    second_signer_id: str = "",
    may_dispense_scheduled: bool,
) -> Dispense:
    """Sell or dispense medicines, earliest-expiry batch first.

    Over the counter (no patient) is allowed only for unscheduled drugs. Scheduled drugs need a
    patient, a prescriber and a prescription reference; NDPS also needs a second signer.
    ``may_dispense_scheduled`` says whether the person dispensing may hand out scheduled drugs at
    all (the ``pharmacy.dispense_scheduled`` permission; pharmacists by default).
    Everything is checked before any stock moves, and a failure rolls nothing back by itself:
    the caller rolls back the session on any ``StockError``.
    """
    _store(session, store_id)
    if not requests:
        raise StockError("Nothing to dispense")
    if len({r.item_id for r in requests}) != len(requests):
        raise StockError("List each item once; add the quantities together")

    items: dict[str, Item] = {}
    for request in requests:
        item = session.get(Item, request.item_id)
        if item is None or not item.active:
            raise StockError("Unknown or inactive item")
        if request.quantity <= 0:
            raise StockError(f"{item.name}: quantity must be positive")
        if item.gst_rate_bp is None:
            raise StockError(f"{item.name}: set the GST rate in the item master before selling")
        if item.schedule != DrugSchedule.NONE and not may_dispense_scheduled:
            raise StockError(
                f"{item.name} is a Schedule {item.schedule} drug: a pharmacist must dispense it"
            )
        _check_schedule_rules(
            item, patient, prescriber, prescription_ref, pharmacist_id, second_signer_id
        )
        items[item.id] = item

    result = Dispense(dispense_id=uuid7())
    for request in requests:
        item = items[request.item_id]
        allocations = draw_fefo(
            session,
            store_id=store_id,
            item_id=item.id,
            quantity=request.quantity,
            kind=MovementKind.SALE,
            actor_id=pharmacist_id,
            today=today,
            now=now,
            reference=result.dispense_id,
        )
        for allocation in allocations:
            batch = session.get(Batch, allocation.batch_id)
            assert batch is not None  # noqa: S101 - the batch was just read by draw_fefo
            result.lines.append(_line(item, batch, allocation))
            if item.schedule in NEEDS_REGISTER:
                _write_register(
                    session,
                    item,
                    batch,
                    allocation,
                    store_id=store_id,
                    patient=patient,
                    prescriber=prescriber,
                    prescription_ref=prescription_ref,
                    pharmacist_id=pharmacist_id,
                    second_signer_id=second_signer_id,
                    today=today,
                )
    return result


def _line(item: Item, batch: Batch, allocation: Allocation) -> DispensedLine:
    assert item.gst_rate_bp is not None  # noqa: S101 - checked before any stock moved
    return DispensedLine(
        item_id=item.id,
        item_name=item.name,
        batch_id=batch.id,
        batch_no=batch.batch_no,
        expiry=batch.expiry,
        quantity=allocation.quantity,
        mrp_paise_per_pack=batch.mrp_paise,
        pack_size=item.pack_size,
        amount_paise=unit_price_paise(batch.mrp_paise, item.pack_size, allocation.quantity),
        gst_rate_bp=item.gst_rate_bp,
        movement_id=allocation.movement_id,
    )


def _check_schedule_rules(
    item: Item,
    patient: PatientRef | None,
    prescriber: Prescriber | None,
    prescription_ref: str,
    pharmacist_id: str,
    second_signer_id: str,
) -> None:
    if item.schedule in NEEDS_PRESCRIPTION:
        if patient is None or not patient.name.strip():
            raise StockError(f"{item.name} (Schedule {item.schedule}) needs a named patient")
        if (
            prescriber is None
            or not prescriber.name.strip()
            or not prescriber.registration_no.strip()
        ):
            raise StockError(
                f"{item.name} (Schedule {item.schedule}) needs the prescriber's "
                "name and registration number"
            )
        if not prescription_ref.strip():
            raise StockError(f"{item.name} (Schedule {item.schedule}) needs a prescription")
    if item.schedule == DrugSchedule.NDPS:
        if not second_signer_id:
            raise StockError(f"{item.name} is a narcotic: a second person must sign off")
        if second_signer_id == pharmacist_id:
            raise StockError("The second signer must be a different person")


def _write_register(
    session: Session,
    item: Item,
    batch: Batch,
    allocation: Allocation,
    *,
    store_id: str,
    patient: PatientRef | None,
    prescriber: Prescriber | None,
    prescription_ref: str,
    pharmacist_id: str,
    second_signer_id: str,
    today: date,
) -> None:
    assert patient is not None and prescriber is not None  # noqa: S101 - checked above
    session.add(
        RegisterEntry(
            schedule=item.schedule,
            dispensed_on=today,
            store_id=store_id,
            item_id=item.id,
            batch_id=batch.id,
            movement_id=allocation.movement_id,
            quantity=allocation.quantity,
            patient_id=patient.patient_id,
            patient_name=patient.name.strip(),
            patient_address=patient.address.strip(),
            prescriber_name=prescriber.name.strip(),
            prescriber_reg_no=prescriber.registration_no.strip(),
            prescription_ref=prescription_ref.strip(),
            dispensed_by=pharmacist_id,
            second_signer=second_signer_id,
        )
    )
    session.flush()


def return_sale(
    session: Session,
    *,
    sale_movement_id: str,
    quantity: int,
    reason: str,
    pharmacist_id: str,
    today: date,
    now: datetime,
) -> StockMovement:
    """Take back part or all of one sold batch line into stock (a RETURN_IN movement).

    The original SALE row and any register entry stay as they were. Returned units cannot
    exceed what that sale line sold, in total across returns.
    """
    sale = session.get(StockMovement, sale_movement_id)
    if sale is None or sale.kind != MovementKind.SALE:
        raise StockError("That is not a pharmacy sale")
    if quantity <= 0:
        raise StockError("Quantity must be positive")
    if not reason.strip():
        raise StockError("A reason is required for a return")
    batch = session.get(Batch, sale.batch_id)
    assert batch is not None  # noqa: S101 - foreign key guarantees it
    if batch.expiry < today:
        raise StockError("Expired stock cannot go back on the shelf; write it off instead")
    already = sum(
        m.quantity
        for m in session.scalars(
            select(StockMovement).where(
                StockMovement.kind == MovementKind.RETURN_IN,
                StockMovement.reference == f"return:{sale.id}",
            )
        )
    )
    if already + quantity > -sale.quantity:
        raise StockError("Cannot return more than was sold on that line")
    return record_movement(
        session,
        store_id=sale.store_id,
        batch_id=sale.batch_id,
        kind=MovementKind.RETURN_IN,
        quantity=quantity,
        actor_id=pharmacist_id,
        now=now,
        reason=reason.strip(),
        reference=f"return:{sale.id}",
    )


def register_entries(
    session: Session, schedule: DrugSchedule, *, start: date, end: date
) -> list[RegisterEntry]:
    """Register lines for a schedule between two dates inclusive, oldest first."""
    if schedule not in NEEDS_REGISTER:
        raise StockError(f"Schedule {schedule} has no register")
    return list(
        session.scalars(
            select(RegisterEntry)
            .where(
                RegisterEntry.schedule == schedule,
                RegisterEntry.dispensed_on >= start,
                RegisterEntry.dispensed_on <= end,
            )
            .order_by(RegisterEntry.dispensed_on, RegisterEntry.created_at, RegisterEntry.id)
        )
    )


@dataclass(frozen=True)
class QuoteLine:
    """What a sale line would do right now, without writing anything."""

    item: Item
    quantity: int
    usable: int
    amount_paise: int  # GST-inclusive MRP, priced batch by batch as FEFO would pick them
    batches: list[tuple[str, date, int]]  # (batch no, expiry, units) in FEFO order

    @property
    def short(self) -> bool:
        return self.usable < self.quantity


def quote_dispense(
    session: Session, *, store_id: str, requests: list[DispenseRequest], today: date
) -> list[QuoteLine]:
    """Price a sale and show the batches FEFO would use; never writes. Unknown items are skipped."""
    from vshms.stock.services import usable_batches

    quote: list[QuoteLine] = []
    for request in requests:
        item = session.get(Item, request.item_id)
        if item is None or request.quantity <= 0:
            continue
        remaining = request.quantity
        amount = 0
        used: list[tuple[str, date, int]] = []
        batches = usable_batches(session, store_id, item.id, today)
        for batch, on_hand in batches:
            take = min(on_hand, remaining)
            if take <= 0:
                break
            amount += unit_price_paise(batch.mrp_paise, item.pack_size, take)
            used.append((batch.batch_no, batch.expiry, take))
            remaining -= take
        quote.append(QuoteLine(item, request.quantity, sum(q for _, q in batches), amount, used))
    return quote


@dataclass(frozen=True)
class SaleLine:
    movement_id: str
    item_name: str
    batch_no: str
    expiry: date
    quantity: int
    returned: int
    amount_paise: int
    pack_size: int
    when: datetime
    sold_by: str


def sale_lines(session: Session, dispense_id: str) -> list[SaleLine]:
    """The lines of a finished sale, rebuilt from its movements, with what was returned since."""
    sales = session.scalars(
        select(StockMovement)
        .where(StockMovement.kind == MovementKind.SALE, StockMovement.reference == dispense_id)
        .order_by(StockMovement.created_at, StockMovement.id)
    ).all()
    lines = []
    for sale in sales:
        batch = session.get(Batch, sale.batch_id)
        item = session.get(Item, sale.item_id)
        assert batch is not None and item is not None  # noqa: S101 - foreign keys
        returned = sum(
            m.quantity
            for m in session.scalars(
                select(StockMovement).where(
                    StockMovement.kind == MovementKind.RETURN_IN,
                    StockMovement.reference == f"return:{sale.id}",
                )
            )
        )
        units = -sale.quantity
        lines.append(
            SaleLine(
                sale.id, item.name, batch.batch_no, batch.expiry, units, returned,
                unit_price_paise(batch.mrp_paise, item.pack_size, units), item.pack_size,
                sale.occurred_at, sale.actor_id,
            )
        )  # fmt: skip
    return lines
