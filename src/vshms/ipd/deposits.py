"""Deposits and refunds against an admission (docs/IPD.md, part 4).

A **deposit** is money the family pays while the patient is in: an advance at admission, a top-up
when the running bill grows, or a payment on the discharge day. A **refund** gives money back,
normally the excess at discharge. Each has its own number per device and financial year
(deposit receipts ``D1/26-27/00001``, refund vouchers ``V1/26-27/00001``), is never edited, and
is cancelled, if made by mistake, with a void row and a reason.

The account of an admission is: deposits less refunds less charges. Charges include the bed days
the stay has come to but that are not yet on the account (under "bill at discharge" none are
posted until the discharge day), so the balance is right in both billing modes. A refund can never
be more than what the family has in credit.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.billing.models import PAYMENT_MODES
from vshms.core import audit
from vshms.ipd import admissions as adm
from vshms.ipd import charges
from vshms.ipd.models import IpdReceipt, IpdVoid, ReceiptKind
from vshms.stock.numbers import document_number
from vshms.ui.filters import rupees

MAX_AMOUNT_PAISE = 10_000_000 * 100  # one crore: anything above is a typing mistake
LETTERS = {ReceiptKind.DEPOSIT: "D", ReceiptKind.REFUND: "V"}


class DepositError(Exception):
    """A deposit or refund was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Account:
    deposits_paise: int
    refunds_paise: int
    charged_paise: int  # lines already on the account
    pending_paise: int  # bed, nursing and visit days not yet on it
    gst_paise: int = 0  # GST on room rent, on both of the above

    @property
    def charges_paise(self) -> int:
        return self.charged_paise + self.pending_paise + self.gst_paise

    @property
    def balance_paise(self) -> int:
        """Positive: the family is in credit (can be refunded). Negative: the family owes this."""
        return self.deposits_paise - self.refunds_paise - self.charges_paise


def receipts(session: Session, admission_id: str) -> list[tuple[IpdReceipt, bool]]:
    """Every receipt and voucher in time order, with whether it was cancelled."""
    voided = set(session.scalars(select(IpdVoid.target_id).where(IpdVoid.target_kind == "receipt")))
    rows = session.scalars(
        select(IpdReceipt)
        .where(IpdReceipt.admission_id == admission_id)
        .order_by(IpdReceipt.received_at, IpdReceipt.number)
    )
    return [(r, r.id in voided) for r in rows]


def money_in_and_out(session: Session, admission_id: str) -> tuple[int, int]:
    """(deposits, refunds) not cancelled, in paise."""
    deposits = refunds = 0
    for receipt, voided in receipts(session, admission_id):
        if voided:
            continue
        if receipt.kind == ReceiptKind.DEPOSIT:
            deposits += receipt.amount_paise
        else:
            refunds += receipt.amount_paise
    return deposits, refunds


def account(
    session: Session, admission_id: str, *, as_of: datetime, room_gst: charges.RoomGst
) -> Account:
    deposits, refunds = money_in_and_out(session, admission_id)
    plan = charges.plan_daily(session, admission_id=admission_id, as_of=as_of)
    gst = charges.gst_paise(session, admission_id, room_gst) + plan.pending_gst_paise(
        session, room_gst
    )
    charged = charges.total_paise(session, admission_id)
    return Account(deposits, refunds, charged, plan.pending_paise, gst)


def _check(amount_paise: int, mode: str, reference: str) -> str:
    if not 0 < amount_paise <= MAX_AMOUNT_PAISE:
        raise DepositError("Enter an amount above zero")
    if mode not in PAYMENT_MODES:
        raise DepositError("Choose cash, UPI or card")
    ref = " ".join(reference.split())
    if len(ref) > 40:
        raise DepositError("Keep the reference under 40 letters")
    return ref


def _receipt(
    session: Session, *, kind: ReceiptKind, admission: adm.AdmissionState, amount_paise: int,
    mode: str, reference: str, note: str, entry: adm.Entry, device_code: str, today: date,
) -> IpdReceipt:  # fmt: skip
    try:
        number = document_number(session, IpdReceipt.number, LETTERS[kind], device_code, today)
    except ValueError as error:
        raise DepositError(str(error)) from error
    row = IpdReceipt(
        number=number, admission_id=admission.admission.id, kind=kind.value,
        amount_paise=amount_paise, mode=mode, reference=reference, note=note,
        received_at=adm.utc(entry.now), entered_by_id=entry.actor_id,
    )  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action=f"ipd.{kind.value}.received" if kind == ReceiptKind.DEPOSIT
                 else "ipd.refund.paid", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=admission.admission.id,
                 detail={"number": number, "amount_paise": amount_paise, "mode": mode})  # fmt: skip
    return row


def _admission(session: Session, admission_id: str) -> adm.AdmissionState:
    try:
        return adm.get(session, admission_id)
    except adm.AdmissionError as error:
        raise DepositError(str(error)) from error


def take_deposit(
    session: Session, *, admission_id: str, amount_paise: int, mode: str, entry: adm.Entry,
    device_code: str, today: date, reference: str = "",
) -> IpdReceipt:  # fmt: skip
    """Money paid by the family, at admission, during the stay or on the discharge day."""
    state = _admission(session, admission_id)
    ref = _check(amount_paise, mode, reference)
    return _receipt(session, kind=ReceiptKind.DEPOSIT, admission=state, amount_paise=amount_paise,
                    mode=mode, reference=ref, note="", entry=entry, device_code=device_code,
                    today=today)  # fmt: skip


def refund(
    session: Session, *, admission_id: str, amount_paise: int, mode: str, reason: str,
    entry: adm.Entry, device_code: str, today: date, room_gst: charges.RoomGst,
    reference: str = "",
) -> IpdReceipt:  # fmt: skip
    """Give money back. Never more than the family has in credit after every charge so far."""
    state = _admission(session, admission_id)
    ref = _check(amount_paise, mode, reference)
    why = " ".join(reason.split())
    if not why:
        raise DepositError("Say why the money is being given back")
    credit = account(session, admission_id, as_of=entry.now, room_gst=room_gst).balance_paise
    if amount_paise > credit:
        available = Decimal(max(credit, 0)) / 100
        raise DepositError(f"Only {rupees(available)} can be given back after the charges so far")
    return _receipt(session, kind=ReceiptKind.REFUND, admission=state, amount_paise=amount_paise,
                    mode=mode, reference=ref, note=why, entry=entry, device_code=device_code,
                    today=today)  # fmt: skip


def cancel_receipt(session: Session, *, receipt_id: str, reason: str, entry: adm.Entry) -> IpdVoid:
    """A receipt or voucher made by mistake (wrong amount, wrong patient). It stays on record,
    marked cancelled; make a new one with the right details."""
    receipt = session.get(IpdReceipt, receipt_id)
    if receipt is None:
        raise DepositError("No such receipt")
    if session.scalars(select(IpdVoid).where(IpdVoid.target_id == receipt.id)).first():
        raise DepositError("This receipt is already cancelled")
    why = " ".join(reason.split())
    if not why:
        raise DepositError("Say why the receipt is being cancelled")
    if receipt.kind == ReceiptKind.DEPOSIT:
        deposits, refunds = money_in_and_out(session, receipt.admission_id)
        if deposits - receipt.amount_paise < refunds:
            raise DepositError("Cancel the refund first: it was paid out of this deposit")
    row = IpdVoid(target_id=receipt.id, target_kind="receipt", reason=why,
                  voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="ipd.receipt.voided", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=receipt.admission_id,
                 detail={"number": receipt.number})  # fmt: skip
    return row
