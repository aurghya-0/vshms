"""Day-end closing (docs/CLOSING.md): one computer's takings for the hospital's day, by mode,
and the cash counted against them. Synthetic data only."""

from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import make_patient
from vshms.billing import closing, services
from vshms.billing.models import DayClosing, Invoice
from vshms.billing.services import BillRequest
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.clock import INDIA
from vshms.db import Base, make_session_factory, this_device
from vshms.ipd import admissions as adm
from vshms.ipd import deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, Bed, BillingMode, IpdReceipt
from vshms.patients.models import Patient

DAY = date(2026, 12, 10)
ROOM_GST = RoomGst(threshold_paise=500_000, rate_bp=500)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    """A moment of the hospital's day, in IST."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=INDIA)


@pytest.fixture
def patient(session: Session) -> Patient:
    services_rate(session)
    return make_patient(session, 1)


def services_rate(session: Session) -> None:
    from vshms.billing.models import ServiceRate

    session.add(ServiceRate(code="consult", name="Consultation", department="OPD",
                            rate_paise=50_000))  # fmt: skip
    session.flush()


def bill(session: Session, patient: Patient, when: datetime, mode: str = "Cash",
         received: int | None = None) -> Invoice:  # fmt: skip
    request = BillRequest(patient_id=patient.id, items=[("consult", 1)], discount_paise=0,
                          mode=mode, received_paise=received)  # fmt: skip
    return services.create_invoice(session, request, device_code="1", now=when.astimezone(UTC),
                                   today=when.date())  # fmt: skip


def entry(when: datetime) -> adm.Entry:
    return adm.Entry("billing-1", when.astimezone(UTC), may_enter_late=True,
                     late_reason="From the ward register")  # fmt: skip


def admit(session: Session, bed: Bed, when: datetime) -> Admission:
    patient = make_patient(session, 2)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=when,
                     billing_mode=BillingMode.AT_DISCHARGE, entry=entry(when), device_code="1",
                     today=when.date())  # fmt: skip


def deposit(session: Session, admission: Admission, rupees: int, when: datetime,
            mode: str = "Cash") -> IpdReceipt:  # fmt: skip
    return deposits.take_deposit(session, admission_id=admission.id, amount_paise=rupees * 100,
                                 mode=mode, entry=entry(when), device_code="1",
                                 today=when.date())  # fmt: skip


def taken(session: Session, day: date = DAY) -> closing.Takings:
    return closing.takings(session, device_id=this_device(session), day=day)


def close(session: Session, counted_rupees: int, reason: str = "", day: date = DAY,
          when: datetime | None = None) -> DayClosing:  # fmt: skip
    moment = when or at(21)
    return closing.close_day(session, day=day, cash_counted_paise=counted_rupees * 100,
                             reason=reason, actor_id="cashier-1", now=moment.astimezone(UTC),
                             today=moment.date())  # fmt: skip


# ---- what the day's takings are ---------------------------------------------------------------


def test_opd_payments_are_counted_by_mode(session: Session, patient: Patient) -> None:
    bill(session, patient, at(9), "Cash")
    bill(session, patient, at(10), "UPI")
    bill(session, patient, at(11), "Card", received=20_000)

    result = taken(session)

    assert (result.cash, result.upi, result.card) == (50_000, 50_000, 20_000)
    assert [e.source for e in result.entries] == ["opd_bill"] * 3


def test_the_day_runs_from_10_pm_the_evening_before_to_10_pm_by_default(
    session: Session, patient: Patient
) -> None:
    """The owner's choice (06-12-2026): the day dated D runs from 10 pm on D-1 to 10 pm on D."""
    bill(session, patient, at(22, 0, DAY - timedelta(days=1)))  # starts the day
    bill(session, patient, at(21, 59))
    bill(session, patient, at(22, 0))  # the next day

    assert len(taken(session).entries) == 2
    assert len(taken(session, DAY + timedelta(days=1)).entries) == 1


