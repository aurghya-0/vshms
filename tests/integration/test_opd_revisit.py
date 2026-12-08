"""Follow-ups and free revisits (docs/OPD.md part 6; owner's decision, 08-12-2026): a revisit to
the same doctor within the days an administrator sets is billed with the consultation at no
charge; the queue shows who was asked back and who is due back today. Synthetic data only."""

from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import IST_NOW, restrict, seed_opd, signed_in_client
from vshms.admin.models import Practitioner
from vshms.billing import services as billing
from vshms.billing.models import InvoiceLine
from vshms.core import audit
from vshms.opd import revisit
from vshms.opd.models import Consult, QueueToken, Status
from vshms.patients.models import Patient

TODAY = IST_NOW.date()
RAFIQ = "KM1-002871"  # token A-08 today, with Dr. A. Rao


@pytest.fixture
def ui(app: FastAPI) -> Iterator[TestClient]:
    seed_opd(app)
    with signed_in_client(app) as client:
        yield client


def ids(app: FastAPI, doctor: str = "Dr. A. Rao") -> tuple[str, str]:
    with app.state.session_factory() as session:
        patient = session.scalars(select(Patient.id).where(Patient.uhid == RAFIQ)).one()
        rao = session.scalars(select(Practitioner.id).where(Practitioner.full_name == doctor)).one()
    return patient, rao


def past_visit(
    app: FastAPI, days_ago: int, *, doctor: str = "Dr. A. Rao", service: str = "consult",
    void: bool = False, follow_up_on: object = None,
) -> None:  # fmt: skip
    """An earlier OPD visit of Rafiq Ali's with ``doctor``, billed for ``service``."""
    patient_id, doctor_id = ids(app, doctor)
    day = TODAY - timedelta(days=days_ago)
    when = IST_NOW - timedelta(days=days_ago)
    with app.state.session_factory() as session:
        token = QueueToken(
            token=f"Z-{days_ago:02d}", queue_date=day, patient_id=patient_id,
            practitioner_id=doctor_id, status=Status.DONE.value, issued_at=when,
        )  # fmt: skip
        session.add(token)
        session.flush()
        invoice = billing.create_invoice(
            session, billing.BillRequest(patient_id=patient_id, items=[(service, 1)],
                                         discount_paise=0, mode="Cash", received_paise=None,
                                         token_id=token.id, doctor_name=doctor),
            device_code="1", now=when, today=day,
        )  # fmt: skip
        if void:
            billing.void_invoice(session, invoice.id, reason="Test", actor_id="", now=when)
        if follow_up_on is not None:
            session.add(Consult(patient_id=patient_id, token_id=token.id,
                                practitioner_id=doctor_id, follow_up_on=follow_up_on,
                                signed_at=when))  # fmt: skip
        session.commit()


def set_days(app: FastAPI, days: int) -> None:
    with app.state.session_factory() as session:
        revisit.set_free_days(session, days, actor_id="", now=IST_NOW)
        session.commit()


def bill_page(ui: TestClient) -> str:
    return ui.get(f"/billing/new?uhid={RAFIQ}&token=A-08").text


def test_a_revisit_within_the_days_set_is_billed_free(app: FastAPI, ui: TestClient) -> None:
    past_visit(app, 5)
    set_days(app, 7)

    page = bill_page(ui)
    saved = ui.post("/billing", data={"uhid": RAFIQ, "token": "A-08", "sid": ["consult"],
                                      "qty": ["1"], "mode": "Cash"})  # fmt: skip

    assert "Free revisit" in page and "28-11-2026" in page  # paid on, five days back
    assert saved.status_code == 303, saved.text[:300]
    with app.state.session_factory() as session:
        line = session.scalars(
            select(InvoiceLine).where(InvoiceLine.service_code == "consult")
            .order_by(InvoiceLine.created_at.desc())
        ).first()  # fmt: skip
    assert line is not None and line.amount_paise == 0 and "free revisit" in line.name


