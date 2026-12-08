"""The OPD queue (tokens). Takes a ``Session``; never touches a request."""

from datetime import date, datetime

from sqlalchemy import Integer, func, select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import audit
from vshms.db import this_site
from vshms.opd.models import QueueToken, Status
from vshms.sync import device

DEFAULT_PREFIX = "T"


class QueueError(Exception):
    """A token could not be issued; the message says why."""


def doctors(session: Session) -> list[Practitioner]:
    return list(
        session.scalars(
            select(Practitioner)
            .where(Practitioner.deleted.is_(False))
            .order_by(Practitioner.token_prefix, Practitioner.full_name)
        )
    )


def prefix_of(doctor: Practitioner) -> str:
    return (doctor.token_prefix or DEFAULT_PREFIX).upper()


def next_token(session: Session, doctor: Practitioner, on: date) -> str:
    """The next token on ``on``: the doctor's letter, this computer's mark ("" for the first
    computer of the branch, else its code: A2-07), and a number that restarts each day. Each
    computer counts its own, within its branch, so tokens never clash even offline."""
    prefix = prefix_of(doctor) + device.opd_mark(session)
    last = session.scalar(
        select(func.max(func.cast(func.substr(QueueToken.token, len(prefix) + 2), Integer))).where(
            QueueToken.queue_date == on,
            QueueToken.site_id == this_site(session),
            QueueToken.token.like(f"{prefix}-%"),
        )
    )
    return f"{prefix}-{int(last or 0) + 1:02d}"


def active_token(session: Session, patient_id: str, on: date) -> QueueToken | None:
    """The token this patient already holds today that is not finished."""
    return session.scalars(
        select(QueueToken).where(
            QueueToken.patient_id == patient_id,
            QueueToken.queue_date == on,
            QueueToken.status != Status.DONE.value,
        )
    ).first()


def issue_token(
    session: Session,
    *,
    patient_id: str,
    doctor: Practitioner,
    now: datetime,
    today: date,
    actor_id: str = "",
) -> QueueToken:
    """Put a patient in a doctor's queue. Does not commit."""
    if not doctor.active:
        raise QueueError("That doctor is not taking patients.")
    if existing := active_token(session, patient_id, today):
        raise QueueError(f"Already in the queue with token {existing.token}.")
    token = QueueToken(
        token=next_token(session, doctor, today),
        queue_date=today,
        patient_id=patient_id,
        practitioner_id=doctor.id,
        status=Status.WAITING.value,
        issued_at=now,
    )
    session.add(token)
    session.flush()
    audit.record(
        session, action="queue.token_issued", now=now, actor_id=actor_id,
        entity_type="queue_token", entity_id=token.id, detail={"token": token.token},
    )  # fmt: skip
    return token


def todays_tokens(session: Session, on: date) -> list[QueueToken]:
    """This branch's tokens for ``on``. Tokens sync hospital-wide (invoices point at them)."""
    return list(
        session.scalars(
            select(QueueToken).where(
                QueueToken.queue_date == on, QueueToken.site_id == this_site(session)
            )
        )
    )


def call_in(session: Session, token: QueueToken, *, actor_id: str, now: datetime) -> None:
    """The doctor calls a waiting patient in."""
    if token.status != Status.WAITING.value:
        return
    token.status = Status.WITH_DOCTOR.value
    audit.record(session, action="opd.called_in", now=now, actor_id=actor_id,
                 entity_type="patient", entity_id=token.patient_id,
                 detail={"token": token.id})  # fmt: skip


def finish_billing(session: Session, patient_id: str, on: date) -> None:
    """A saved bill closes the patient's tokens that were waiting for billing."""
    for token in session.scalars(
        select(QueueToken).where(
            QueueToken.patient_id == patient_id,
            QueueToken.queue_date == on,
            QueueToken.status == Status.TO_BILLING.value,
        )
    ):
        token.status = Status.DONE.value
