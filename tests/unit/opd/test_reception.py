"""The reception desk over a real temporary database (seeded with synthetic OPD data)."""

from decimal import Decimal

import pytest

from vshms.billing.services import BillingError
from vshms.opd.reception import Reception, Status
from vshms.opd.services import QueueError
from vshms.patients.services import NewPatient


def test_search_matches_name_uhid_and_mobile_digits(store: Reception) -> None:
    assert [p.name for p in store.search("meera")] == ["Meera Ghosh"]
    assert [p.uhid for p in store.search("km1-004102")] == ["KM1-004102"]
    assert {p.name for p in store.search("12345")} == {"Anil Das", "Rina Das", "Tuhin Das"}


def test_search_by_mobile_needs_at_least_three_digits(store: Reception) -> None:
    assert store.search("77") == []


def test_search_blank_finds_nothing(store: Reception) -> None:
    assert store.search("  ") == []


def test_search_lists_the_most_recent_visit_first(store: Reception) -> None:
    names = [p.name for p in store.search("das")]

    assert names == ["Tuhin Das", "Anil Das", "Rina Das"] or names[0] == "Tuhin Das"


def test_same_mobile_finds_family_members(store: Reception) -> None:
    family = store.same_mobile("98000 12345")

    assert len(family) == 3
    assert store.same_mobile("98000 12345", exclude_uhid="KM1-000812")[0].uhid != "KM1-000812"


def test_same_mobile_ignores_numbers_that_are_not_complete(store: Reception) -> None:
    assert store.same_mobile("98000") == []


def test_queue_is_ordered_by_what_needs_attention(store: Reception) -> None:
    statuses = [row.status for row in store.queue_rows()]

    assert statuses[0] is Status.WITH_DOCTOR
    assert statuses[-1] is Status.DONE
    assert statuses.index(Status.WAITING) < statuses.index(Status.TO_BILLING)


def test_queue_can_be_filtered_by_doctor(store: Reception) -> None:
    rows = store.queue_rows("Dr. S. Khan")

    assert {r.doctor for r in rows} == {"Dr. S. Khan"}
    assert store.queue_rows("Dr. P. Bose") == []


def test_waiting_minutes_come_from_the_clock(store: Reception) -> None:
    waiting = {row.token: row.waiting_minutes for row in store.queue_rows()}

    assert waiting["A-08"] == 12
    assert waiting["B-03"] == 5


def test_register_gives_the_next_uhid_and_adds_the_patient(store: Reception) -> None:
    assert store.next_uhid() == "KM1-004392"

    row = store.register(NewPatient("Test Person", "F", "9800099999", age_value=30))

    assert row.uhid == "KM1-004392"
    assert store.get("KM1-004392") is not None
    assert store.next_uhid() == "KM1-004393"


def test_tokens_continue_each_doctors_own_series(store: Reception) -> None:
    assert store.issue_token("KM1-000812", "Dr. A. Rao") == "A-09"
    assert store.issue_token("KM1-000813", "Dr. S. Khan") == "B-04"


def test_a_doctor_who_is_not_in_gives_no_token(store: Reception) -> None:
    with pytest.raises(QueueError, match="not taking patients"):
        store.issue_token("KM1-002140", "Dr. P. Bose")


def test_a_patient_already_queued_cannot_get_a_second_token(store: Reception) -> None:
    with pytest.raises(QueueError, match="A-08"):
        store.issue_token("KM1-002871", "Dr. A. Rao")


def test_a_new_token_joins_the_queue_as_waiting(store: Reception) -> None:
    token = store.issue_token("KM1-000812", "Dr. A. Rao")

    row = next(r for r in store.queue_rows() if r.token == token)

    assert row.status is Status.WAITING
    assert row.waiting_minutes == 0


def test_invoice_numbers_use_the_financial_year_of_the_clock(store: Reception) -> None:
    assert store.next_invoice_number() == "R1/26-27/00001"


def add(store: Reception, uhid: str = "KM1-004102", **kwargs: object):  # type: ignore[no-untyped-def]
    options: dict[str, object] = {
        "discount": Decimal(0), "mode": "Cash", "received": Decimal("500"),
    }  # fmt: skip
    options.update(kwargs)
    return store.add_invoice(uhid, [("consult", 1)], **options)  # type: ignore[arg-type]


def test_adding_an_invoice_closes_the_billing_step_in_the_queue(store: Reception) -> None:
    invoice = add(store)

    token_row = next(r for r in store.queue_rows() if r.patient.uhid == "KM1-004102")

    assert invoice.number == "R1/26-27/00001"
    assert invoice.balance == Decimal("0")
    assert token_row.status is Status.DONE
    assert token_row.invoice_sequence == invoice.sequence
    assert store.next_invoice_number() == "R1/26-27/00002"


def test_collected_today_adds_what_was_received(store: Reception) -> None:
    assert store.collected_today() == Decimal("0")

    add(store, mode="UPI", received=Decimal("300"))

    assert store.collected_today() == Decimal("300.00")


def test_a_bill_cannot_take_more_than_it_is_worth(store: Reception) -> None:
    with pytest.raises(BillingError, match="more than the bill"):
        add(store, received=Decimal("501"))


def test_active_token_finds_a_patient_who_is_still_queued(store: Reception) -> None:
    assert store.active_token("KM1-002871") == "A-08"
    assert store.active_token("KM1-004390") == ""  # done
    assert store.active_token("KM1-000812") == ""  # not in the queue


def test_the_queue_line_shows_only_the_vitals_that_were_taken() -> None:
    from vshms.opd.models import Triage
    from vshms.opd.reception import vitals_line

    full = Triage(systolic=128, diastolic=84, pulse=88, temp_c10=373, spo2=97,
                  weight_g=62_500, height_mm=1_580)  # fmt: skip
    weight_only = Triage(weight_g=8_200)

    assert vitals_line(full, "F") == "BP 128/84 · P 88 · 99.1 °F · SpO2 97% · 62.5 kg · 158 cm"
    assert vitals_line(full, "C") == "BP 128/84 · P 88 · 37.3 °C · SpO2 97% · 62.5 kg · 158 cm"
    assert vitals_line(weight_only, "F") == "8.2 kg"
    assert vitals_line(None, "F") == ""
