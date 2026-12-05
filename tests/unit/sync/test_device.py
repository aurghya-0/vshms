"""Enrolling this computer with the relay (docs/SYNC.md, part 3), against the fake relay.
Synthetic data only."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.fake_relay import HOSPITAL_PHRASE, FakeRelay
from tests.helpers import BAD_PHRASE
from vshms.core import accounts
from vshms.core.audit import AuditEvent
from vshms.sync import device
from vshms.sync.relay import RelayClient

T0 = datetime(2026, 12, 5, 11, 0, tzinfo=UTC)


def client(relay: FakeRelay) -> RelayClient:
    return RelayClient(relay.url, transport=relay.transport())


def connect(
    session: Session, relay: FakeRelay, **changes: str
) -> device.Enrolment | device.ChooseSite:
    args = {"hospital": "tst", "password": HOSPITAL_PHRASE, "label": "Test reception PC",
            "site": "", "current_device_code": "1"} | changes  # fmt: skip
    return device.connect(session, client(relay), now=T0, **args)


def test_a_new_computer_keeps_the_codes_and_token_the_relay_gave(session: Session) -> None:
    relay = FakeRelay()

    enrolment = connect(session, relay)
    session.commit()

    assert isinstance(enrolment, device.Enrolment)
    stored = device.current(session)
    assert stored is not None
    assert (stored.hospital_code, stored.site_code, stored.device_code) == ("TST", "A", "1")
    assert stored.token == relay.devices[0].token
    assert stored.relay_url == relay.url and stored.pulled_seq == 0
    assert relay.requests[0][1]["has_data"] is False and relay.requests[0][1]["device_code"] == ""


def test_the_password_and_token_never_reach_the_audit_log(session: Session) -> None:
    relay = FakeRelay()

    connect(session, relay)
    session.commit()

    event = session.scalars(select(AuditEvent).where(AuditEvent.action == "sync.enrolled")).one()
    assert HOSPITAL_PHRASE not in event.detail and relay.devices[0].token not in event.detail
    assert '"site":"A"' in event.detail.replace(" ", "")


def test_a_hospital_with_several_branches_asks_which_one(session: Session) -> None:
    relay = FakeRelay(sites={"A": "Test Branch A", "B": "Test Branch B"})

    asked = connect(session, relay)
    chosen = connect(session, relay, site="B")

    assert asked == device.ChooseSite([device.Site("A", "Test Branch A"),
                                       device.Site("B", "Test Branch B")])  # fmt: skip
    assert isinstance(chosen, device.Enrolment) and chosen.site_code == "B"


def test_an_install_with_staff_joins_with_its_records_and_asks_to_keep_its_code(
    session: Session,
) -> None:
    accounts.seed_default_roles(session)
    accounts.create_user(session, username="asha", full_name="Asha Test", role_codes=["nurse"])
    relay = FakeRelay()

    enrolment = connect(session, relay, current_device_code="3")

    assert isinstance(enrolment, device.Enrolment) and enrolment.device_code == "3"
    assert relay.requests[0][1]["has_data"] is True


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"password": BAD_PHRASE}, "wrong_password"), ({"hospital": "nope"}, "wrong_password"),
     ({"site": "Z"}, "unknown_site"), ({"label": " "}, "bad_request")],
)  # fmt: skip
def test_a_refusal_says_why_and_stores_nothing(
    session: Session, changes: dict[str, str], code: str
) -> None:
    with pytest.raises(device.ConnectError) as refused:
        connect(session, FakeRelay(), **changes)

    assert refused.value.code == code
    assert device.current(session) is None


def test_no_internet_is_reported_as_offline(session: Session) -> None:
    with pytest.raises(device.ConnectError) as refused:
        connect(session, FakeRelay(offline=True))

    assert refused.value.code == "offline"


def test_a_connected_computer_cannot_connect_again(session: Session) -> None:
    relay = FakeRelay()
    connect(session, relay)
    session.commit()

    with pytest.raises(device.ConnectError) as refused:
        connect(session, relay)

    assert refused.value.code == "already_connected" and len(relay.devices) == 1


def test_codes_from_the_relay_that_would_break_document_numbers_are_refused(
    session: Session,
) -> None:
    relay = FakeRelay(sites={"TOOLONG": "Test Branch"})

    with pytest.raises(device.ConnectError) as refused:
        connect(session, relay)

    assert refused.value.code == "relay_error" and device.current(session) is None
