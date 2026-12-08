"""The doctor's screen (docs/OPD.md part 3; owner's decisions, 05-12-2026): the doctor's own
queue, the consultation form and signing. The doctor, or an assistant on the doctor's behalf,
writes it; signing sends the patient on to billing. An allergy match warns, it never blocks.
Synthetic data only (the OPD demo seed)."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, save_bill, seed_opd, signed_in_client
from vshms.admin.models import Practitioner
from vshms.core.accounts import User
from vshms.opd.models import Consult, QueueToken, RxLine, Status

# Demo queue: A-07 Meera Ghosh (with Dr. A. Rao, allergic to penicillin), A-08 Rafiq Ali
# (waiting for Dr. A. Rao), B-03 Sunita Paul (waiting for Dr. S. Khan).


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def doctor_id(app: FastAPI, name: str = "Dr. A. Rao") -> str:
    with app.state.session_factory() as session:
        return session.scalars(select(Practitioner.id).where(Practitioner.full_name == name)).one()


def token(app: FastAPI, number: str) -> QueueToken:
    with app.state.session_factory() as session:
        return session.scalars(select(QueueToken).where(QueueToken.token == number)).one()


def link_signed_in_user_to(app: FastAPI, name: str) -> str:
    """Make the test user the doctor ``name`` (Staff → a person who is a doctor)."""
    with app.state.session_factory() as session:
        user_id = session.scalars(select(User.id).order_by(User.created_at.desc())).first()
        doctor = session.scalars(select(Practitioner).where(Practitioner.full_name == name)).one()
        doctor.user_id = user_id
        session.commit()
        return str(user_id)


def consults(app: FastAPI) -> list[Consult]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(Consult)))


def rx_lines(app: FastAPI) -> list[RxLine]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(RxLine).order_by(RxLine.position)))


VISIT = {
    "complaints": "Fever for 3 days",
    "findings": "Throat congested",
    "diagnosis": "Test viral fever",
    "advice": "Plenty of fluids",
    "generic": ["Paracetamol", "", "Cetirizine"],
    "brand": ["", "", ""],
    "dose": ["1-0-1 x5d AF", "", "0-0-1 x3d"],
    "quantity": ["", "", ""],
    "instructions": ["", "", ""],
}


# ---- the doctor's queue -----------------------------------------------------------------------


def test_a_doctor_sees_only_their_own_patients(app: FastAPI, ui: TestClient) -> None:
    link_signed_in_user_to(app, "Dr. A. Rao")

    page = ui.get("/doctor").text

    assert "Meera Ghosh" in page and "Rafiq Ali" in page
    assert "Sunita Paul" not in page  # Dr. S. Khan's patient


def test_an_assistant_chooses_the_doctor(app: FastAPI, ui: TestClient) -> None:
    page = ui.get(f"/doctor?doctor={doctor_id(app, 'Dr. S. Khan')}").text

    assert "Sunita Paul" in page and "Rafiq Ali" not in page
    assert "Dr. A. Rao" in page  # the other doctors are offered as tabs


def test_calling_a_patient_in_marks_them_with_the_doctor(app: FastAPI, ui: TestClient) -> None:
    waiting = token(app, "A-08")

    response = ui.post(f"/doctor/visits/{waiting.id}/call")

    assert response.status_code == 303
    assert response.headers["location"] == f"/doctor/visits/{waiting.id}"
    assert token(app, "A-08").status == Status.WITH_DOCTOR.value


# ---- the consultation form ----------------------------------------------------------------------


def test_the_form_shows_the_allergy_and_todays_vitals(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-07")
    ui.post(f"/queue/{visit.id}/vitals", data={"systolic": "128", "diastolic": "84"})

    page = ui.get(f"/doctor/visits/{visit.id}").text

    assert "Meera Ghosh" in page and "Penicillin" in page
    assert "BP 128/84" in page


def test_signing_saves_the_consultation_and_sends_the_patient_to_billing(
    app: FastAPI, ui: TestClient
) -> None:
    visit = token(app, "A-08")

    response = ui.post(f"/doctor/visits/{visit.id}", data=VISIT)

    assert response.status_code == 303
    assert response.headers["location"].startswith(f"/doctor?doctor={doctor_id(app)}")
    (signed,) = consults(app)
    assert signed.practitioner_id == doctor_id(app) and signed.diagnosis == "Test viral fever"
    assert [(r.generic, r.dose, r.quantity) for r in rx_lines(app)] == [
        ("Paracetamol", "1-0-1 x5d AF", 10),
        ("Cetirizine", "0-0-1 x3d", 3),
    ]  # the blank middle row is left out
    assert token(app, "A-08").status == Status.TO_BILLING.value


def test_a_patient_who_paid_first_is_done_once_signed(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    paid_first = {"uhid": "KM1-002871", "token": "A-08", "sid": ["consult"], "qty": ["1"]}
    save_bill(ui, **paid_first)

    ui.post(f"/doctor/visits/{visit.id}", data=VISIT)

    assert token(app, "A-08").status == Status.DONE.value  # nothing left to bill


def test_a_dose_that_cannot_be_read_is_refused_with_the_form_kept(
    app: FastAPI, ui: TestClient
) -> None:
    visit = token(app, "A-08")
    wrong = VISIT | {"dose": ["1-0-1 x5d AF", "", "twice daily-ish"]}

    response = ui.post(f"/doctor/visits/{visit.id}", data=wrong)

    assert response.status_code == 422
    assert "Medicine 2 (Cetirizine)" in response.text  # counted without the blank row
    assert "Throat congested" in response.text and "twice daily-ish" in response.text
    assert consults(app) == []


def test_a_medicine_matching_an_allergy_asks_first_then_signs(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-07")  # Meera Ghosh: penicillin
    risky = VISIT | {"generic": ["Phenoxymethylpenicillin"], "brand": [""],
                     "dose": ["1-1-1 x5d"], "quantity": [""], "instructions": [""]}  # fmt: skip

    warned = ui.post(f"/doctor/visits/{visit.id}", data=risky)
    signed = ui.post(f"/doctor/visits/{visit.id}", data=risky | {"allergy_checked": "1"})

    assert warned.status_code == 422
    assert "Phenoxymethylpenicillin (penicillin)" in warned.text
    assert signed.status_code == 303 and len(consults(app)) == 1


def test_a_signed_visit_shows_what_was_signed(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    ui.post(f"/doctor/visits/{visit.id}", data=VISIT)

    page = ui.get(f"/doctor/visits/{visit.id}").text

    assert "Signed" in page and "Test viral fever" in page and "1-0-1 x5d AF" in page
    assert 'name="diagnosis"' not in page  # no second blank form


def test_the_doctors_screen_needs_the_consult_permission(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    restrict(app, "patient.view", "queue.manage", "billing.create", "opd.triage")

    home = ui.get("/").text

    assert 'href="/doctor"' not in home
    assert ui.get("/doctor").status_code == 403
    assert ui.get(f"/doctor/visits/{visit.id}").status_code == 403
    assert ui.post(f"/doctor/visits/{visit.id}", data=VISIT).status_code == 403
    assert consults(app) == []


def test_typing_a_brand_offers_its_generic_name(app: FastAPI, ui: TestClient) -> None:
    from vshms.stock import services
    from vshms.stock.models import StoreKind

    with app.state.session_factory() as session:
        services.create_item(
            session, code="TDOLO", name="Testdolo 650", store_kind=StoreKind.PHARMACY,
            generic_name="Paracetamol 650 mg",
        )  # fmt: skip
        session.commit()

    names = ui.get("/doctor/medicine-names?generic=testdolo").text

    assert '<option value="Paracetamol 650 mg">' in names


# ---- repeat the last prescription; change a signed consultation (part 3, second half) ------


def earlier_visit(app: FastAPI) -> None:
    """Rafiq Ali (KM1-002871) saw Dr. A. Rao a week ago and was prescribed two medicines."""
    from datetime import timedelta

    from tests.helpers import IST_NOW
    from vshms.opd import consult, services
    from vshms.patients.models import Patient

    week_ago = IST_NOW - timedelta(days=7)
    with app.state.session_factory() as session:
        patient = session.scalars(select(Patient).where(Patient.uhid == "KM1-002871")).one()
        doctor = session.get(Practitioner, doctor_id(app))
        assert doctor is not None
        old = services.issue_token(session, patient_id=patient.id, doctor=doctor, now=week_ago,
                                   today=week_ago.date())  # fmt: skip
        given = consult.ConsultInput(diagnosis="Test hypertension", lines=[
            consult.LineInput(generic="Amlodipine 5 mg", dose="1-0-0 x30d", brand="Testamlo"),
            consult.LineInput(generic="Aspirin 75 mg", dose="0-1-0 x30d AF"),
        ])  # fmt: skip
        consult.sign(session, token_id=old.id, practitioner_id=doctor.id, given=given,
                     actor_id="", now=week_ago)  # fmt: skip
        session.commit()


def test_the_last_prescription_can_be_repeated_into_the_form(app: FastAPI, ui: TestClient) -> None:
    earlier_visit(app)
    visit = token(app, "A-08")

    form = ui.get(f"/doctor/visits/{visit.id}").text
    repeated = ui.get(f"/doctor/visits/{visit.id}?repeat=1").text

    assert "Repeat last prescription" in form and 'value="Amlodipine 5 mg"' not in form
    assert 'value="Amlodipine 5 mg"' in repeated and 'value="1-0-0 x30d"' in repeated
    assert 'value="Testamlo"' in repeated and 'value="Aspirin 75 mg"' in repeated
    assert consults(app)[0].diagnosis == "Test hypertension"  # nothing new saved by repeating


def test_repeat_is_not_offered_without_an_earlier_prescription(
    app: FastAPI, ui: TestClient
) -> None:
    page = ui.get(f"/doctor/visits/{token(app, 'A-08').id}").text

    assert "Repeat last prescription" not in page


def test_a_signed_consultation_is_changed_by_a_new_version_with_a_reason(
    app: FastAPI, ui: TestClient
) -> None:
    visit = token(app, "A-08")
    ui.post(f"/doctor/visits/{visit.id}", data=VISIT)
    changed = VISIT | {"dose": ["1-0-1 x3d AF", "", "0-0-1 x3d"], "reason": "Shorter course"}

    form = ui.get(f"/doctor/visits/{visit.id}/change").text
    response = ui.post(f"/doctor/visits/{visit.id}/change", data=changed)
    page = ui.get(f"/doctor/visits/{visit.id}").text

    assert 'value="1-0-1 x5d AF"' in form and 'name="reason"' in form  # opens with what was signed
    assert response.status_code == 303
    first, second = sorted(consults(app), key=lambda c: c.version)
    assert second.supersedes_id == first.id and second.change_reason == "Shorter course"
    assert "1-0-1 x3d AF" in page and "Version 2" in page
    # The worked-out quantities are left empty in the form, to be worked out again from a
    # changed dose (a shorter course must not keep the old 10 tablets).
    assert 'value="10"' not in form
    assert [r.dose for r in rx_lines(app)].count("1-0-1 x5d AF") == 1  # the first stays as it was


def test_a_change_needs_a_reason(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    ui.post(f"/doctor/visits/{visit.id}", data=VISIT)

    response = ui.post(f"/doctor/visits/{visit.id}/change", data=VISIT | {"reason": " "})

    assert response.status_code == 422 and "Say why" in response.text
    assert len(consults(app)) == 1


def test_changing_needs_the_consult_permission(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    ui.post(f"/doctor/visits/{visit.id}", data=VISIT)
    restrict(app, "patient.view", "queue.manage", "opd.triage")

    response = ui.post(f"/doctor/visits/{visit.id}/change", data=VISIT | {"reason": "x"})

    assert response.status_code == 403 and len(consults(app)) == 1


def test_a_quantity_the_doctor_typed_is_kept_when_changing(app: FastAPI, ui: TestClient) -> None:
    visit = token(app, "A-08")
    ui.post(f"/doctor/visits/{visit.id}", data=VISIT | {"quantity": ["15", "", ""]})

    form = ui.get(f"/doctor/visits/{visit.id}/change").text

    assert 'value="15"' in form
