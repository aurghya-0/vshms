"""Wards, beds and admissions (docs/IPD.md, parts 1 and 2).

A **bed category** (general ward, semi-private, private, ICU) sets the daily charges for every
bed in it: the bed itself, nursing, and the doctor's visit. A **ward** groups beds; the room a
bed is in is a plain label on the bed, because a small hospital rarely needs more.

These are master records, so they are edited in place and never deleted: a bed that is not in
use is taken out of service. A charge copies the rate when it is made, so changing a rate later
never changes a past bill.
"""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.ids import fixed_id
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
    """Cancels one admission, bed move, discharge, receipt or bill that was made by mistake."""

    __tablename__ = "ipd_void"

    target_id: Mapped[str] = mapped_column(String(36), unique=True)
    # admission | bed_move | discharge | receipt | bill | clearance
    target_kind: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    voided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voided_by_id: Mapped[str] = mapped_column(String(36), default="")


# ---- charges (docs/IPD.md, part 3) ------------------------------------------------------------


class ChargeKind(StrEnum):
    BED = "bed"
    NURSING = "nursing"
    VISIT = "visit"  # doctor's daily visit
    SERVICE = "service"  # from the service rate list: procedures, tests, OT, oxygen ...
    MEDICINE = "medicine"  # issued by the pharmacy against the admission (part 5)
    OTHER = "other"


DAILY_KINDS = (ChargeKind.BED, ChargeKind.NURSING, ChargeKind.VISIT)


@append_only
class IpdCharge(SyncBase, Base):
    """One line on an inpatient's account. The rate is copied in when the line is made, so a
    later rate change never alters it. A wrong line is cancelled by a reversing line (negative
    quantity and amount) whose ``reverses_id`` names it."""

    __tablename__ = "ipd_charge"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    charge_date: Mapped[date] = mapped_column(Date)  # the day the charge is for
    description: Mapped[str] = mapped_column(String(120))
    service_code: Mapped[str] = mapped_column(String(24), default="")
    category_id: Mapped[str] = mapped_column(String(36), default="")  # daily charges only
    qty: Mapped[int] = mapped_column(Integer)
    rate_paise: Mapped[int] = mapped_column(Integer)
    amount_paise: Mapped[int] = mapped_column(Integer)
    automatic: Mapped[bool] = mapped_column(Boolean, default=False)  # worked out from the stay
    reverses_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    reason: Mapped[str] = mapped_column(Text, default="")  # why it was reversed
    # Medicines: the pharmacy stock movement (sale, or return) behind the line, and for a return,
    # the medicine line it gives credit against (a line can be returned in several parts).
    stock_movement_id: Mapped[str] = mapped_column(String(36), default="")
    returns_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


IPD_POLICY_ID = fixed_id("ipd_policy")  # one row for the hospital, the same id everywhere


class IpdPolicy(SyncBase, Base):
    """The hospital's IPD choices (one row; no row means the defaults in ``vshms.ipd.beddays``).
    A setting, edited in place and audited, not a clinical or financial record."""

    __tablename__ = "ipd_policy"

    count_rule: Mapped[str] = mapped_column(String(16))
    cutoff_hour: Mapped[int] = mapped_column(Integer)
    grace_hours: Mapped[int] = mapped_column(Integer)
    billing_mode: Mapped[str] = mapped_column(String(16))  # the usual mode for a new admission


# ---- deposits and refunds (docs/IPD.md, part 4) -----------------------------------------------


class ReceiptKind(StrEnum):
    DEPOSIT = "deposit"  # money taken from the family: an advance, or a payment towards the bill
    REFUND = "refund"  # money given back


@append_only
class IpdReceipt(SyncBase, Base):
    """Money taken or given back against an admission, with its own receipt or voucher number.
    A receipt made by mistake is cancelled by an ``IpdVoid`` row (``target_kind`` 'receipt')."""

    __tablename__ = "ipd_receipt"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # 'D1/26-27/00004'
    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    amount_paise: Mapped[int] = mapped_column(Integer)  # always positive; ``kind`` gives the sign
    mode: Mapped[str] = mapped_column(String(8))  # Cash, UPI, Card
    reference: Mapped[str] = mapped_column(String(40), default="")  # UPI or card reference
    note: Mapped[str] = mapped_column(Text, default="")  # a refund's reason
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


# ---- bills (docs/IPD.md, part 5) --------------------------------------------------------------


class BillKind(StrEnum):
    INTERIM = "interim"  # a statement of the account so far, during the stay
    FINAL = "final"  # the bill at discharge


@append_only
class IpdBill(SyncBase, Base):
    """A bill made from the charges standing at that moment. The figures are copied in, so later
    charges never change it. A wrong bill is cancelled with an ``IpdVoid`` row (``target_kind``
    'bill') and made again."""

    __tablename__ = "ipd_bill"

    number: Mapped[str] = mapped_column(String(16), unique=True)  # 'B1/26-27/00007'
    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    bill_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    charges_paise: Mapped[int] = mapped_column(Integer)  # before GST
    gst_paise: Mapped[int] = mapped_column(Integer, default=0)
    total_paise: Mapped[int] = mapped_column(Integer)
    paid_paise: Mapped[int] = mapped_column(Integer)  # deposits less refunds when billed
    balance_paise: Mapped[int] = mapped_column(Integer)  # negative: to be refunded
    billed_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class IpdBillLine(SyncBase, Base):
    __tablename__ = "ipd_bill_line"

    bill_id: Mapped[str] = mapped_column(ForeignKey("ipd_bill.id"), index=True)
    charge_id: Mapped[str] = mapped_column(String(36))
    charge_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(String(120))
    qty: Mapped[int] = mapped_column(Integer)
    rate_paise: Mapped[int] = mapped_column(Integer)
    amount_paise: Mapped[int] = mapped_column(Integer)
    gst_rate_bp: Mapped[int] = mapped_column(Integer, default=0)
    gst_paise: Mapped[int] = mapped_column(Integer, default=0)


# ---- discharge clearance (docs/IPD.md, part 7) --------------------------------------------------


@append_only
class IpdClearance(SyncBase, Base):
    """One discharge clearance item ticked, or (``override``) let go unmet by a manager with a
    reason. A tick made by mistake is undone by an ``IpdVoid`` row (``target_kind`` 'clearance')."""

    __tablename__ = "ipd_clearance"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    item: Mapped[str] = mapped_column(String(16))  # see vshms.ipd.clearance.ITEMS
    override: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")  # an override's reason
    cleared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cleared_by_id: Mapped[str] = mapped_column(String(36), default="")
