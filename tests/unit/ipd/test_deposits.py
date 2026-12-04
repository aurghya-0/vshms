"""Deposits and refunds against an admission. Synthetic data only; amounts in paise."""

import json
from datetime import date, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import charges, deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, Bed, BillingMode, ChargeKind, DischargeKind, IpdReceipt

NOW = datetime(2026, 12, 10, 11, 0, tzinfo=INDIA)
ROOM_GST = RoomGst(threshold_paise=500_000, rate_bp=500)


def entry(now: datetime = NOW) -> adm.Entry:
    return adm.Entry("billing-1", now, may_enter_late=True, late_reason="From the ward register")


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


def admit(session: Session, bed: Bed, when: datetime, number: int = 1,
          mode: BillingMode = BillingMode.AT_DISCHARGE) -> Admission:  # fmt: skip
    patient = make_patient(session, number)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=when,
                     billing_mode=mode, entry=entry(), device_code="1", today=TODAY)  # fmt: skip


def pay(session: Session, admission: Admission, rupees: int, mode: str = "Cash",
        reference: str = "") -> IpdReceipt:  # fmt: skip
    return deposits.take_deposit(session, admission_id=admission.id, amount_paise=rupees * 100,
                                 mode=mode, entry=entry(), device_code="1", today=TODAY,
                                 reference=reference)  # fmt: skip


def give_back(session: Session, admission: Admission, rupees: int,
              reason: str = "Excess deposit") -> IpdReceipt:  # fmt: skip
    return deposits.refund(session, admission_id=admission.id, amount_paise=rupees * 100,
                           mode="Cash", reason=reason, entry=entry(), device_code="1",
                           today=TODAY, room_gst=ROOM_GST)  # fmt: skip


# ---- taking deposits --------------------------------------------------------------------------


def test_deposits_get_their_own_receipt_numbers_and_are_audited(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))

    first = pay(session, admission, 5000)
    second = pay(session, admission, 2000, mode="UPI", reference="  UPI  4412  ")

    assert (first.number, second.number) == ("D1/26-27/00001", "D1/26-27/00002")
    assert second.reference == "UPI 4412"
    events = [e for e in session.scalars(select(audit.AuditEvent))
              if e.action == "ipd.deposit.received"]  # fmt: skip
    assert [json.loads(e.detail)["amount_paise"] for e in events] == [500000, 200000]


def test_a_new_financial_year_starts_a_new_receipt_series(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    pay(session, admission, 100)

    april = deposits.take_deposit(session, admission_id=admission.id, amount_paise=100,
                                  mode="Cash", entry=entry(), device_code="1",
                                  today=date(2027, 4, 1))  # fmt: skip

    assert april.number == "D1/27-28/00001"


@pytest.mark.parametrize(
    ("amount", "mode", "reference", "message"),
    [
        (0, "Cash", "", "above zero"),
        (-100, "Cash", "", "above zero"),
        (10_000_000 * 100 + 1, "Cash", "", "above zero"),
        (100, "Cheque", "", "cash, UPI or card"),
        (100, "UPI", "x" * 41, "under 40"),
    ],
)
def test_a_deposit_is_checked(
    session: Session, ward_beds: list[Bed], amount: int, mode: str, reference: str, message: str
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))

    with pytest.raises(deposits.DepositError, match=message):
        deposits.take_deposit(session, admission_id=admission.id, amount_paise=amount, mode=mode,
                              entry=entry(), device_code="1", today=TODAY,
                              reference=reference)  # fmt: skip


def test_no_deposit_against_a_missing_or_cancelled_admission(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    adm.cancel_admission(session, admission_id=admission.id, reason="Wrong patient", entry=entry())

    with pytest.raises(deposits.DepositError):
        pay(session, admission, 100)
    with pytest.raises(deposits.DepositError, match="No such admission"):
        deposits.take_deposit(session, admission_id="missing", amount_paise=100, mode="Cash",
                              entry=entry(), device_code="1", today=TODAY)  # fmt: skip


def test_a_receipt_cannot_be_edited(session: Session, ward_beds: list[Bed]) -> None:
    receipt = pay(session, admit(session, ward_beds[0], at(9, 10)), 100)

    receipt.amount_paise = 1
    with pytest.raises(AppendOnlyError):
        session.flush()


# ---- the account ------------------------------------------------------------------------------


def test_the_balance_counts_bed_days_not_yet_charged(
    session: Session, ward_beds: list[Bed]
) -> None:
    """Bill at discharge: nothing is posted yet, but 8, 9 and 10 December are owed."""
    admission = admit(session, ward_beds[0], at(8, 10))
    pay(session, admission, 5000)

    account = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)

    assert (account.charged_paise, account.pending_paise) == (0, 240000)
    assert account.balance_paise == 500000 - 240000


def test_posting_the_days_does_not_change_the_balance(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10), mode=BillingMode.RUNNING)
    pay(session, admission, 5000)
    before = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)

    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())
    after = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)

    assert after.balance_paise == before.balance_paise
    assert (after.charged_paise, after.pending_paise) == (240000, 0)


def test_a_family_that_owes_money_has_a_negative_balance(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    pay(session, admission, 1000)
    charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                       description="Dressing", qty=1, rate_paise=50000,
                       charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip

    account = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)

    assert account.charges_paise == 240000 + 50000
    assert account.balance_paise == 100000 - 290000


