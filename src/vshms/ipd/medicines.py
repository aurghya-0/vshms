"""Medicines issued from the pharmacy against an admission (docs/IPD.md, part 5).

Nobody pays at the counter during a stay: the pharmacy issues the medicines through its usual
``dispense`` (earliest expiry first, scheduled-drug rules and registers unchanged), and each batch
line becomes a medicine line on the admission at its MRP (GST included in the MRP). Medicines not
used go back through the pharmacy's ``return_sale``, which puts them back on the shelf, and a
credit line on the admission gives the money back. A medicine line is never reversed by hand.

The caller commits, and rolls back on any error, as with the pharmacy itself.
"""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.ipd import admissions as adm
from vshms.ipd import charges
from vshms.ipd.models import ChargeKind, IpdCharge
from vshms.patients.models import Patient
from vshms.pharmacy import services as pharmacy
from vshms.stock.errors import StockError


class MedicineError(Exception):
    """Issuing or returning was refused; the message says why in plain words."""


def _open_admission(session: Session, admission_id: str) -> adm.AdmissionState:
    try:
        state = adm.get(session, admission_id)
        adm.check_not_billed(session, admission_id)
    except adm.AdmissionError as error:
        raise MedicineError(str(error)) from error
    return state


def issue(
    session: Session, *, admission_id: str, store_id: str,
    requests: list[pharmacy.DispenseRequest], charge_date: date, entry: adm.Entry, today: date,
    may_dispense_scheduled: bool, prescriber: pharmacy.Prescriber | None = None,
    prescription_ref: str = "", second_signer_id: str = "",
) -> list[IpdCharge]:  # fmt: skip
    """Issue medicines to an inpatient and charge them to the admission. ``charge_date`` is the
    day they were given, which may be earlier when a ward sheet is entered on the discharge day."""
    state = _open_admission(session, admission_id)
    first, last = charges.stay_dates(state, entry.now)
    if not first <= charge_date <= last:
        raise MedicineError("The date must be during the stay")
    patient = session.get(Patient, state.admission.patient_id)
    assert patient is not None  # noqa: S101 - an admission always names a patient
    try:
        dispensed = pharmacy.dispense(
            session, store_id=store_id, requests=requests, pharmacist_id=entry.actor_id,
            today=today, now=entry.now,
            patient=pharmacy.PatientRef(patient.id, patient.name, patient.address),
            prescriber=prescriber, prescription_ref=prescription_ref,
            second_signer_id=second_signer_id, may_dispense_scheduled=may_dispense_scheduled,
            priced_only=True,  # an inpatient bill never carries a medicine without a price
        )  # fmt: skip
    except StockError as error:
        raise MedicineError(str(error)) from error
    lines = [
        IpdCharge(
            admission_id=admission_id,
            kind=ChargeKind.MEDICINE.value,
            charge_date=charge_date,
            description=f"{d.item_name} (batch {d.batch_no})"[:120],
            qty=d.quantity,
            rate_paise=round(d.amount_paise / d.quantity),
            amount_paise=d.amount_paise,
            stock_movement_id=d.movement_id,
            entered_at=adm.utc(entry.now),
            entered_by_id=entry.actor_id,
        )
        for d in dispensed.lines
    ]
    session.add_all(lines)
    session.flush()
    audit.record(session, action="ipd.medicines.issued", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission_id,
                 detail={"dispense": dispensed.dispense_id, "lines": len(lines),
                         "amount_paise": dispensed.total_paise})  # fmt: skip
    return lines


def returned_qty(session: Session, charge_id: str) -> int:
    return -sum(
        session.scalars(select(IpdCharge.qty).where(IpdCharge.returns_id == charge_id))
    )  # fmt: skip


def give_back(
    session: Session, *, charge_id: str, quantity: int, reason: str, entry: adm.Entry, today: date
) -> IpdCharge:
    """Medicines not used go back to the pharmacy shelf; the admission gets a credit line."""
    line = session.get(IpdCharge, charge_id)
    if line is None or line.kind != ChargeKind.MEDICINE or line.returns_id is not None:
        raise MedicineError("That is not a medicine issued to this admission")
    _open_admission(session, line.admission_id)
    why = " ".join(reason.split())
    try:
        movement = pharmacy.return_sale(
            session, sale_movement_id=line.stock_movement_id, quantity=quantity, reason=why,
            pharmacist_id=entry.actor_id, today=today, now=entry.now,
        )  # fmt: skip
    except StockError as error:
        raise MedicineError(str(error)) from error
    before = returned_qty(session, line.id)
    if before + quantity == line.qty:  # the last of it: credit exactly what is left
        credited = -sum(
            session.scalars(select(IpdCharge.amount_paise).where(IpdCharge.returns_id == line.id))
        )
        amount = line.amount_paise - credited
    else:
        amount = round(line.amount_paise * quantity / line.qty)
    credit = IpdCharge(
        admission_id=line.admission_id, kind=ChargeKind.MEDICINE.value,
        charge_date=line.charge_date, description=f"Returned: {line.description}"[:120],
        qty=-quantity, rate_paise=line.rate_paise, amount_paise=-amount, returns_id=line.id,
        stock_movement_id=movement.id, reason=why, entered_at=adm.utc(entry.now),
        entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(credit)
    session.flush()
    audit.record(session, action="ipd.medicines.returned", now=entry.now,
                 actor_id=entry.actor_id, entity_type="admission", entity_id=line.admission_id,
                 detail={"charge": line.id, "qty": quantity, "amount_paise": amount})  # fmt: skip
    return credit