def test_after_the_days_set_the_full_fee_is_charged(app: FastAPI, ui: TestClient) -> None:
    past_visit(app, 8)
    set_days(app, 7)

    assert "Free revisit" not in bill_page(ui)


def test_with_no_days_set_every_visit_is_charged(app: FastAPI, ui: TestClient) -> None:
    past_visit(app, 1)

    assert "Free revisit" not in bill_page(ui)


def test_only_a_paid_consultation_with_the_same_doctor_counts(app: FastAPI, ui: TestClient) -> None:
    set_days(app, 7)
    past_visit(app, 2, doctor="Dr. S. Khan")  # another doctor
    past_visit(app, 3, service="cbc")  # not a consultation
    past_visit(app, 4, void=True)  # cancelled

    assert "Free revisit" not in bill_page(ui)


def test_the_form_cannot_make_a_consultation_free(app: FastAPI, ui: TestClient) -> None:
    saved = ui.post("/billing", data={"uhid": RAFIQ, "token": "A-08", "sid": ["consult"],
                                      "qty": ["1"], "mode": "Cash", "free": "1"})  # fmt: skip

    assert saved.status_code == 303
    with app.state.session_factory() as session:
        line = session.scalars(
            select(InvoiceLine).where(InvoiceLine.service_code == "consult")
        ).one()
    assert line.amount_paise > 0


def test_the_queue_marks_a_follow_up_and_a_free_revisit(app: FastAPI, ui: TestClient) -> None:
    past_visit(app, 5, follow_up_on=TODAY)
    set_days(app, 7)

    page = ui.get("/").text

    row = page[page.index("Rafiq Ali") :]
    row = row[: row.index("</tr>")]
    assert "Follow-up" in row and "03-12-2026" in row and "Free revisit" in row


def test_patients_due_back_today_without_a_token_are_listed(app: FastAPI, ui: TestClient) -> None:
    _, doctor_id = ids(app)
    with app.state.session_factory() as session:
        other = session.scalars(select(Patient).where(Patient.uhid != RAFIQ)).all()
        tokened = set(session.scalars(select(QueueToken.patient_id)).all())
        free = next(p for p in other if p.id not in tokened)
        session.add(Consult(patient_id=free.id, practitioner_id=doctor_id, follow_up_on=TODAY,
                            signed_at=IST_NOW - timedelta(days=7)))  # fmt: skip
        session.commit()
        name = free.name

    page = ui.get("/").text

    side = page[page.index("Due back today") :]
    assert name in side[: side.index("</section>")]


def test_an_administrator_sets_the_free_days_and_it_is_audited(
    app: FastAPI, ui: TestClient
) -> None:
    saved = ui.post("/settings/modules/revisit", data={"free_days": "7"})
    refused = ui.post("/settings/modules/revisit", data={"free_days": "abc"})

    assert saved.status_code == refused.status_code == 303
    assert "problem=" in refused.headers["location"]
    with app.state.session_factory() as session:
        assert revisit.free_days(session) == 7
        actions = session.scalars(select(audit.AuditEvent.action)).all()
    assert "opd.free_revisit_days_set" in actions
    assert 'value="7"' in ui.get("/settings/modules").text


def test_setting_the_free_days_needs_the_settings_permission(app: FastAPI, ui: TestClient) -> None:
    restrict(app, "billing.create")

    assert ui.post("/settings/modules/revisit", data={"free_days": "7"}).status_code == 403
    with app.state.session_factory() as session:
        assert revisit.free_days(session) == 0


def test_the_free_days_are_kept_within_bounds(app: FastAPI, ui: TestClient) -> None:
    with app.state.session_factory() as session, pytest.raises(revisit.RevisitError):
        revisit.set_free_days(session, revisit.MAX_FREE_DAYS + 1, actor_id="", now=IST_NOW)