# ---- refunds ----------------------------------------------------------------------------------


def test_the_excess_is_refunded_at_discharge_with_a_voucher(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    pay(session, admission, 5000)
    adm.discharge(session, admission_id=admission.id, discharged_at=at(10, 9),
                  kind=DischargeKind.NORMAL, entry=entry())  # fmt: skip
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    voucher = give_back(session, admission, 3400)  # 5,000 less 2 days at 800

    assert voucher.number == "V1/26-27/00001"
    assert voucher.note == "Excess deposit"
    assert deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST).balance_paise == 0


def test_a_refund_cannot_be_more_than_the_credit(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    pay(session, admission, 5000)

    with pytest.raises(deposits.DepositError, match=r"Only ₹2,600\.00 can be given back"):
        give_back(session, admission, 2601)


def test_nothing_can_be_refunded_when_the_family_owes_money(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))

    with pytest.raises(deposits.DepositError, match=r"Only ₹0\.00"):
        give_back(session, admission, 1)


def test_the_refundable_amount_uses_lakh_grouping(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    pay(session, admission, 150800)

    with pytest.raises(deposits.DepositError, match=r"Only ₹1,50,000\.00"):
        give_back(session, admission, 150001)


def test_a_refund_needs_a_reason(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    pay(session, admission, 5000)

    with pytest.raises(deposits.DepositError, match="Say why"):
        give_back(session, admission, 100, reason="   ")


# ---- cancelling a receipt ---------------------------------------------------------------------


def test_a_mistaken_receipt_is_cancelled_and_kept(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    wrong = pay(session, admission, 50000)  # typed 50,000 for 5,000

    deposits.cancel_receipt(session, receipt_id=wrong.id, reason="Typed an extra zero",
                            entry=entry())  # fmt: skip

    listed = deposits.receipts(session, admission.id)
    assert listed == [(wrong, True)]
    assert deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST).deposits_paise == 0
    with pytest.raises(deposits.DepositError, match="already cancelled"):
        deposits.cancel_receipt(session, receipt_id=wrong.id, reason="again", entry=entry())
    with pytest.raises(deposits.DepositError, match="No such receipt"):
        deposits.cancel_receipt(session, receipt_id="missing", reason="x", entry=entry())
    with pytest.raises(deposits.DepositError, match="Say why"):
        deposits.cancel_receipt(session, receipt_id=pay(session, admission, 1).id, reason="",
                                entry=entry())  # fmt: skip


def test_a_deposit_that_paid_for_a_refund_cannot_be_cancelled_first(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    deposit = pay(session, admission, 5000)
    voucher = give_back(session, admission, 1000)

    with pytest.raises(deposits.DepositError, match="Cancel the refund first"):
        deposits.cancel_receipt(session, receipt_id=deposit.id, reason="Wrong", entry=entry())
    deposits.cancel_receipt(session, receipt_id=voucher.id, reason="Not paid out", entry=entry())
    deposits.cancel_receipt(session, receipt_id=deposit.id, reason="Wrong", entry=entry())

    assert deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST).deposits_paise == 0


def test_an_admission_holding_money_cannot_be_cancelled(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    pay(session, admission, 5000)

    with pytest.raises(adm.AdmissionError, match="cancel or refund the receipts first"):
        adm.cancel_admission(session, admission_id=admission.id, reason="Wrong", entry=entry())
    give_back(session, admission, 4200)  # all but the 800 for today
    with pytest.raises(adm.AdmissionError):
        adm.cancel_admission(session, admission_id=admission.id, reason="Wrong", entry=entry())


def test_an_admission_refunded_in_full_can_be_cancelled(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(10, 10))
    deposit = pay(session, admission, 5000)
    deposits.cancel_receipt(session, receipt_id=deposit.id, reason="Wrong patient", entry=entry())

    adm.cancel_admission(session, admission_id=admission.id, reason="Wrong patient", entry=entry())

    assert adm.current(session) == []


# ---- invariant --------------------------------------------------------------------------------

steps = st.lists(
    st.tuples(st.sampled_from(["deposit", "refund", "cancel"]), st.integers(1, 20000)),
    max_size=12,
)


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(script=steps)
def test_the_family_is_never_given_back_more_than_it_paid(
    session: Session, ward_beds: list[Bed], script: list[tuple[str, int]]
) -> None:
    """Invariant: whatever mix of deposits, refunds and cancellations is attempted, the family is
    never given back more than it paid, and the balance is always live deposits less live refunds
    less charges."""
    nested = session.begin_nested()
    patients = session.scalar(select(func.count()).select_from(Admission)) or 0
    admission = admit(session, ward_beds[0], at(10, 10), number=1000 + patients)
    for action, rupees in script:
        try:
            if action == "deposit":
                pay(session, admission, rupees)
            elif action == "refund":
                give_back(session, admission, rupees)
            else:
                live = [r for r, voided in deposits.receipts(session, admission.id) if not voided]
                if live:
                    deposits.cancel_receipt(session, receipt_id=live[rupees % len(live)].id,
                                            reason="Test", entry=entry())  # fmt: skip
        except deposits.DepositError:
            pass
        account = deposits.account(session, admission.id, as_of=NOW, room_gst=ROOM_GST)
        assert account.deposits_paise >= account.refunds_paise
        assert account.balance_paise == (
            account.deposits_paise - account.refunds_paise - account.charges_paise
        )
    nested.rollback()
