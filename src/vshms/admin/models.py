"""Master data managed through the admin screens (task B4): departments and practitioners."""

from sqlalchemy import Boolean, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from vshms.core.sync_base import SyncBase
from vshms.db import Base


class Department(SyncBase, Base):
    __tablename__ = "master_department"

    code: Mapped[str] = mapped_column(String(16), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    def __str__(self) -> str:
        return self.name


class Practitioner(SyncBase, Base):
    """A doctor. The medical council registration number is printed on prescriptions and bills,
    so it is stored exactly as the council issued it (it is not validated here)."""

    __tablename__ = "master_practitioner"

    full_name: Mapped[str] = mapped_column(String(120))
    qualification: Mapped[str] = mapped_column(String(120), default="")
    council: Mapped[str] = mapped_column(String(80), default="")
    registration_number: Mapped[str] = mapped_column(String(40), default="")
    department_id: Mapped[str | None] = mapped_column(
        ForeignKey("master_department.id"), nullable=True, index=True
    )
    department: Mapped[Department | None] = relationship()
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # The letter on this doctor's OPD tokens ("A" gives A-01, A-02, ...), and a short note shown
    # in the queue when the doctor is not in ("From 5 pm").
    token_prefix: Mapped[str] = mapped_column(String(4), default="", server_default="")
    queue_note: Mapped[str] = mapped_column(String(60), default="", server_default="")
    # The staff member who signs in as this doctor; empty for a visiting consultant who never
    # uses the app.
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("core_user.id"), nullable=True, index=True
    )

    def __str__(self) -> str:
        return self.full_name