def test_a_hospital_can_end_its_day_at_midnight(session: Session, patient: Patient) -> None:
    closing.set_policy(session, day_ends_min=24 * 60, manual=False, actor_id="admin",
                       now=at(9).astimezone(UTC))  # fmt: skip
    bill(session, patient, at(0, 1))  # 18:31 UTC the evening before
    bill(session, patient, at(23, 59))
    bill(session, patient, at(0, 0, DAY + timedelta(days=1)))  # the next day

    assert len(taken(session).entries) == 2
    assert len(taken(session, DAY + timedelta(days=1)).entries) == 1


def test_a_bill_cancelled_the_same_day_nets_to_nothing(session: Session, patient: Patient) -> None:
    invoice = bill(session, patient, at(9))
    services.void_invoice(session, invoice.id, reason="Wrong patient", actor_id="c",
                          now=at(12).astimezone(UTC))  # fmt: skip

    result = taken(session)

    assert result.cash == 0 and [e.source for e in result.entries] == ["opd_bill", "opd_cancel"]


def test_a_bill_cancelled_on_a_later_day_gives_money_back_that_day(
    session: Session, patient: Patient
) -> None:
    invoice = bill(session, patient, at(9), "UPI")
    later = at(10, 0, DAY + timedelta(days=1))
    services.void_invoice(session, invoice.id, reason="Paid twice", actor_id="c",
                          now=later.astimezone(UTC))  # fmt: skip

    assert taken(session).upi == 50_000
    assert taken(session, later.date()).upi == -50_000


def test_ipd_deposits_refunds_and_cancelled_receipts_are_counted(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8))
    deposit(session, admission, 5_000, at(9))
    wrong = deposit(session, admission, 2_000, at(10), mode="Card")
    deposits.cancel_receipt(session, receipt_id=wrong.id, reason="Card declined",
                            entry=entry(at(10, 5)))  # fmt: skip
    deposits.refund(session, admission_id=admission.id, amount_paise=1_000_00, mode="Cash",
                    reason="Excess deposit", entry=entry(at(18)), device_code="1",
                    today=DAY, room_gst=ROOM_GST)  # fmt: skip

    result = taken(session)

    assert (result.cash, result.card) == (4_000_00, 0)
    assert [e.source for e in result.entries] == [
        "ipd_deposit", "ipd_deposit", "ipd_cancel", "ipd_refund",
    ]  # fmt: skip


def test_only_money_taken_on_this_computer_counts(
    session: Session, engine: Engine, patient: Patient
) -> None:
    bill(session, patient, at(9))
    session.commit()
    with make_session_factory(engine, device_id="2")() as other:
        bill(other, other.get(Patient, patient.id), at(10), "UPI")  # type: ignore[arg-type]
        other.commit()

        assert taken(other).upi == 50_000 and taken(other).cash == 0
    assert taken(session).cash == 50_000 and taken(session).upi == 0


# ---- closing the day --------------------------------------------------------------------------


def test_closing_copies_in_the_takings_and_is_audited(session: Session, patient: Patient) -> None:
    bill(session, patient, at(9))
    bill(session, patient, at(10), "UPI")

    closed = close(session, 500)

    assert (closed.cash_paise, closed.upi_paise, closed.card_paise) == (50_000, 50_000, 0)
    assert closed.entries == 2 and closed.difference_paise == 0 and closed.reason == ""
    assert closed.device_id == this_device(session)
    event = session.scalars(select(audit.AuditEvent).order_by(audit.AuditEvent.seq.desc())).first()
    assert event is not None and event.action == "billing.day_closed"


def test_a_cash_difference_needs_a_reason_and_is_kept(session: Session, patient: Patient) -> None:
    bill(session, patient, at(9))

    with pytest.raises(closing.ClosingError, match="short or over"):
        close(session, 480)
    closed = close(session, 480, reason="Gave ₹20 change from the drawer twice")

    assert closed.difference_paise == -2_000


def test_closing_again_needs_a_reason_and_keeps_the_first(
    session: Session, patient: Patient
) -> None:
    bill(session, patient, at(9))
    first = close(session, 500)
    bill(session, patient, at(21, 30))  # a late patient after closing

    with pytest.raises(closing.ClosingError, match="already closed"):
        close(session, 1000, when=at(22))
    second = close(session, 1000, reason="Late patient after closing", when=at(22))

    assert second.supersedes_id == first.id and second.cash_paise == 100_000
    assert closing.current_closing(session, device_id=this_device(session), day=DAY) == second
    assert closing.history(session, device_id=this_device(session), day=DAY) == [first, second]
    assert first.cash_paise == 50_000  # unchanged


