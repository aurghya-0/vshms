from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from vshms.billing import services
from vshms.billing.models import Invoice, InvoiceVoid, Payment
from vshms.billing.services import BillingError, BillRequest
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.db import Base
from vshms.opd import demo_seed
from vshms.patients.models import Patient

NOW = datetime(2026, 12, 3, 6, 12, tzinfo=UTC)
TODAY = date(2026, 12, 3)


@pytest.fixture
def patient(session: Session) -> Patient:
    Base.metadata.create_all(session.get_bind())
    demo_seed.seed(session, NOW, "KM", "1")
    session.commit()
    return session.scalars(select(Patient).where(Patient.uhid == "KM1-004102")).one()


def bill(
    session: Session, patient: Patient, *, on: date = TODAY, device: str = "1", **kw: object
) -> Invoice:
    options: dict[str, object] = {
        "patient_id": patient.id, "items": [("consult", 1)], "discount_paise": 0,
        "mode": "Cash", "received_paise": None,
    }  # fmt: skip
    options.update(kw)
    return services.create_invoice(
        session,
        BillRequest(**options),
        device_code=device,
        now=NOW,
        today=on,  # type: ignore[arg-type]
    )


def test_an_invoice_prices_its_lines_from_the_tariff_in_paise(
    session: Session, patient: Patient
) -> None:
    invoice = bill(
        session,
        patient,
        items=[("consult", 1), ("cbc", 2)],
        discount_paise=5000,
        discount_reason="Senior citizen",
    )

    assert (invoice.subtotal_paise, invoice.discount_paise, invoice.net_paise) == (
        110000,
        5000,
        105000,
    )
    lines = services.invoice_lines(session, invoice.id)
    assert lines[0].amount_paise in (50000, 60000)
    assert sum(line.amount_paise for line in lines) == 110000


def test_the_payment_is_a_separate_row_and_defaults_to_the_whole_bill(
    session: Session, patient: Patient
) -> None:
    invoice = bill(session, patient)

    payment = session.scalars(select(Payment)).one()
    assert (payment.invoice_id, payment.amount_paise, payment.mode) == (invoice.id, 50000, "Cash")


def test_a_part_payment_leaves_a_balance_and_an_unpaid_bill_has_no_payment_row(
    session: Session, patient: Patient
) -> None:
    part = bill(session, patient, received_paise=10000)
    none = bill(session, patient, received_paise=0)

    assert [p.amount_paise for p in services.payments(session, part.id)] == [10000]
    assert services.payments(session, none.id) == []


def test_more_than_the_bill_cannot_be_received(session: Session, patient: Patient) -> None:
    with pytest.raises(BillingError, match="more than the bill"):
        bill(session, patient, received_paise=50001)

    assert session.scalars(select(Invoice)).first() is None


def test_a_discount_never_exceeds_the_subtotal(session: Session, patient: Patient) -> None:
    invoice = bill(session, patient, discount_paise=10**7, discount_reason="Charity")

    assert (invoice.discount_paise, invoice.net_paise) == (50000, 0)


def test_unknown_services_and_empty_bills_are_refused(session: Session, patient: Patient) -> None:
    with pytest.raises(BillingError, match="at least one service"):
        bill(session, patient, items=[("nope", 1), ("consult", 0)])
    with pytest.raises(BillingError, match="how the patient paid"):
        bill(session, patient, mode="Cheque")


def test_invoice_numbers_run_on_per_device_and_restart_each_financial_year(
    session: Session, patient: Patient
) -> None:
    last_march = bill(session, patient, on=date(2027, 3, 31))
    next_march = bill(session, patient, on=date(2027, 3, 31))
    first_april = bill(session, patient, on=date(2027, 4, 1))
    other_device = bill(session, patient, on=date(2027, 4, 1), device="2")

    assert [last_march.number, next_march.number] == ["R1/26-27/00001", "R1/26-27/00002"]
    assert first_april.number == "R1/27-28/00001"
    assert other_device.number == "R2/27-28/00001"
    assert max(len(i.number) for i in (last_march, first_april, other_device)) <= 16


def test_a_saved_invoice_cannot_be_edited_or_deleted(session: Session, patient: Patient) -> None:
    invoice = bill(session, patient)
    session.commit()

    invoice.net_paise = 1
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()
    session.delete(session.get(Invoice, invoice.id))
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_cancelling_a_bill_adds_a_void_row_and_leaves_the_bill_unchanged(
    session: Session, patient: Patient
) -> None:
    invoice = bill(session, patient)
    before = (invoice.subtotal_paise, invoice.net_paise, invoice.number)

    void = services.void_invoice(
        session, invoice.id, reason=" wrong patient ", actor_id="u1", now=NOW
    )
    session.commit()

    assert void.reason == "wrong patient"
    assert services.voided(session, invoice.id)
    assert (invoice.subtotal_paise, invoice.net_paise, invoice.number) == before
    assert session.scalars(
        select(audit.AuditEvent).where(audit.AuditEvent.action == "invoice.voided")
    ).one()
    with pytest.raises(BillingError, match="already cancelled"):
        services.void_invoice(session, invoice.id, reason="again", actor_id="u1", now=NOW)
    with pytest.raises(BillingError, match="reason"):
        services.void_invoice(
            session, bill(session, patient).id, reason=" ", actor_id="u1", now=NOW
        )
    assert session.scalars(select(InvoiceVoid)).one().invoice_id == invoice.id


def test_collected_money_counts_the_day_and_leaves_out_cancelled_bills(
    session: Session, patient: Patient
) -> None:
    kept = bill(session, patient)
    cancelled = bill(session, patient)
    bill(session, patient, on=date(2026, 12, 4))
    services.void_invoice(session, cancelled.id, reason="test", actor_id="u1", now=NOW)

    assert services.collected_on(session, TODAY) == 50000
    assert kept.id != cancelled.id


def test_money_is_stored_as_whole_paise_without_float_drift(
    session: Session, patient: Patient
) -> None:
    invoice = bill(session, patient, items=[("rbs", 3)])
    session.commit()

    raw = session.execute(text("select typeof(net_paise), net_paise from billing_invoice")).one()
    assert tuple(raw) == ("integer", 24000)
    assert invoice.net_paise == 24000


def test_a_discount_needs_a_reason_and_keeps_it(session: Session, patient: Patient) -> None:
    with pytest.raises(BillingError, match="reason for the discount"):
        bill(session, patient, discount_paise=5000, discount_reason="   ")

    invoice = bill(session, patient, discount_paise=5000, discount_reason="  Staff   family ")

    assert invoice.discount_reason == "Staff family"


def test_a_bill_without_a_discount_keeps_no_reason(session: Session, patient: Patient) -> None:
    invoice = bill(session, patient, discount_reason="Typed by mistake")

    assert invoice.discount_reason == ""
