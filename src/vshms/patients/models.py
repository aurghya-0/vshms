"""The patient record (task B6). Demographics only: clinical notes live in their own tables."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from vshms.core.sync_base import SyncBase
from vshms.db import Base

CATEGORIES: tuple[str, ...] = ("General", "BPL", "Staff", "PM-JAY", "TPA / insurance")
SEXES: tuple[str, ...] = ("M", "F", "O")


class Patient(SyncBase, Base):
    __tablename__ = "patient"

    # <site code><device code>-<sequence>: made on the device, no central server (rule 5).
    uhid: Mapped[str] = mapped_column(String(24), unique=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    sex: Mapped[str] = mapped_column(String(1))
    # Either a date of birth, or an approximate age typed at the desk: the number, its unit
    # (Y, M or D) and the day it was recorded, so the age can be worked out later.
    dob: Mapped[date | None] = mapped_column(Date, nullable=True)
    age_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    age_unit: Mapped[str] = mapped_column(String(1), default="Y")
    age_recorded_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    mobile: Mapped[str] = mapped_column(String(10), index=True)  # ten digits, no spaces
    alt_mobile: Mapped[str] = mapped_column(String(10), default="")
    guardian_relation: Mapped[str] = mapped_column(String(8), default="")  # S/o, D/o, W/o, C/o
    guardian_name: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(200), default="")
    pin: Mapped[str] = mapped_column(String(6), default="")
    district: Mapped[str] = mapped_column(String(80), default="")
    state: Mapped[str] = mapped_column(String(60), default="")
    category: Mapped[str] = mapped_column(String(20), default="General")
    abha: Mapped[str] = mapped_column(String(20), default="")  # ABHA number; masked when shown
    allergy: Mapped[str] = mapped_column(String(200), default="")
    # The language prescription instructions print in, besides English ("hi", "bn", "mr"; empty
    # means English only). See docs/OPD.md.
    language: Mapped[str] = mapped_column(String(5), default="", server_default="")
    # The number the hospital gave the patient before VSHMS, kept when a patient list is imported
    # (vshms.patients.importer), so old cards and files can still be looked up.
    old_number: Mapped[str] = mapped_column(String(40), default="", server_default="", index=True)
    registered_on: Mapped[date] = mapped_column(Date)
    # When the patient agreed to the consent notice. Empty for a patient imported from a list:
    # reception records it at the next visit (owner's decision, 08-12-2026).
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