def test_money_taken_after_closing_shows_the_closing_is_out_of_date(
    session: Session, patient: Patient
) -> None:
    bill(session, patient, at(9))
    closed = close(session, 500)
    assert not closing.out_of_date(closed, taken(session))

    bill(session, patient, at(21, 30))

    assert closing.out_of_date(closed, taken(session))


def test_a_day_not_yet_begun_cannot_be_closed_but_a_past_one_can(
    session: Session, patient: Patient
) -> None:
    with pytest.raises(closing.ClosingError, match="begun"):
        close(session, 0, day=DAY + timedelta(days=1))

    closed = close(session, 0, day=DAY - timedelta(days=3))

    assert closed.closing_date == DAY - timedelta(days=3) and closed.entries == 0


def test_negative_cash_and_long_reasons_are_refused(session: Session, patient: Patient) -> None:
    with pytest.raises(closing.ClosingError, match="less than nothing"):
        close(session, -1)
    with pytest.raises(closing.ClosingError, match="short"):
        close(session, 1, reason="x" * 501)


def test_a_closing_cannot_be_edited(session: Session, patient: Patient) -> None:
    closed = close(session, 0)
    session.commit()

    closed.cash_counted_paise = 999
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_the_manager_sees_each_computers_current_closing(
    session: Session, engine: Engine, patient: Patient
) -> None:
    close(session, 0)
    close(session, 0, reason="Recounted")
    session.commit()
    with make_session_factory(engine, device_id="2")() as other:
        close(other, 0)
        other.commit()

    current = closing.closings_on(session, DAY)

    assert [c.device_id for c in current] == sorted([this_device(session), "2"])
    assert all(c.closing_date == DAY for c in current)


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(st.lists(st.tuples(st.sampled_from(["Cash", "UPI", "Card"]), st.integers(0, 500)),
                max_size=8))  # fmt: skip
def test_the_mode_totals_always_add_up_to_the_net(
    engine: Engine, payments: list[tuple[str, int]]
) -> None:
    """Invariant: cash + UPI + card equals the sum of every entry, for any mix of bills."""
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as session:
        services_rate(session)
        patient = make_patient(session, 1)
        for minute, (mode, received) in enumerate(payments):
            bill(session, patient, at(9, minute), mode, received=received * 100)

        result = taken(session)

        assert result.cash + result.upi + result.card == result.net
        assert result.net == sum(r * 100 for _m, r in payments)
        session.rollback()


# ---- the hospital's day and its setting ----------------------------------------------------


def test_a_moment_belongs_to_the_day_that_ends_after_it() -> None:
    ten_pm = 22 * 60

    assert closing.day_of(at(21, 59), ten_pm) == DAY
    assert closing.day_of(at(22, 0), ten_pm) == DAY + timedelta(days=1)
    assert closing.day_of(at(23, 59), 24 * 60) == DAY
    assert closing.day_of(at(0, 0, DAY + timedelta(days=1)), 24 * 60) == DAY + timedelta(days=1)


@given(
    moment=st.datetimes(min_value=datetime(2020, 1, 1), max_value=datetime(2035, 12, 31)),
    ends=st.integers(min_value=closing.EARLIEST_DAY_END, max_value=closing.MIDNIGHT),
)
def test_every_moment_falls_inside_the_bounds_of_its_own_day(moment: datetime, ends: int) -> None:
    """Invariant: day_bounds(day_of(m)) contains m, for any day end the setting allows."""
    start, end = closing.day_bounds(closing.day_of(moment.replace(tzinfo=UTC), ends), ends)

    assert start <= moment < end


