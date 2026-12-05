"""Staff passwords and the computers list on a connected online install (docs/SYNC.md, part 4),
with the fake relay standing in for the cloud. Synthetic data only."""

import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from tests.fake_relay import HOSPITAL_PHRASE, PERSON_PHRASE, FakeRelay
from tests.helpers import BAD_PHRASE, LONG_PHRASE, fast_hasher, restrict, signed_in_client
from vshms.config import Settings
from vshms.core import accounts
from vshms.db import Base
from vshms.main import create_app
from vshms.sync import device


def where(response: Response) -> str:
    """The redirect's address, readable: its message unquoted."""
    return unquote_plus(response.headers["location"])


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay()


@pytest.fixture
def online(tmp_path: Path, relay: FakeRelay) -> Iterator[FastAPI]:
    settings = Settings(data_dir=tmp_path / "data", debug=True, cloud_url=relay.url,
                        hospital_code="TST")  # fmt: skip
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.relay_transport = relay.transport()
    Base.metadata.create_all(app.state.engine)
    client = TestClient(app, follow_redirects=False)
    page = client.get("/connect").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token is not None
    client.post("/connect", data={"csrf_token": token.group(1), "hospital": "TST",
                                  "password": HOSPITAL_PHRASE, "label": "Test PC"})  # fmt: skip
    yield app
    app.state.engine.dispose()


@pytest.fixture
def admin(online: FastAPI, relay: FakeRelay) -> TestClient:
    """Signed in, with a login on the relay under the same id (username "tester")."""
    client = signed_in_client(online)
    with online.state.session_factory() as session:
        accounts.seed_default_roles(session)
        session.commit()
        me = session.scalars(select(accounts.User).where(accounts.User.username == "tester")).one()
    relay.add_login("tester").user_id = me.id
    return client


def test_a_new_staff_member_gets_a_temporary_password_on_the_relay(
    admin: TestClient, online: FastAPI, relay: FakeRelay
) -> None:
    form = admin.get("/settings/staff").text

    done = admin.post("/settings/staff", data={"full_name": "Test Rina Das", "role": "nurse",
                                                "temporary": LONG_PHRASE,
                                                "my_password": PERSON_PHRASE})  # fmt: skip

    assert 'name="temporary"' in form and 'name="pin"' not in form
    assert done.status_code == 303 and "temporary password" in where(done)
    with online.state.session_factory() as session:
        rina = session.scalars(
            select(accounts.User).where(accounts.User.full_name == "Test Rina Das")
        ).one()
        assert session.get(accounts.DevicePin, rina.id) is None  # her PIN comes at first sign-in
    login = relay.logins[rina.username]
    assert login.user_id == rina.id and login.must_change and login.phrase == LONG_PHRASE


def test_a_wrong_own_password_saves_nothing(
    admin: TestClient, online: FastAPI, relay: FakeRelay
) -> None:
    refused = admin.post("/settings/staff", data={"full_name": "Test Rina Das", "role": "nurse",
                                                   "temporary": LONG_PHRASE,
                                                   "my_password": BAD_PHRASE})  # fmt: skip

    assert "Your own password is not right" in where(refused)
    with online.state.session_factory() as session:
        found = session.scalars(
            select(accounts.User).where(accounts.User.full_name == "Test Rina Das")
        ).first()
    assert found is None and "rina" not in relay.logins


def test_no_internet_saves_nothing(admin: TestClient, online: FastAPI, relay: FakeRelay) -> None:
    relay.offline = True

    refused = admin.post("/settings/staff", data={"full_name": "Test Rina Das", "role": "nurse",
                                                   "temporary": LONG_PHRASE,
                                                   "my_password": PERSON_PHRASE})  # fmt: skip

    assert "could not be reached" in where(refused)
    with online.state.session_factory() as session:
        assert (
            session.scalars(
                select(accounts.User).where(accounts.User.full_name == "Test Rina Das")
            ).first()
            is None
        )


def test_a_forgotten_password_is_replaced_by_a_temporary_one(
    admin: TestClient, online: FastAPI, relay: FakeRelay
) -> None:
    new_staff = {"full_name": "Test Rina Das", "role": "nurse", "temporary": LONG_PHRASE,
                 "my_password": PERSON_PHRASE}  # fmt: skip
    admin.post("/settings/staff", data=new_staff)
    with online.state.session_factory() as session:
        rina = session.scalars(
            select(accounts.User).where(accounts.User.full_name == "Test Rina Das")
        ).one()
    relay.logins[rina.username].must_change = False

    page = admin.get(f"/settings/staff/{rina.id}").text
    reset = {"temporary": "another long phrase", "my_password": PERSON_PHRASE}
    done = admin.post(f"/settings/staff/{rina.id}/password", data=reset)

    assert "Temporary password" in page and "New PIN on this computer" in page
    assert "Temporary password set" in where(done)
    assert relay.logins[rina.username].phrase == "another long phrase"
    assert relay.logins[rina.username].must_change


def test_staff_passwords_need_the_staff_permission(admin: TestClient, online: FastAPI) -> None:
    restrict(online, "patient.view")

    refused = admin.post("/settings/staff", data={"full_name": "Test Rina Das", "role": "nurse",
                                                   "temporary": LONG_PHRASE,
                                                   "my_password": PERSON_PHRASE})  # fmt: skip
    page = admin.get("/settings/computers")

    assert refused.status_code == 403 and page.status_code == 403


def test_the_computers_page_lists_and_revokes(
    admin: TestClient, online: FastAPI, relay: FakeRelay
) -> None:
    relay.enrol({"hospital": "TST", "password": HOSPITAL_PHRASE, "label": "Test ward PC"})
    ward = relay.devices[1]

    page = admin.get("/settings/computers").text
    wrong = admin.post(f"/settings/computers/{ward.id}/revoke", data={"my_password": BAD_PHRASE})
    done = admin.post(f"/settings/computers/{ward.id}/revoke", data={"my_password": PERSON_PHRASE})

    assert "Test PC" in page and "Test ward PC" in page and "This computer" in page
    assert "Computers" in admin.get("/").text  # in the sidebar
    assert "not right" in where(wrong) and "revoked" in where(done)
    assert ward.revoked
    with online.state.session_factory() as session:
        enrolment = device.current(session)
        assert enrolment is not None and enrolment.revoked_at is None  # this one still syncs


def test_revoking_this_computer_is_noted_here(
    admin: TestClient, online: FastAPI, relay: FakeRelay
) -> None:
    mine = relay.devices[0]

    admin.post(f"/settings/computers/{mine.id}/revoke", data={"my_password": PERSON_PHRASE})
    page = admin.get("/settings/computers").text

    assert "This computer is revoked" in page
    with online.state.session_factory() as session:
        enrolment = device.current(session)
        assert enrolment is not None and enrolment.revoked_at is not None


def test_an_offline_install_has_no_computers_page_and_keeps_pins(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/settings/computers")
    form = client.get("/settings/staff").text

    assert page.status_code == 303
    assert 'name="pin"' in form and 'name="temporary"' not in form
    assert "/settings/computers" not in client.get("/").text


def test_the_computers_page_says_when_the_cloud_cannot_be_reached(
    admin: TestClient, relay: FakeRelay
) -> None:
    relay.offline = True

    page = admin.get("/settings/computers")

    assert page.status_code == 200 and "could not be reached" in page.text
