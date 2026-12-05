"""Nursing records charted against an admission (docs/NURSING.md).

Clinical records here are append-only (CLAUDE.md rule 2): a mistake is struck out by a
``NursingVoid`` row that names it and gives a reason, and the original stays visible.
"""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.ids import fixed_id
from vshms.core.sync_base import SyncBase
from vshms.db import Base

NURSING_POLICY_ID = fixed_id("nursing_policy")  # one row for the hospital, the same id everywhere


class NursingPolicy(SyncBase, Base):
    """The hospital's nursing choices (one row; no row means the defaults in
    ``vshms.nursing.vitals``). A setting, edited in place and audited."""

    __tablename__ = "nursing_policy"

    temp_unit: Mapped[str] = mapped_column(String(1))  # 'C' or 'F', for entry and display
    # The hour (Indian time) a chart day starts: intake and output are totalled from it.
    day_start_hour: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    # Standard dose times for OD, BD, TDS, QID and HS, set by the hospital (drug chart, part 5):
    # "OD=480;BD=480,1200;..." in minutes after midnight, Indian time. Empty until set.
    dose_times: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # Minutes after its time that a dose not yet charted shows as overdue.
    dose_window_min: Mapped[int] = mapped_column(Integer, default=60, server_default="60")


@append_only
class VitalSigns(SyncBase, Base):
    """One set of vitals. A value not taken is ``None``. Temperature is kept in tenths of a degree
    Celsius whatever unit it was typed in."""

    __tablename__ = "nursing_vitals"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temp_c10: Mapped[int | None] = mapped_column(Integer)
    pulse: Mapped[int | None] = mapped_column(Integer)
    resp_rate: Mapped[int | None] = mapped_column(Integer)
    systolic: Mapped[int | None] = mapped_column(Integer)
    diastolic: Mapped[int | None] = mapped_column(Integer)
    spo2: Mapped[int | None] = mapped_column(Integer)
    on_oxygen: Mapped[bool | None] = mapped_column(Boolean)
    consciousness: Mapped[str] = mapped_column(String(16), default="")  # news2.Consciousness
    pain: Mapped[int | None] = mapped_column(Integer)  # 0-10
    sugar_mgdl: Mapped[int | None] = mapped_column(Integer)  # capillary blood glucose
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class Spo2Scale(SyncBase, Base):
    """The NEWS2 SpO2 scale for one admission, from the time it was chosen. Scale 2 is only for a
    patient with hypercapnic respiratory failure, on a clinician's decision (the reason says
    whose)."""

    __tablename__ = "nursing_spo2_scale"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    scale: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    chosen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chosen_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class FluidEntry(SyncBase, Base):
    """One intake or output. ``volume_ml`` is ``None`` for an output that was not measured (a
    vomit or a stool), which is then counted as an episode."""

    __tablename__ = "nursing_fluid"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(16))  # fluids.Kind
    volume_ml: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(Text, default="")
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


class NursingShift(SyncBase, Base):
    """A shift the hospital works (a setting, edited in place and audited). Times are minutes
    after midnight, Indian time; a shift whose end is before its start runs past midnight.
    Removing a shift tombstones it; handovers already given keep pointing at it."""

    __tablename__ = "nursing_shift"

    name: Mapped[str] = mapped_column(String(40))
    start_minute: Mapped[int] = mapped_column(Integer)
    end_minute: Mapped[int] = mapped_column(Integer)


@append_only
class NursingNote(SyncBase, Base):
    """A nurse's note about the patient, for the moment ``noted_at``."""

    __tablename__ = "nursing_note"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    noted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    text: Mapped[str] = mapped_column(Text)
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class Handover(SyncBase, Base):
    """The handover of one patient at the end of one shift, in SBAR form. ``shift_day`` is the
    date (Indian time) the shift started. To change one, strike it out and give it again."""

    __tablename__ = "nursing_handover"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    shift_id: Mapped[str] = mapped_column(ForeignKey("nursing_shift.id"))
    shift_day: Mapped[date] = mapped_column(Date)
    situation: Mapped[str] = mapped_column(Text, default="")
    background: Mapped[str] = mapped_column(Text, default="")
    assessment: Mapped[str] = mapped_column(Text, default="")
    recommendation: Mapped[str] = mapped_column(Text, default="")
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    given_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class DrugOrder(SyncBase, Base):
    """One doctor's order transcribed into the drug chart by a nurse (until M10 brings orders
    entered by the doctor). Changing an order means stopping it and transcribing a new one."""

    __tablename__ = "nursing_drug_order"

    admission_id: Mapped[str] = mapped_column(ForeignKey("ipd_admission.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(36), default="")  # medicine list, if found there
    drug: Mapped[str] = mapped_column(String(160))  # as charted: name, strength, form
    dose: Mapped[str] = mapped_column(String(60))  # "500 mg", "1 tablet", "10 units"
    route: Mapped[str] = mapped_column(String(16))  # drugs.Route
    frequency: Mapped[str] = mapped_column(String(8))  # drugs.Frequency
    every_hours: Mapped[int | None] = mapped_column(Integer)  # for "every N hours"
    # The hospital's dose times when transcribed ("480,1200"), so changing them later does not
    # move doses already charted.
    times: Mapped[str] = mapped_column(String(80), default="")
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # planned last day
    prescriber: Mapped[str] = mapped_column(String(80))
    instructions: Mapped[str] = mapped_column(Text, default="")
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class DrugOrderStop(SyncBase, Base):
    """A drug order stopped on the doctor's word: no dose falls due after ``stopped_at``."""

    __tablename__ = "nursing_drug_stop"

    order_id: Mapped[str] = mapped_column(ForeignKey("nursing_drug_order.id"), unique=True)
    stopped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(Text)
    stopped_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class DoseRecord(SyncBase, Base):
    """One dose charted: given, held, refused or missed. ``due_at`` is the scheduled time it
    answers; it is empty for an SOS dose."""

    __tablename__ = "nursing_dose"

    order_id: Mapped[str] = mapped_column(ForeignKey("nursing_drug_order.id"), index=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(8))  # drugs.Outcome
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # when given, or decided
    reason: Mapped[str] = mapped_column(Text, default="")  # why not given
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_by_id: Mapped[str] = mapped_column(String(36), default="")


@append_only
class NursingVoid(SyncBase, Base):
    """Strikes out one nursing record charted by mistake."""

    __tablename__ = "nursing_void"

    target_id: Mapped[str] = mapped_column(String(36), unique=True)
    target_kind: Mapped[str] = mapped_column(
        String(16)
    )  # vitals | spo2_scale | fluid | note | handover | drug_order | dose
    reason: Mapped[str] = mapped_column(Text)
    voided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voided_by_id: Mapped[str] = mapped_column(String(36), default="")
