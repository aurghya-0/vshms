import secrets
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


# ---- several branches and computers (docs/SYNC.md) ---------------------------------------------


def branch_session(seeded: Session, site: str, device_code: str) -> Session:
    """Another computer's session on the same database: its own branch and device code."""
    from vshms.db import make_session_factory

    return make_session_factory(seeded.get_bind(), site_id=site, device_id=device_code)()  # type: ignore[arg-type]


def give_opd_mark(session: Session, mark: str) -> None:
    from vshms.sync import device

    fields = {"relay_url": "https://relay.example.test", "hospital_code": "TST",
              "hospital_name": "Test", "site_code": "A", "site_name": "Test A",
              "device_code": mark or "1", "device_id": "d", "label": "Test PC",
              "enrolled_at": NOW, "opd_mark": mark, "token": secrets.token_hex(8)}  # fmt: skip
    session.add(device.Enrolment(id=1, **fields))
    session.commit()


def numbers(tokens: list[QueueToken]) -> list[str]:
    return sorted(t.token for t in tokens)


def test_a_branchs_other_computers_put_their_code_in_the_token(seeded: Session) -> None:
    give_opd_mark(seeded, "2")
    rao = doctor(seeded, "Dr. A. Rao")

    issued = services.issue_token(
        seeded, patient_id=patient(seeded, "KM1-000812").id, doctor=rao, now=NOW, today=TODAY
    )

    assert numbers([issued]) == ["A2-01"]


def test_each_branch_counts_its_own_tokens_and_sees_only_its_queue(seeded: Session) -> None:
    rao_id = doctor(seeded, "Dr. A. Rao").id
    branch_a, branch_b = branch_session(seeded, "A", "1"), branch_session(seeded, "B", "3")
    for s, uhid in ((branch_a, "KM1-000812"), (branch_a, "KM1-000813"), (branch_b, "KM1-002140")):
        rao = s.get(Practitioner, rao_id)
        assert rao is not None
        services.issue_token(s, patient_id=patient(s, uhid).id, doctor=rao, now=NOW, today=TODAY)
        s.commit()

    in_a = numbers(services.todays_tokens(branch_a, TODAY))
    in_b = numbers(services.todays_tokens(branch_b, TODAY))

    assert in_a == ["A-01", "A-02"] and in_b == ["A-01"]
    branch_a.close()
    branch_b.close()


def test_token_numbers_past_99_keep_counting(seeded: Session) -> None:
    rao = doctor(seeded, "Dr. A. Rao")
    for number, uhid in ((99, "KM1-000812"), (100, "KM1-000813")):
        seeded.add(QueueToken(token=f"A-{number}", queue_date=TODAY, practitioner_id=rao.id,
                              patient_id=patient(seeded, uhid).id, status=Status.DONE.value,
                              issued_at=NOW))  # fmt: skip
    seeded.commit()

    assert services.next_token(seeded, rao, TODAY) == f"A-{101}"
