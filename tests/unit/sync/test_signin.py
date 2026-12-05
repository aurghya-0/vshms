"""First sign-in on a computer with a password checked by the relay (docs/SYNC.md, part 4).
Synthetic data only."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.fake_relay import HOSPITAL_PHRASE, PERSON_PHRASE, FakeRelay
from tests.helpers import BAD_PHRASE, LONG_PHRASE
from vshms.core import accounts
from vshms.core.audit import AuditEvent
from vshms.core.hlc import HybridClock
from vshms.sync import device, inbox, signin
from vshms.sync.relay import RelayClient

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def enrolled(session: Session, relay: FakeRelay, *, synced: bool = True) -> RelayClient:
    """Connected; by default also through its first sync (the hospital's cloud is empty)."""
    enrolment = device.connect(
        session, RelayClient(relay.url, transport=relay.transport()), hospital="TST",
        password=HOSPITAL_PHRASE, label="Test PC", site="", current_device_code="1", now=T0,
    )  # fmt: skip
    assert isinstance(enrolment, device.Enrolment)
    session.commit()
    client = RelayClient(relay.url, token=enrolment.token, transport=relay.transport())
    if synced:
        inbox.pull_pending(session, client, HybridClock("1"), T0)
    return client


def test_the_first_administrator_is_created_on_a_new_computer(session: Session) -> None:
    relay = FakeRelay()
    login = relay.add_login("admin.tst", first_admin=True, must_change=True)
    client = enrolled(session, relay)

    checked = signin.check_password(session, client, username="Admin.TST",
                                    password=PERSON_PHRASE, now=T0)  # fmt: skip

    assert checked.user_id == login.user_id and checked.must_change and checked.change_ticket
    user = session.get(accounts.User, login.user_id)
    assert user is not None and user.username == "admin.tst"
    assert accounts.role_codes_for(session, user.id) == ["admin"]


def test_a_person_already_on_this_computer_signs_in(session: Session) -> None:
    relay = FakeRelay()
    accounts.seed_default_roles(session)
    user = accounts.create_user(session, username="asha", full_name="Asha Test",
                                role_codes=["nurse"])  # fmt: skip
    relay.add_login("asha").user_id = user.id
    client = enrolled(session, relay)

    checked = signin.check_password(session, client, username="asha", password=PERSON_PHRASE,
                                    now=T0)  # fmt: skip

    assert checked.user_id == user.id and not checked.must_change
    event = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "login.password_online")
    ).one()
    assert event.actor_id == user.id and PERSON_PHRASE not in event.detail


def test_someone_not_yet_synced_to_this_computer_is_told_to_wait(session: Session) -> None:
    relay = FakeRelay()
    relay.add_login("ravi")
    client = enrolled(session, relay)

    with pytest.raises(signin.FirstSignInError) as refused:
        signin.check_password(session, client, username="ravi", password=PERSON_PHRASE, now=T0)

    assert refused.value.code == "not_here_yet"
    assert session.scalars(select(accounts.User)).first() is None


def test_a_person_switched_off_here_cannot_sign_in_even_if_the_relay_agrees(
    session: Session,
) -> None:
    relay = FakeRelay()
    accounts.seed_default_roles(session)
    user = accounts.create_user(session, username="asha", full_name="Asha Test",
                                role_codes=["nurse"])  # fmt: skip
    user.active = False
    relay.add_login("asha").user_id = user.id
    client = enrolled(session, relay)

    with pytest.raises(signin.FirstSignInError) as refused:
        signin.check_password(session, client, username="asha", password=PERSON_PHRASE, now=T0)

    assert refused.value.code == "inactive"


def test_the_first_administrator_cannot_take_a_username_already_used_here(
    session: Session,
) -> None:
    relay = FakeRelay()
    accounts.seed_default_roles(session)
    accounts.create_user(session, username="admin", full_name="Local Admin", role_codes=["admin"])
    relay.add_login("admin", first_admin=True)
    client = enrolled(session, relay)

    with pytest.raises(signin.FirstSignInError) as refused:
        signin.check_password(session, client, username="admin", password=PERSON_PHRASE, now=T0)

    assert refused.value.code == "username_clash"


@pytest.mark.parametrize(
    ("username", "phrase", "code"),
    [("asha", BAD_PHRASE, "wrong_password"), ("", PERSON_PHRASE, "bad_request")],
)
def test_refusals_say_why(session: Session, username: str, phrase: str, code: str) -> None:
    relay = FakeRelay()
    relay.add_login("asha")
    client = enrolled(session, relay)

    with pytest.raises(signin.FirstSignInError) as refused:
        signin.check_password(session, client, username=username, password=phrase, now=T0)

    assert refused.value.code == code


def test_a_temporary_password_is_changed_with_the_ticket(session: Session) -> None:
    relay = FakeRelay()
    login = relay.add_login("admin.tst", first_admin=True, must_change=True)
    client = enrolled(session, relay)
    checked = signin.check_password(session, client, username="admin.tst",
                                    password=PERSON_PHRASE, now=T0)  # fmt: skip

    with pytest.raises(signin.FirstSignInError) as mismatch:
        signin.change_temporary_password(client, username="admin.tst",
                                         ticket=checked.change_ticket, new=LONG_PHRASE,
                                         repeated=BAD_PHRASE)  # fmt: skip
    signin.change_temporary_password(client, username="admin.tst", ticket=checked.change_ticket,
                                     new=LONG_PHRASE, repeated=LONG_PHRASE)  # fmt: skip

    assert mismatch.value.code == "mismatch"
    assert login.phrase == LONG_PHRASE and not login.must_change


def test_the_first_administrator_waits_for_the_first_sync_on_a_new_computer(
    session: Session,
) -> None:
    relay = FakeRelay()
    relay.add_login("admin.tst", first_admin=True)
    client = enrolled(session, relay, synced=False)

    with pytest.raises(signin.FirstSignInError) as refused:
        signin.check_password(session, client, username="admin.tst", password=PERSON_PHRASE, now=T0)

    assert refused.value.code == "not_here_yet"
    assert session.scalars(select(accounts.Role)).first() is None  # no roles of its own made
