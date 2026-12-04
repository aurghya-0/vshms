"""GRN numbers: ``G<device>/<financial year>/<sequence>``, e.g. ``G1/26-27/00012``.

Generated on the device with no central server (CLAUDE.md rule 5): the device code is part of
the number and the sequence restarts each financial year (April to March). At most 16 characters.
"""

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.stock.models import Grn
from vshms.ui.filters import invoice_number

MAX_LENGTH = 16


def grn_number(session: Session, device_code: str, on: date) -> str:
    code = device_code.strip().upper()
    if not code.isalnum():
        raise ValueError("The device code must be letters and digits only")
    prefix = f"G{code}"
    like = invoice_number(prefix, on, 0)[: -len("00000")]  # 'G1/26-27/'
    last = session.scalar(
        select(func.max(func.substr(Grn.number, len(like) + 1))).where(Grn.number.like(f"{like}%"))
    )
    number = invoice_number(prefix, on, int(last or 0) + 1)
    if len(number) > MAX_LENGTH:
        raise ValueError(f"GRN number {number!r} is longer than {MAX_LENGTH} characters")
    return number
