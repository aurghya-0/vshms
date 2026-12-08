"""The hospital's UPI ID, and the payment QR printed on OPD bills and receipts for an amount
still due (owner's decisions, 08-12-2026).

An administrator sets the UPI ID (the virtual payment address, like ``name@bank``) and the name
the payer's app shows, in Settings → Modules. One choice for the whole hospital, synced to every
computer and audited. With no UPI ID, nothing is printed.

The QR holds a standard UPI payment link (``upi://pay?pa=...&pn=...&am=...&cu=INR&tn=...``),
drawn offline with segno and printed as SVG squares: it needs no internet and prints sharp on any
printer. The link only fills in the payer's app; the counter still records the payment as usual.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from urllib.parse import quote

import segno
from sqlalchemy.orm import Session

from vshms.admin.models import UPI_PAYEE_ID, UpiPayee
from vshms.core import audit

# name@handle: letters, digits, dot, hyphen and underscore before the @, letters after it.
_VPA = re.compile(r"[A-Za-z0-9._-]{2,80}@[A-Za-z][A-Za-z0-9]{1,19}")
NAME_MAX = 60


class UpiError(Exception):
    """The UPI ID or the name was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Payee:
    vpa: str
    name: str


def current(session: Session) -> Payee | None:
    """The hospital's UPI ID, or None while none is set."""
    row = session.get(UpiPayee, UPI_PAYEE_ID)
    if row is None or row.deleted or not row.vpa:
        return None
    return Payee(row.vpa, row.payee_name)


def set_payee(session: Session, *, vpa: str, name: str, actor_id: str, now: datetime) -> None:
    """Set the UPI ID and payee name; a blank UPI ID turns the QR off."""
    vpa = vpa.strip()
    name = " ".join(name.split())
    if vpa and not _VPA.fullmatch(vpa):
        raise UpiError("Type the UPI ID as the bank gives it, like hospitalname@okbank.")
    if vpa and not name:
        raise UpiError("Type the name the payer should see, usually the hospital's name.")
    if len(name) > NAME_MAX:
        raise UpiError(f"Keep the name to {NAME_MAX} letters or fewer.")
    row = session.get(UpiPayee, UPI_PAYEE_ID)
    if row is None:
        row = UpiPayee(id=UPI_PAYEE_ID)
        session.add(row)
    row.vpa, row.payee_name, row.deleted = vpa, name if vpa else "", False
    session.flush()
    audit.record(session, action="admin.upi_changed", now=now, actor_id=actor_id,
                 entity_type="upi_payee", entity_id=row.id, detail={"vpa": vpa})  # fmt: skip


def payment_link(payee: Payee, amount_paise: int, note: str) -> str:
    """The UPI payment link for an amount, with a note (the bill number) the payer sees."""
    amount = f"{Decimal(amount_paise) / 100:.2f}"
    parts = {"pa": payee.vpa, "pn": payee.name, "am": amount, "cu": "INR", "tn": note}
    # "@" stays as typed: it is allowed in a query, and some older UPI apps do not decode %40
    return "upi://pay?" + "&".join(f"{k}={quote(v, safe='@')}" for k, v in parts.items())


@dataclass(frozen=True)
class QrShape:
    """A QR drawn as one SVG path in a ``size`` x ``size`` box, quiet border included. Only
    numbers and path letters: the template draws it with autoescaping left on."""

    size: int
    path: str


QUIET = 2  # modules of white around the code; the receipt's paper is white anyway


def qr_shape(link: str) -> QrShape:
    """The QR for a link (medium error correction), drawn offline with segno."""
    code = segno.make_qr(link, error="m")
    squares = [
        f"M{x + QUIET} {y + QUIET}h1v1h-1z"
        for y, row in enumerate(code.matrix)
        for x, dark in enumerate(row)
        if dark
    ]
    return QrShape(len(code.matrix) + 2 * QUIET, "".join(squares))
