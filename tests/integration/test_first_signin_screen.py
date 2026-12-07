"""First sign-in on a computer of an online install: password, a new password if it was
temporary, then a PIN for this computer (docs/SYNC.md, part 4). Synthetic data only."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fake_relay import HOSPITAL_PHRASE, PERSON_PHRASE, FakeLogin, FakeRelay
from tests.helpers import BAD_PHRASE, LONG_PHRASE, fast_hasher
from vshms.config import Settings
from vshms.core import accounts, auth
from vshms.db import Base
from vshms.main import create_app
from vshms.sync.runner import SyncRunner


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay()


@pytest.fixture
def admin(relay: FakeRelay) -> FakeLogin:
    return relay.add_login("admin.tst", first_admin=True, must_change=True)


@pytest.fixture
def connected(tmp_path: Path, relay: FakeRelay) -> Iterator[FastAPI]:
    settings = Settings(data_dir=tmp_path / "data", debug=True, cloud_url=relay.url,
                        hospital_code="TST")  # fmt: skip
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.relay_transport = relay.transport()
    Base.metadata.create_all(app.state.engine)
    client = TestClient(app, follow_redirects=False)
    page = client.get("/connect").text
    client.post("/connect", data={"csrf_token": token(page), "hospital": "TST",
                                  "password": HOSPITAL_PHRASE, "label": "Test PC"})  # fmt: skip
    assert app.state.enrolled
    SyncRunner(app.state).run_once()  # the first sync, as the app does straight after connecting
    yield app
    app.state.engine.dispose()


def token(page: str) -> str:
    found = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert found is not None
    return found.group(1)


def submit(client: TestClient, path: str, **form: str):  # type: ignore[no-untyped-def]
    page = client.get(path).text
    return client.post(path, data={"csrf_token": token(page), **form})


def test_the_first_administrator_signs_in_changes_the_password_and_picks_a_pin(
    connected: FastAPI, admin: FakeLogin
) -> None:
    client = TestClient(connected, follow_redirects=False)

    login = client.get("/login").text
    checked = submit(client, "/login/first", username="admin.tst", password=PERSON_PHRASE)
    changed = submit(client, "/login/first/password", new=LONG_PHRASE, repeated=LONG_PHRASE)
    signed = submit(client, "/login/first/pin", pin="2580", repeated="2580")

    assert "/login/first" in login  # the link for a first sign-in
    assert checked.headers["location"] == "/login/first/password"
    assert changed.headers["location"] == "/login/first/pin"
    assert signed.status_code == 303 and signed.headers["location"] == "/"
    assert client.get("/").status_code == 200  # signed in
    assert admin.phrase == LONG_PHRASE
    with connected.state.session_factory() as session:
        assert auth.people_with_pin(session)[0].user_id == admin.user_id
        assert accounts.role_codes_for(session, admin.user_id) == ["admin"]


def test_a_wrong_password_is_refused_and_not_shown_back(
    connected: FastAPI, admin: FakeLogin
) -> None:
    client = TestClient(connected, follow_redirects=False)

    refused = submit(client, "/login/first", username="admin.tst", password=BAD_PHRASE)

    assert refused.status_code == 422 and "username or password is not right" in refused.text
    assert BAD_PHRASE not in refused.text and 'value="admin.tst"' in refused.text


def test_no_internet_is_explained(connected: FastAPI, relay: FakeRelay, admin: FakeLogin) -> None:
    relay.offline = True

    refused = submit(TestClient(connected), "/login/first", username="admin.tst",
                     password=PERSON_PHRASE)  # fmt: skip

    assert refused.status_code == 422 and "needs the internet" in refused.text


def test_the_pin_step_cannot_be_reached_without_the_password_steps(
    connected: FastAPI, admin: FakeLogin
) -> None:
    client = TestClient(connected, follow_redirects=False)

    straight = client.get("/login/first/pin")
    submit(client, "/login/first", username="admin.tst", password=PERSON_PHRASE)
    skipping = client.get("/login/first/pin")

    assert straight.headers["location"] == "/login/first"
    assert skipping.headers["location"] == "/login/first/password"  # temporary password first


def test_an_easy_pin_or_two_different_pins_are_refused(
    connected: FastAPI, relay: FakeRelay
) -> None:
    relay.add_login("admin.tst", first_admin=True)
    client = TestClient(connected, follow_redirects=False)
    submit(client, "/login/first", username="admin.tst", password=PERSON_PHRASE)

    easy = submit(client, "/login/first/pin", pin="1234", repeated="1234")
    different = submit(client, "/login/first/pin", pin="2580", repeated="2581")

    assert easy.status_code == 422 and different.status_code == 422
    assert "not the same" in different.text


def test_an_offline_install_has_no_password_sign_in(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    client = TestClient(app, follow_redirects=False)

    first = client.get("/login/first")

    assert first.headers["location"] == "/login"
    assert "/login/first" not in client.get("/login").text


def test_a_connected_computer_does_not_offer_or_allow_the_local_administrator_setup(
    connected: FastAPI,
) -> None:
    """There, people come from the hospital's records: the first administrator is made on
    the relay and signs in with a password."""
    client = TestClient(connected, follow_redirects=False)
    page = client.get("/login").text
    form_page = client.get("/login/first").text  # this session's token, from a page with a form

    response = client.post("/login/setup", data={"csrf_token": token(form_page), "full_name": "X",
                           "username": "x", "pin": "1111", "pin_again": "1111"})  # fmt: skip

    assert "Set up the first administrator" not in page
    assert response.status_code == 303
    with connected.state.session_factory() as session:
        assert not auth.has_users(session)
