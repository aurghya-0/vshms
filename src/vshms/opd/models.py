"""The OPD queue: one token per patient per doctor per day."""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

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
