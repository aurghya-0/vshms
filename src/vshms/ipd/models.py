"""Wards, beds and admissions (docs/IPD.md, parts 1 and 2).

A **bed category** (general ward, semi-private, private, ICU) sets the daily charges for every
bed in it: the bed itself, nursing, and the doctor's visit. A **ward** groups beds; the room a
bed is in is a plain label on the bed, because a small hospital rarely needs more.

These are master records, so they are edited in place and never deleted: a bed that is not in
use is taken out of service. A charge copies the rate when it is made, so changing a rate later
never changes a past bill.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class BedCategory(SyncBase, Base):
    __tablename__ = "ipd_bed_category"

    name: Mapped[str] = mapped_column(String(60))
    # ICU and similar beds are treated differently for GST on room rent (docs/IPD.md).
    icu: Mapped[bool] = mapped_column(Boolean, default=False)
    bed_rate_paise: Mapped[int] = mapped_column(Integer)
    nursing_rate_paise: Mapped[int] = mapped_column(Integer, default=0)
    visit_rate_paise: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Ward(SyncBase, Base):
    __tablename__ = "ipd_ward"

    name: Mapped[str] = mapped_column(String(60))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Bed(SyncBase, Base):
    __tablename__ = "ipd_bed"

    ward_id: Mapped[str] = mapped_column(ForeignKey("ipd_ward.id"), index=True)
    label: Mapped[str] = mapped_column(String(16))  # what is painted on the bed: 'G-01'
    room: Mapped[str] = mapped_column(String(16), default="")
    category_id: Mapped[str] = mapped_column(ForeignKey("ipd_bed_category.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # False: out of service


# ---- admissions (docs/IPD.md, part 2) ---------------------------------------------------------
#
# An admission, each move to a bed and the discharge are separate rows that are only ever added
# (CLAUDE.md rule 2). Where a patient was at any moment is worked out from them: a bed stay runs
# from one move to the next move, or to the discharge. A mistake is corrected by an ``IpdVoid``
# row that names the wrong row; the wrong row itself is never changed.
#
# Every row records when it happened (``*_at``) and when it was typed in (``entered_at``). They
# differ when a small hospital enters the whole stay on the discharge day; ``late_reason`` then
# says why.


class BillingMode(StrEnum):
    RUNNING = "running"  # charges as they happen, deposits, interim bills
    AT_DISCHARGE = "at_discharge"  # everything worked out and billed on the discharge day


class DischargeKind(StrEnum):
    NORMAL = "normal"
    LAMA = "lama"  # left against medical advice (also called DAMA)
    REFERRED = "referred"
    ABSCONDED = "absconded"
    DEATH = "death"


@append_only
class Admission(SyncBase, Base):
    __tablename__ = "ipd_admission"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # 'A1/26-27/00012'
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.id"), index=True)
    doctor_id: Mapped[str | None] = mapped_column(
        ForeignKey("master_practitioner.id"), nullable=True, index=True
    )
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    billing_mode: Mapped[str] = mapped_column(String(16))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")
    late_reason: Mapped[str] = mapped_column(Text, default="")


@append_only
class BedMove(SyncBase, Base):
    """The patient was put in ``bed_id`` at ``moved_at``. The first move is the admission bed."""

    __tablename__ = "ipd_bed_move"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    bed_id: Mapped[str] = mapped_column(ForeignKey("ipd_bed.id"), index=True)
    moved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")
    late_reason: Mapped[str] = mapped_column(Text, default="")


@append_only
class Discharge(SyncBase, Base):
    __tablename__ = "ipd_discharge"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    discharged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(16))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")
    late_reason: Mapped[str] = mapped_column(Text, default="")


@append_only
class IpdVoid(SyncBase, Base):
    """Cancels one admission, bed move or discharge that was entered by mistake."""

    __tablename__ = "ipd_void"

    target_id: Mapped[str] = mapped_column(String(36), unique=True)
    target_kind: Mapped[str] = mapped_column(String(16))  # admission | bed_move | discharge
    reason: Mapped[str] = mapped_column(Text)
    voided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voided_by_id: Mapped[str] = mapped_column(String(36), default="")
