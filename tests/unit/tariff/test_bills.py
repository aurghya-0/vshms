"""IPD bills from the tariff card (synthetic data only)."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import make_patient
from tests.unit.tariff.conftest import ids, rupees
from vshms.billing.models import Invoice, InvoiceLine, Payment
from vshms.core.clock import INDIA
from vshms.ipd.charges import RoomGst
from vshms.patients.models import Patient
from vshms.tariff import bills
from vshms.tariff import card as tariff
from vshms.tariff.models import StayBill, StayMove

IN = datetime(2026, 12, 1, 10, 0, tzinfo=INDIA)
OUT = datetime(2026, 12, 4, 11, 0, tzinfo=INDIA)  # before the noon cut-off: 3 days
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)
TODAY = date(2026, 12, 4)
GST = RoomGst(threshold_paise=rupees(5000), rate_bp=500)


def patient_id(session: Session) -> str:
    existing = session.scalar(select(Patient.id))
    return existing or make_patient(session, 1).id


def request(
    session: Session, current: tariff.Card, room: str = "General",
    extra: list[bills.Wanted] | None = None, **change: object,
) -> bills.StayRequest:  # fmt: skip
    named = ids(current)
    room_lines = bills.room_lines(session, bills.room_days(session, named[room], IN, OUT))
    asked = [bills.Wanted(line.charge_id, line.qty) for line in room_lines] + (extra or [])
    fields: dict[str, object] = {
        "patient_id": patient_id(session), "room_id": named[room], "admitted_at": IN,
        "discharged_at": OUT, "lines": asked, "mode": "Cash", "billed_by_id": "u1",
    }  # fmt: skip
    fields.update(change)
    return bills.StayRequest(**fields)  # type: ignore[arg-type]


def make(session: Session, req: bills.StayRequest) -> Invoice:
    return bills.make_bill(session, req, device_code="1", now=NOW, today=TODAY, room_gst=GST)


def test_the_days_follow_the_hospitals_rule(session: Session) -> None:
    assert bills.stay_days(session, IN, OUT) == 3  # left before noon: the last day is free
    assert bills.stay_days(session, IN, OUT + timedelta(hours=2)) == 4
    assert bills.stay_days(session, IN, IN + timedelta(hours=3)) == 1  # same day is one day


def test_room_charges_are_once_a_stay_or_once_a_day_and_blank_ones_left_out(
    session: Session, card: tariff.Card
) -> None:
    lines = bills.room_lines(session, bills.room_days(session, ids(card)["General"], IN, OUT))

    assert [(line.name, line.qty, line.rate_paise) for line in lines] == [
        ("Admission charges", 1, rupees(200)),
        ("Bed charges", 3, rupees(1000)),
        ("Nursing charges", 3, rupees(300)),
    ]  # consultation has no rate on this card


def test_a_bill_is_an_invoice_in_its_own_series_with_the_stay(
    session: Session, card: tariff.Card
) -> None:
    o2 = bills.Wanted(ids(card)["O2 charges"], 2)

    invoice = make(session, request(session, card, extra=[o2]))

    stay = session.scalar(select(StayBill).where(StayBill.invoice_id == invoice.id))
    lines = session.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id)).all()
    paid = session.scalars(select(Payment).where(Payment.invoice_id == invoice.id)).all()
    assert invoice.number == "H1/26-27/00001"
    assert invoice.net_paise == rupees(200 + 3000 + 900 + 1400)
    assert stay is not None and stay.days == 3 and stay.room_name == "General"
    assert {line.department for line in lines} == {"IPD"}
    assert [p.amount_paise for p in paid] == [invoice.net_paise]


def test_the_next_bill_takes_the_next_number(session: Session, card: tariff.Card) -> None:
    make(session, request(session, card))

    second = make(session, request(session, card))

    assert second.number == "H1/26-27/00002"


def test_a_later_rate_change_leaves_the_bill_as_it_was(session: Session, card: tariff.Card) -> None:
    invoice = make(session, request(session, card))
    named = ids(card)

    tariff.save(session, tariff.Changes({(named["Bed charges"], named["General"]): rupees(5)},
                                        {}, frozenset()), actor_id="a", now=NOW)  # fmt: skip

    sheet = bills.sheet(session, invoice.id)
    assert sheet is not None
    assert [line.rate_paise for line in sheet.lines if line.name == "Bed charges"] == [rupees(1000)]


def test_room_rent_above_the_limit_carries_gst_except_in_icu(
    session: Session, card: tariff.Card
) -> None:
    deluxe = make(session, request(session, card, room="Deluxe"))
    icu = make(session, request(session, card, room="ICU"))

    assert bills.sheet(session, deluxe.id).stay.gst_paise == rupees(900)  # type: ignore[union-attr]
    assert deluxe.net_paise == rupees(18000 + 900)
    assert icu.net_paise == rupees(18000)


def test_a_discount_and_part_payment_leave_the_rest_due(
    session: Session, card: tariff.Card
) -> None:
    invoice = make(session, request(session, card, discount_paise=rupees(100),
                                    discount_reason="Charity", received_paise=rupees(3000),
                                    mode="UPI"))  # fmt: skip

    sheet = bills.sheet(session, invoice.id)
    assert sheet is not None
    assert invoice.net_paise == rupees(4100 - 100)
    assert sheet.paid_paise == rupees(3000) and sheet.due_paise == rupees(1000)


def test_a_line_typed_in_is_billed_at_the_rate_given(session: Session, card: tariff.Card) -> None:
    typed = bills.Wanted(bills.OTHER, 1, name="Dressing", rate_paise=rupees(150))

    invoice = make(session, request(session, card, extra=[typed]))

    assert invoice.net_paise == rupees(4100 + 150)


@pytest.mark.parametrize(
    ("change", "problem"),
    [({"discharged_at": IN - timedelta(hours=1)}, "after the admission"),
     ({"discharged_at": NOW + timedelta(hours=1)}, "later than now"),
     ({"mode": "Cheque"}, "how the patient paid"),
     ({"lines": []}, "at least one charge"),
     ({"received_paise": rupees(99_999)}, "more than the bill")],
)  # fmt: skip
def test_a_bill_explains_what_is_wrong(
    session: Session, card: tariff.Card, change: dict[str, object], problem: str
) -> None:
    with pytest.raises(bills.StayBillError, match=problem):
        make(session, request(session, card, **change))


def test_an_extra_with_no_rate_and_a_typed_line_without_one_are_refused(
    session: Session, card: tariff.Card
) -> None:
    no_rate = bills.Wanted(ids(card)["Ventilator"], 1)
    no_typed_rate = bills.Wanted(bills.OTHER, 1, name="Dressing")

    with pytest.raises(bills.StayBillError, match="Ventilator has no rate yet"):
        make(session, request(session, card, extra=[no_rate]))
    with pytest.raises(bills.StayBillError, match="Give a rate for Dressing"):
        make(session, request(session, card, extra=[no_typed_rate]))


def moved(card: tariff.Card, room: str, at: datetime) -> bills.Move:
    return bills.Move(ids(card)[room], at)


def test_a_move_charges_each_room_for_its_days_and_admission_once(
    session: Session, card: tariff.Card
) -> None:
    """General on 1 Dec; moved to ICU in the evening of 2 Dec (the dearer room has that day);
    ICU on 3 Dec; 4 Dec is free (left before noon)."""
    to_icu = moved(card, "ICU", datetime(2026, 12, 2, 18, 0, tzinfo=INDIA))

    stay = bills.room_days(session, ids(card)["General"], IN, OUT, [to_icu])
    lines = bills.room_lines(session, stay)

    assert [(part.room.name, part.days) for part in stay] == [("General", 1), ("ICU", 2)]
    assert [(line.name, line.qty, line.rate_paise) for line in lines] == [
        ("Admission charges", 1, rupees(200)),
        ("Bed charges (General)", 1, rupees(1000)),
        ("Nursing charges (General)", 1, rupees(300)),
        ("Bed charges (ICU)", 2, rupees(6000)),
    ]


def test_a_bill_with_a_move_keeps_the_move_and_taxes_only_the_taxable_room(
    session: Session, card: tariff.Card
) -> None:
    to_deluxe = moved(card, "Deluxe", datetime(2026, 12, 2, 18, 0, tzinfo=INDIA))
    stay = bills.room_days(session, ids(card)["General"], IN, OUT, [to_deluxe])
    asked = [bills.Wanted(line.charge_id, line.qty, room_id=line.room_id)
             for line in bills.room_lines(session, stay)]  # fmt: skip

    invoice = make(session, request(session, card, lines=asked, moves=[to_deluxe]))

    sheet = bills.sheet(session, invoice.id)
    assert sheet is not None
    assert [(m.room_name, f"{m.moved_at:%d-%m %H:%M}") for m in sheet.moves] == [
        ("Deluxe", "02-12 18:00")
    ]
    assert sheet.stay.days == 3 and sheet.stay.room_name == "General"
    assert sheet.stay.gst_paise == rupees(600)  # 5% of Deluxe's 2 days; General is under the limit
    assert invoice.subtotal_paise == rupees(200 + 1000 + 300 + 2 * 6000)


@pytest.mark.parametrize(
    ("room", "at", "problem"),
    [
        ("ICU", datetime(2026, 11, 30, 10, 0, tzinfo=INDIA), "after the admission"),
        ("ICU", datetime(2026, 12, 5, 10, 0, tzinfo=INDIA), "before the discharge"),
        ("General", datetime(2026, 12, 2, 10, 0, tzinfo=INDIA), "different room"),
    ],
)
def test_a_move_outside_the_stay_or_to_the_same_room_is_refused(
    session: Session, card: tariff.Card, room: str, at: datetime, problem: str
) -> None:
    with pytest.raises(bills.StayBillError, match=problem):
        bills.room_days(session, ids(card)["General"], IN, OUT, [moved(card, room, at)])


def test_two_moves_at_the_same_time_are_refused(session: Session, card: tariff.Card) -> None:
    at = datetime(2026, 12, 2, 10, 0, tzinfo=INDIA)

    with pytest.raises(bills.StayBillError, match="same time"):
        bills.room_days(session, ids(card)["General"], IN, OUT,
                        [moved(card, "ICU", at), moved(card, "Deluxe", at)])  # fmt: skip


def test_a_room_charge_for_a_room_not_in_the_stay_is_refused(
    session: Session, card: tariff.Card
) -> None:
    icu_bed = bills.Wanted(ids(card)["Bed charges"], 1, room_id=ids(card)["ICU"])

    with pytest.raises(bills.StayBillError, match="not in"):
        make(session, request(session, card, lines=[icu_bed]))


def test_a_bill_without_moves_has_none(session: Session, card: tariff.Card) -> None:
    invoice = make(session, request(session, card))

    assert session.scalars(select(StayMove)).all() == []
    sheet = bills.sheet(session, invoice.id)
    assert sheet is not None and sheet.moves == []


@pytest.mark.parametrize(
    ("admitted", "problem"),
    [
        (datetime(2, 12, 1, 10, 0, tzinfo=INDIA), "year looks wrong"),  # 2026 half typed
        (datetime(2025, 11, 1, 10, 0, tzinfo=INDIA), "longer than 366 days"),
    ],
)
def test_dates_that_must_be_typing_mistakes_are_refused(
    session: Session, admitted: datetime, problem: str
) -> None:
    with pytest.raises(bills.StayBillError, match=problem):
        bills.stay_days(session, admitted, OUT)
