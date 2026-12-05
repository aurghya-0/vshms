"""Staff passwords and the computers list on a connected online install (docs/SYNC.md, part 4),
with the fake relay standing in for the cloud. Synthetic data only."""

from urllib.parse import unquote_plus

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from tests.fake_relay import HOSPITAL_PHRASE, PERSON_PHRASE, FakeRelay
from tests.helpers import BAD_PHRASE, LONG_PHRASE, restrict, signed_in_client
from vshms.core import accounts
from vshms.sync import device, inbox


def where(response: Response) -> str:
    """The redirect's address, readable: its message unquoted."""
    return unquote_plus(response.headers["location"])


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


def test_the_computers_page_counts_changes_set_aside(admin: TestClient, online: FastAPI) -> None:
    with online.state.session_factory() as session:
        for row in ("r1", "r2"):
            session.add(inbox.Parked(relay_seq=1, table_name="core_role", row_id=row, hlc="h",
                                     op="insert", snapshot="{}", reason="clash"))  # fmt: skip
        session.commit()

    page = admin.get("/settings/computers").text

    assert "2 changes from the hospital" in page and "same role code" in page


def test_staff_without_a_pin_on_this_computer_are_marked(admin: TestClient) -> None:
    admin.post("/settings/staff", data={"full_name": "Test Rina Das", "role": "nurse",
                                        "temporary": LONG_PHRASE,
                                        "my_password": PERSON_PHRASE})  # fmt: skip

    rows = admin.get("/settings/staff").text.split("<tr>")

    rina = next(r for r in rows if "Test Rina Das" in r)
    me = next(r for r in rows if "tester" in r)
    assert "No PIN here yet" in rina and "No PIN here yet" not in me


def test_an_offline_install_never_says_no_pin_here_yet(app: FastAPI) -> None:
    client = signed_in_client(app)

    page = client.get("/settings/staff").text

    assert "No PIN here yet" not in page


def set_aside_department(online: FastAPI) -> int:
    """This computer has department TGEN; another computer's TGEN is set aside."""
    import json

    from vshms.admin.models import Department
    from vshms.core.hlc import HybridClock

    theirs = {"id": "0190a000-0000-7000-8000-00000000d001", "code": "TGEN",
              "name": "Test general (theirs)", "active": True, "site_id": "A",
              "device_id": "9", "created_at": "2026-12-01T10:00:00+00:00",
              "updated_hlc": "", "deleted": False}  # fmt: skip
    with online.state.session_factory() as session:
        session.add(Department(code="TGEN", name="Test general (ours)"))
        parked = inbox.Parked(relay_seq=1, table_name="master_department", row_id=theirs["id"],
                              hlc=HybridClock("9").now().encode(), op="insert",
                              snapshot=json.dumps(theirs), reason="clash")  # fmt: skip
        session.add(parked)
        session.commit()
        return parked.id


def test_a_code_used_on_two_computers_is_listed_and_renamed(
    admin: TestClient, online: FastAPI
) -> None:
    from vshms.admin.models import Department

    parked_id = set_aside_department(online)
    page = admin.get("/settings/computers").text

    done = admin.post(f"/settings/computers/clashes/{parked_id}", data={"new_code": "tgen2"})

    assert "Codes used on two computers" in page and "Test general (theirs)" in page
    assert done.status_code == 303 and "record is saved here" in where(done)
    with online.state.session_factory() as session:
        names = {d.code: d.name for d in session.scalars(select(Department))}
        assert names == {"TGEN": "Test general (theirs)", "TGEN2": "Test general (ours)"}
        assert inbox.parked_count(session) == 0


def test_a_new_code_already_used_is_refused(admin: TestClient, online: FastAPI) -> None:
    parked_id = set_aside_department(online)

    refused = admin.post(f"/settings/computers/clashes/{parked_id}", data={"new_code": "TGEN"})

    assert refused.status_code == 303 and "different code" in where(refused)
    with online.state.session_factory() as session:
        assert inbox.parked_count(session) == 1


def test_renaming_a_clash_needs_the_masters_permission(admin: TestClient, online: FastAPI) -> None:
    parked_id = set_aside_department(online)
    restrict(online, "patient.view")

    refused = admin.post(f"/settings/computers/clashes/{parked_id}", data={"new_code": "TGEN2"})

    assert refused.status_code == 403
    with online.state.session_factory() as session:
        assert inbox.parked_count(session) == 1
