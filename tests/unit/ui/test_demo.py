from decimal import Decimal

from vshms.ui.demo import DemoStore, NewPatient, Status


def test_search_matches_name_uhid_and_mobile_digits(store: DemoStore) -> None:
    assert [p.name for p in store.search("meera")] == ["Meera Ghosh"]
    assert [p.uhid for p in store.search("KM1-004102")] == ["KM1-004102"]
    assert {p.name for p in store.search("98000 12345")} == {"Anil Das", "Rina Das", "Tuhin Das"}


def test_search_by_mobile_needs_at_least_three_digits(store: DemoStore) -> None:
    assert store.search("52") == []  # only in a mobile number, and too short to match it
    assert [p.name for p in store.search("522")] == ["Sunita Paul"]


def test_search_blank_finds_nothing(store: DemoStore) -> None:
    assert store.search("   ") == []


def test_search_lists_the_most_recent_visit_first(store: DemoStore) -> None:
    names = [p.name for p in store.search("das")]

    assert names[0] == "Tuhin Das"  # visited 12 days ago; the other two 40 days ago


def test_same_mobile_finds_family_members(store: DemoStore) -> None:
    assert len(store.same_mobile("9800012345")) == 3
    assert store.same_mobile("98000 12345", exclude_uhid="KM1-000812")[0].name != "Anil Das"


def test_same_mobile_ignores_numbers_that_are_not_complete(store: DemoStore) -> None:
    assert store.same_mobile("98000") == []


def test_queue_is_ordered_by_what_needs_attention(store: DemoStore) -> None:
    statuses = [row.status for row in store.queue_rows()]

    assert statuses == [
        Status.WITH_DOCTOR,
        Status.WAITING,
        Status.WAITING,
        Status.TO_BILLING,
        Status.DONE,
    ]


def test_queue_can_be_filtered_by_doctor(store: DemoStore) -> None:
    rows = store.queue_rows("Dr. S. Khan")

    assert {row.doctor for row in rows} == {"Dr. S. Khan"}


def test_waiting_minutes_come_from_the_clock(store: DemoStore) -> None:
    waiting = {row.token: row.waiting_minutes for row in store.queue_rows()}

    assert waiting["A-08"] == 12
    assert waiting["B-03"] == 5


def test_register_gives_the_next_uhid_and_adds_the_patient(store: DemoStore) -> None:
    assert store.next_uhid() == "KM1-004513"

    patient = store.register(NewPatient("Test Person", "F", "30 Y", "98000 99999", "", "General"))

    assert patient.uhid == "KM1-004513"
    assert store.get("KM1-004513") == patient
    assert store.next_uhid() == "KM1-004514"


def test_tokens_continue_each_doctors_own_series(store: DemoStore) -> None:
    assert store.issue_token("KM1-000812", "Dr. A. Rao") == "A-09"
    assert store.issue_token("KM1-000813", "Dr. S. Khan") == "B-04"
    assert store.issue_token("KM1-002140", "Dr. P. Bose") == "C-01"


def test_a_new_token_joins_the_queue_as_waiting(store: DemoStore) -> None:
    token = store.issue_token("KM1-000812", "Dr. A. Rao")

    row = next(r for r in store.queue_rows() if r.token == token)

    assert row.status is Status.WAITING
    assert row.waiting_minutes == 0


def test_invoice_numbers_use_the_financial_year_of_the_clock(store: DemoStore) -> None:
    assert store.next_invoice_number() == "R1/26-27/00124"


def test_adding_an_invoice_closes_the_billing_step_in_the_queue(store: DemoStore) -> None:
    invoice = store.add_invoice(
        "KM1-004102", (), Decimal("500"), Decimal("0"), Decimal("500"), "Cash", Decimal("500")
    )

    token_row = next(r for r in store.queue_rows() if r.patient.uhid == "KM1-004102")

    assert invoice.number == "R1/26-27/00124"
    assert invoice.balance == Decimal("0")
    assert token_row.status is Status.DONE
    assert store.next_invoice_number() == "R1/26-27/00125"


def test_collected_today_adds_what_was_received(store: DemoStore) -> None:
    before = store.collected_today()
    store.add_invoice(
        "KM1-004102", (), Decimal("500"), Decimal("0"), Decimal("500"), "UPI", Decimal("300")
    )

    assert store.collected_today() == before + Decimal("300")


def test_active_token_finds_a_patient_who_is_still_queued(store: DemoStore) -> None:
    assert store.active_token("KM1-002871") == "A-08"
    assert store.active_token("KM1-004390") == ""  # done
    assert store.active_token("KM1-000812") == ""  # not in the queue


def test_invoice_sequence_for_a_patient_is_their_latest_bill(store: DemoStore) -> None:
    assert store.invoice_sequence_for("KM1-004102") is None
    store.add_invoice(
        "KM1-004102", (), Decimal("1"), Decimal("0"), Decimal("1"), "Cash", Decimal("1")
    )
    store.add_invoice(
        "KM1-004102", (), Decimal("1"), Decimal("0"), Decimal("1"), "Cash", Decimal("1")
    )

    assert store.invoice_sequence_for("KM1-004102") == 125
