"""Free revisits and follow-ups (docs/OPD.md part 6; owner's decision, 08-12-2026).

A revisit to the same doctor is free for a number of days an administrator sets in Settings,
counted from the patient's last paid consultation with that doctor; after that the full fee.
0 days (the default) turns it off. "Paid consultation" is a bill, not cancelled, with the
consultation fee (the ``consult`` tariff line) charged at more than nothing for a token with
that doctor. A free revisit's bill carries the consultation line at no charge, so the visit is
still on record and numbered.

Also here: who was asked to come back today (the follow-up date the doctor wrote).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.orm import Session, aliased

from vshms.billing.models import Invoice, InvoiceLine, InvoiceVoid
from vshms.core import audit
from vshms.core.clock import INDIA
from vshms.opd.models import REVISIT_POLICY_ID, Consult, QueueToken, RevisitPolicy
from vshms.patients.models import Patient

CONSULT_CODE = "consult"  # the consultation fee on the tariff (the line a new OPD bill starts with)
MAX_FREE_DAYS = 90  # a typing guard, not a rule


class RevisitError(Exception):
    """The setting was refused; the message says why in plain words."""


def free_days(session: Session) -> int:
    row = session.get(RevisitPolicy, REVISIT_POLICY_ID)
    return row.free_days if row is not None and not row.deleted else 0


def set_free_days(session: Session, days: int, *, actor_id: str, now: datetime) -> None:
    if not 0 <= days <= MAX_FREE_DAYS:
        raise RevisitError(f"Choose from 0 to {MAX_FREE_DAYS} days.")
    row = session.get(RevisitPolicy, REVISIT_POLICY_ID)
    if row is not None and row.free_days == days:
        return
    if row is None:
        row = RevisitPolicy(id=REVISIT_POLICY_ID)
        session.add(row)
    row.free_days = days
    session.flush()
    audit.record(session, action="opd.free_revisit_days_set", now=now, actor_id=actor_id,
                 entity_type="opd_revisit_policy", entity_id=row.id,
                 detail={"days": days})  # fmt: skip


def last_paid(
    session: Session, patient_id: str, practitioner_id: str, *, before_token: str = ""
) -> date | None:
    """The date of the patient's last paid consultation with the doctor (not on this token)."""
    query = (
        select(Invoice.invoice_date)
        .join(QueueToken, QueueToken.id == Invoice.token_id)
        .join(InvoiceLine, InvoiceLine.invoice_id == Invoice.id)
        .where(
            Invoice.patient_id == patient_id, QueueToken.practitioner_id == practitioner_id,
            InvoiceLine.service_code == CONSULT_CODE, InvoiceLine.amount_paise > 0,
            ~exists().where(InvoiceVoid.invoice_id == Invoice.id),
        )
        .order_by(Invoice.invoice_date.desc())
    )  # fmt: skip
    if before_token:
        query = query.where(Invoice.token_id != before_token)
    return session.scalars(query.limit(1)).first()


@dataclass(frozen=True)
class FreeRevisit:
    paid_on: date  # the paid consultation it counts from
    until: date  # the last day the revisit is free


def free_revisit(session: Session, token: QueueToken, today: date) -> FreeRevisit | None:
    """Whether this token's consultation is free, and why. None: charge the fee."""
    days = free_days(session)
    if days <= 0:
        return None
    paid = last_paid(session, token.patient_id, token.practitioner_id, before_token=token.id)
    if paid is None or (today - paid).days > days:
        return None
    return FreeRevisit(paid, paid + timedelta(days=days))


def _newest_only() -> ColumnElement[bool]:
    """Only consultations no later version has replaced."""
    newer = aliased(Consult)
    return ~exists().where(newer.supersedes_id == Consult.id)


def asked_back(session: Session, patient_id: str, before: date) -> date | None:
    """The follow-up date of the patient's last consultation before ``before``, if one."""
    return session.scalars(
        select(Consult.follow_up_on).where(
            Consult.patient_id == patient_id, Consult.follow_up_on.is_not(None),
            Consult.signed_at < datetime.combine(before, time(), INDIA), _newest_only(),
        ).order_by(Consult.signed_at.desc()).limit(1)
    ).first()  # fmt: skip


def due_back(session: Session, day: date) -> list[Patient]:
    """Patients the doctor asked to come back on ``day`` who have no token that day yet."""
    tokened = select(QueueToken.patient_id).where(QueueToken.queue_date == day)
    ids = session.scalars(
        select(Consult.patient_id).where(
            Consult.follow_up_on == day, Consult.patient_id.not_in(tokened), _newest_only()
        ).distinct()
    ).all()  # fmt: skip
    found = [session.get(Patient, i) for i in ids]
    return sorted((p for p in found if p is not None), key=lambda p: p.name)