def test_the_setting_is_checked_and_audited(session: Session) -> None:
    with pytest.raises(closing.ClosingError, match="between noon and midnight"):
        closing.set_policy(session, day_ends_min=8 * 60, manual=False, actor_id="admin",
                           now=at(9).astimezone(UTC))  # fmt: skip

    chosen = closing.set_policy(session, day_ends_min=23 * 60, manual=True, actor_id="admin",
                                now=at(9).astimezone(UTC))  # fmt: skip

    assert closing.policy(session) == chosen == closing.Policy(23 * 60, True)
    assert chosen.day_ends == "23:00"
    assert actions(session, "billing_closing_policy") == ["billing.closing_settings_changed"]


def test_without_a_setting_the_day_ends_at_10_pm_and_closes_itself(session: Session) -> None:
    assert closing.policy(session) == closing.Policy(22 * 60, False)


def actions(session: Session, entity_type: str) -> list[str]:
    found = session.scalars(
        select(audit.AuditEvent.action)
        .where(audit.AuditEvent.entity_type == entity_type)
        .order_by(audit.AuditEvent.seq)
    )
    return list(found)


# ---- closing by itself -----------------------------------------------------------------------


def close_itself(session: Session, when: datetime) -> list[DayClosing]:
    return closing.close_automatically(session, now=when.astimezone(UTC))


def test_at_the_end_of_the_day_the_computer_closes_it_with_its_totals(
    session: Session, patient: Patient
) -> None:
    bill(session, patient, at(9))
    bill(session, patient, at(10), "UPI")

    before = close_itself(session, at(21, 59))
    [made] = close_itself(session, at(22, 1))

    assert before == []
    assert (made.closing_date, made.cash_paise, made.upi_paise, made.entries) == (
        DAY, 50_000, 50_000, 2,
    )  # fmt: skip
    assert made.automatic and made.closed_by_id == "system"
    assert (made.cash_counted_paise, made.difference_paise) == (0, 0)  # no count was made
    assert actions(session, "day_closing") == ["billing.day_closed_automatically"]


def test_closing_by_itself_again_adds_nothing(session: Session, patient: Patient) -> None:
    bill(session, patient, at(9))
    close_itself(session, at(22, 1))

    again = close_itself(session, at(22, 2))

    assert again == []
    assert len(session.scalars(select(DayClosing)).all()) == 1


def test_a_computer_that_was_off_closes_the_days_it_missed_but_not_empty_ones(
    session: Session, patient: Patient
) -> None:
    bill(session, patient, at(9, 0, DAY - timedelta(days=3)))
    bill(session, patient, at(9, 0, DAY - timedelta(days=1)), "Card")

    made = close_itself(session, at(10))  # switched on the next morning

    assert [m.closing_date for m in made] == [DAY - timedelta(days=3), DAY - timedelta(days=1)]
    assert [(m.cash_paise, m.card_paise) for m in made] == [(50_000, 0), (0, 50_000)]


def test_with_manual_closing_the_computer_never_closes_by_itself(
    session: Session, patient: Patient
) -> None:
    closing.set_policy(session, day_ends_min=22 * 60, manual=True, actor_id="admin",
                       now=at(8).astimezone(UTC))  # fmt: skip
    bill(session, patient, at(9))

    made = close_itself(session, at(22, 1))

    assert made == [] and session.scalars(select(DayClosing)).all() == []


def test_a_day_closed_by_hand_is_not_closed_again_by_the_computer(
    session: Session, patient: Patient
) -> None:
    bill(session, patient, at(9))
    by_hand = close(session, 500)

    made = close_itself(session, at(22, 1))

    assert (
        made == []
        and closing.current_closing(session, device_id=this_device(session), day=DAY) == by_hand
    )


def test_a_computer_closes_only_the_money_taken_on_it(
    session: Session, engine: Engine, patient: Patient
) -> None:
    session.commit()
    with make_session_factory(engine, device_id="2")() as other:
        bill(other, other.get(Patient, patient.id), at(10), "UPI")  # type: ignore[arg-type]
        other.commit()

    made = close_itself(session, at(22, 1))

    assert made == []  # nothing was taken on this computer


def test_an_automatic_closing_cannot_be_edited(session: Session, patient: Patient) -> None:
    bill(session, patient, at(9))
    [made] = close_itself(session, at(22, 1))
    made.cash_paise = 0

    with pytest.raises(AppendOnlyError):
        session.flush()
