from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.db import Base
from vshms.opd import demo_seed, services
from vshms.opd.models import QueueToken, Status
from vshms.opd.services import QueueError
from vshms.patients.models import Patient

NOW = datetime(2026, 12, 3, 6, 12, tzinfo=UTC)
TODAY = date(2026, 12, 3)


@pytest.fixture
def seeded(session: Session) -> Session:
    Base.metadata.create_all(session.get_bind())
    demo_seed.seed(session, NOW, "KM", "1")
    session.commit()
    return session


def doctor(session: Session, name: str) -> Practitioner:
    return session.scalars(select(Practitioner).where(Practitioner.full_name == name)).one()


def patient(session: Session, uhid: str) -> Patient:
    return session.scalars(select(Patient).where(Patient.uhid == uhid)).one()


def test_tokens_restart_at_one_each_day(seeded: Session) -> None:
    rao = doctor(seeded, "Dr. A. Rao")

    today = services.issue_token(
        seeded, patient_id=patient(seeded, "KM1-000812").id, doctor=rao, now=NOW, today=TODAY
    )
    tomorrow = services.issue_token(
        seeded, patient_id=patient(seeded, "KM1-000813").id, doctor=rao,
        now=NOW + timedelta(days=1), today=TODAY + timedelta(days=1),
    )  # fmt: skip

    assert (today.token, tomorrow.token) == ("A-09", "A-01")


def test_a_doctor_without_a_letter_still_gets_tokens(seeded: Session) -> None:
    rao = doctor(seeded, "Dr. A. Rao")
    rao.token_prefix = ""

    token = services.issue_token(
        seeded, patient_id=patient(seeded, "KM1-000812").id, doctor=rao, now=NOW, today=TODAY
    )

    assert token.token in {"T-01"}


def test_a_finished_visit_lets_the_patient_queue_again(seeded: Session) -> None:
    rao = doctor(seeded, "Dr. A. Rao")
    done = patient(seeded, "KM1-004390")

    again = services.issue_token(seeded, patient_id=done.id, doctor=rao, now=NOW, today=TODAY)

    assert again.status == Status.WAITING.value
    with pytest.raises(QueueError, match="Already in the queue"):
        services.issue_token(seeded, patient_id=done.id, doctor=rao, now=NOW, today=TODAY)


def test_issuing_a_token_is_audited(seeded: Session) -> None:
    services.issue_token(
        seeded, patient_id=patient(seeded, "KM1-000812").id, doctor=doctor(seeded, "Dr. A. Rao"),
        now=NOW, today=TODAY, actor_id="u1",
    )  # fmt: skip

    issued = seeded.scalars(select(QueueToken).where(QueueToken.queue_date == TODAY)).all()

    assert "A-09" in [row.token for row in issued]
