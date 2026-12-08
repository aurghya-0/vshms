"""The OPD queue (one token per patient per doctor per day) and the consultation: triage
vitals, signed consultation versions and their prescription lines (docs/OPD.md)."""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.ids import fixed_id
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class Status(StrEnum):
    WAITING = "waiting"
    WITH_DOCTOR = "with_doctor"
    TO_BILLING = "to_billing"
    DONE = "done"


class QueueToken(SyncBase, Base):
    """Where a patient is in today's queue. The status moves forward as the visit goes on; it is
    workflow, not a clinical or financial record, so it is updated in place."""

    __tablename__ = "opd_queue_token"
    __table_args__ = (
        UniqueConstraint("site_id", "queue_date", "token", name="uq_token_per_branch_day"),
    )

    # 'A-07': the doctor's letter, then a number; 'A2-07' from a branch's other computers
    token: Mapped[str] = mapped_column(String(12))
    queue_date: Mapped[date] = mapped_column(Date, index=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.id"), index=True)
    practitioner_id: Mapped[str] = mapped_column(ForeignKey("master_practitioner.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default=Status.WAITING.value)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ---- the consultation (docs/OPD.md) ------------------------------------------------------------


@append_only
class Triage(SyncBase, Base):
    """Vitals taken before the doctor, by reception or a nurse. A value not taken is ``None``.
    A correction is a new set with ``replaces_id``; the earlier set stays in the history."""

    __tablename__ = "opd_triage"

    token_id: Mapped[str] = mapped_column(ForeignKey("opd_queue_token.id"), index=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.id"), index=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    systolic: Mapped[int | None] = mapped_column(Integer)
    diastolic: Mapped[int | None] = mapped_column(Integer)
    pulse: Mapped[int | None] = mapped_column(Integer)
    temp_c10: Mapped[int | None] = mapped_column(Integer)  # tenths of a degree Celsius
    spo2: Mapped[int | None] = mapped_column(Integer)
    weight_g: Mapped[int | None] = mapped_column(Integer)
    height_mm: Mapped[int | None] = mapped_column(Integer)
    replaces_id: Mapped[str | None] = mapped_column(String(36))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class Consult(SyncBase, Base):
    """One signed version of an OPD consultation. A change after signing is a new version
    (``supersedes_id`` points at the one it replaces, ``version`` counts up); the doctor's name
    is the doctor's, ``entered_by_id`` is whoever typed it (the doctor or an assistant)."""

    __tablename__ = "opd_consult"

    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.id"), index=True)
    token_id: Mapped[str | None] = mapped_column(ForeignKey("opd_queue_token.id"), index=True)
    practitioner_id: Mapped[str] = mapped_column(ForeignKey("master_practitioner.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    supersedes_id: Mapped[str | None] = mapped_column(String(36), index=True)
    change_reason: Mapped[str] = mapped_column(Text, default="")
    complaints: Mapped[str] = mapped_column(Text, default="")
    findings: Mapped[str] = mapped_column(Text, default="")
    diagnosis: Mapped[str] = mapped_column(Text, default="")
    advice: Mapped[str] = mapped_column(Text, default="")
    follow_up_on: Mapped[date | None] = mapped_column(Date)
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class RxLine(SyncBase, Base):
    """One medicine on one consultation version. The generic name always prints first; a brand
    or stock item is optional. ``dose`` is the shorthand as typed (vshms.prescriptions.shorthand)
    and the parsed parts are kept beside it so the printout never re-reads old text differently."""

    __tablename__ = "opd_rx_line"

    consult_id: Mapped[str] = mapped_column(ForeignKey("opd_consult.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    generic: Mapped[str] = mapped_column(String(200))
    brand: Mapped[str] = mapped_column(String(120), default="")
    item_id: Mapped[str | None] = mapped_column(ForeignKey("stock_item.id"))
    strength: Mapped[str] = mapped_column(String(40), default="")
    form: Mapped[str] = mapped_column(String(30), default="")  # tablet, syrup, drops...
    route: Mapped[str] = mapped_column(String(16), default="")
    dose: Mapped[str] = mapped_column(String(60))
    slots: Mapped[str] = mapped_column(String(30), default="")  # "1-0-1", "1/2-0-1/2"
    frequency: Mapped[str] = mapped_column(String(8), default="")  # shorthand.Frequency
    duration: Mapped[int | None] = mapped_column(Integer)
    duration_unit: Mapped[str] = mapped_column(String(1), default="d")
    food: Mapped[str] = mapped_column(String(2), default="")
    quantity: Mapped[int | None] = mapped_column(Integer)
    instructions: Mapped[str] = mapped_column(Text, default="")


REVISIT_POLICY_ID = fixed_id("opd_revisit_policy")  # one row, the same id on every computer


class RevisitPolicy(SyncBase, Base):
    """How many days after a paid consultation a revisit to the same doctor is free (owner's
    decision, 08-12-2026; vshms.opd.revisit). 0: never free. Set by an administrator."""

    __tablename__ = "opd_revisit_policy"

    free_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
