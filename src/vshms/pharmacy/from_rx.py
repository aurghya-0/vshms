"""Filling a counter sale from a signed OPD prescription (docs/OPD.md part 5).

The counter lists the day's signed prescriptions; opening one fills the sale with a medicine
from the shelf for each prescribed line: the item the doctor chose, else the brand written,
else the generic, preferring what can be sold now. The pharmacist changes the brand or the
quantity on the counter as usual; batches go earliest expiry first, as for every sale.

A sale given against a prescription is recorded in the audit chain against the prescription's
first version, so the list can show which have been dispensed (no new table: a later change
of the prescription keeps the same first version). Reading only, apart from ``mark_given``.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.opd import consult as consults
from vshms.opd.models import Consult, QueueToken, RxLine
from vshms.patients.models import Patient
from vshms.stock import queries
from vshms.stock.models import Item, StoreKind
from vshms.stock.services import search_items

GIVEN = "pharmacy.given_against_rx"
CANDIDATES = 20  # shelf items looked at per prescribed name


@dataclass(frozen=True)
class Pick:
    """One prescribed line and the shelf item the counter fills in (None: nothing here)."""

    line: RxLine
    item: Item | None
    quantity: int


@dataclass(frozen=True)
class Prescription:
    consult: Consult  # the newest version
    first_id: str  # the first version's id: what a sale is recorded against
    patient: Patient
    doctor: Practitioner | None
    token: QueueToken | None
    lines: list[RxLine]
    given: bool

    @property
    def reference(self) -> str:
        """The prescription reference a sale records: the OPD token and the day."""
        day = self.consult.signed_at.astimezone(INDIA).strftime("%d-%m-%Y")
        return f"OPD {self.token.token} {day}" if self.token else f"OPD {day}"

    @property
    def prescriber_reg(self) -> str:
        if self.doctor is None:
            return ""
        return f"{self.doctor.council} {self.doctor.registration_number}".strip()[:40]


def _first(session: Session, consult: Consult) -> Consult:
    seen = {consult.id}
    while consult.supersedes_id and consult.supersedes_id not in seen:
        older = session.get(Consult, consult.supersedes_id)
        if older is None:
            break
        seen.add(older.id)
        consult = older
    return consult


def _given(session: Session, first_id: str) -> bool:
    return session.scalars(
        select(audit.AuditEvent.id).where(
            audit.AuditEvent.action == GIVEN, audit.AuditEvent.entity_id == first_id
        )
    ).first() is not None  # fmt: skip


def _load(session: Session, newest: Consult, first_id: str) -> Prescription | None:
    patient = session.get(Patient, newest.patient_id)
    if patient is None:
        return None
    return Prescription(
        consult=newest, first_id=first_id, patient=patient,
        doctor=session.get(Practitioner, newest.practitioner_id),
        token=session.get(QueueToken, newest.token_id) if newest.token_id else None,
        lines=consults.lines_of(session, newest.id), given=_given(session, first_id),
    )  # fmt: skip


def signed_on(session: Session, day: date) -> list[Prescription]:
    """The day's signed consultations that prescribed medicines, newest first, each in its
    newest version."""
    start = datetime.combine(day, time(), INDIA)
    firsts = session.scalars(
        select(Consult).where(
            Consult.version == 1, Consult.signed_at >= start,
            Consult.signed_at < start + timedelta(days=1),
        ).order_by(Consult.signed_at.desc())
    ).all()  # fmt: skip
    found = [_load(session, consults.newest(session, c), c.id) for c in firsts]
    return [rx for rx in found if rx is not None and rx.lines]


def get(session: Session, consult_id: str) -> Prescription | None:
    """The prescription a consultation (any of its versions) stands for, newest version."""
    consult = session.get(Consult, consult_id)
    if consult is None:
        return None
    return _load(session, consults.newest(session, consult), _first(session, consult).id)


def picks(session: Session, rx: Prescription, *, store_id: str, today: date) -> list[Pick]:
    """A shelf item for each prescribed line: the doctor's chosen item, then items matching
    the brand, then the generic; the first that can be sold now, else the first found."""
    found: list[Pick] = []
    for line in rx.lines:
        candidates: list[Item | None] = []
        chosen = session.get(Item, line.item_id) if line.item_id else None
        if chosen is not None and chosen.active and chosen.store_kind == StoreKind.PHARMACY:
            candidates.append(chosen)
        for text in (line.brand, line.generic):
            if text.strip():
                candidates += search_items(
                    session, text=text, store_kind=StoreKind.PHARMACY, limit=CANDIDATES
                )
        ids = list(dict.fromkeys(i.id for i in candidates if i is not None))
        usable = queries.usable_by_item(session, store_id, ids, today=today)
        in_stock = [i for i in candidates if i is not None and usable.get(i.id, 0) > 0]
        found.append(Pick(line, (in_stock or candidates or [None])[0], line.quantity or 1))
    return found


def mark_given(
    session: Session, rx: Prescription, *, dispense_id: str, actor_id: str, now: datetime
) -> None:
    """Record that medicines were given against the prescription (with the sale)."""
    audit.record(session, action=GIVEN, now=now, actor_id=actor_id, entity_type="opd_consult",
                 entity_id=rx.first_id, detail={"dispense_id": dispense_id})  # fmt: skip


def for_sale(session: Session, dispense_id: str) -> Prescription | None:
    """The prescription a sale was given against, if any."""
    event = session.scalars(
        select(audit.AuditEvent).where(
            audit.AuditEvent.action == GIVEN, audit.AuditEvent.detail.contains(dispense_id)
        )
    ).first()  # fmt: skip
    return get(session, event.entity_id) if event is not None else None
