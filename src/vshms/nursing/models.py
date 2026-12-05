"""Nursing records charted against an admission (docs/NURSING.md).

Clinical records here are append-only (CLAUDE.md rule 2): a mistake is struck out by a
``NursingVoid`` row that names it and gives a reason, and the original stays visible.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.append_only import append_only
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class NursingPolicy(SyncBase, Base):
    """The hospital's nursing choices (one row; no row means the defaults in
    ``vshms.nursing.vitals``). A setting, edited in place and audited."""

    __tablename__ = "nursing_policy"

    temp_unit: Mapped[str] = mapped_column(String(1))  # 'C' or 'F', for entry and display
    # The hour (Indian time) a chart day starts: intake and output are totalled from it.
    day_start_hour: Mapped[int] = mapped_column(Integer, default=8, server_default="8")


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


@append_only
class NursingVoid(SyncBase, Base):
    """Strikes out one nursing record charted by mistake."""

    __tablename__ = "nursing_void"

    target_id: Mapped[str] = mapped_column(String(36), unique=True)
    target_kind: Mapped[str] = mapped_column(String(16))  # vitals | spo2_scale | fluid
    reason: Mapped[str] = mapped_column(Text)
    voided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voided_by_id: Mapped[str] = mapped_column(String(36), default="")
