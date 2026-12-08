"""Master data managed through the admin screens (task B4): departments and practitioners, and
how the hospital's printouts look."""

from sqlalchemy import Boolean, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from vshms.core.ids import fixed_id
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


PRINT_STYLE_ID = fixed_id("print_style")  # one row, the same id on every computer


class PrintStyle(SyncBase, Base):
    """How printouts look, for the whole hospital (vshms.admin.print_style)."""

    __tablename__ = "print_style"

    # "green", "red", "blue" or "black"; "" keeps the colour in the settings file
    header_colour: Mapped[str] = mapped_column(String(8), default="", server_default="")
    report_theme: Mapped[str] = mapped_column(
        String(8), default="classic", server_default="classic"
    )


UPI_PAYEE_ID = fixed_id("upi_payee")  # one row, the same id on every computer


class UpiPayee(SyncBase, Base):
    """The hospital's UPI ID for the payment QR on bills (vshms.admin.upi). Blank: no QR."""

    __tablename__ = "upi_payee"

    vpa: Mapped[str] = mapped_column(String(100), default="", server_default="")
    payee_name: Mapped[str] = mapped_column(String(60), default="", server_default="")
