"""The "Connect this computer" screen of an online install (docs/SYNC.md, part 3), with the
fake relay standing in for the cloud. Synthetic data only."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fake_relay import HOSPITAL_PHRASE, FakeRelay
from tests.helpers import BAD_PHRASE, fast_hasher
from vshms.config import Settings
from vshms.db import Base
from vshms.main import create_app
from vshms.sync import device


def online_settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", debug=True, site_code="KM", device_code="1",
                    cloud_url=FakeRelay().url, hospital_code="TST")  # fmt: skip


def start(settings: Settings, relay: FakeRelay) -> FastAPI:
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.relay_transport = relay.transport()
    Base.metadata.create_all(app.state.engine)
    return app


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay(sites={"A": "Test Branch A", "B": "Test Branch B"})


@pytest.fixture
def online(tmp_path: Path, relay: FakeRelay) -> Iterator[FastAPI]:
    app = start(online_settings(tmp_path), relay)
    yield app
    app.state.engine.dispose()


def token(page: str) -> str:
    found = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert found is not None
    return found.group(1)


def post(client: TestClient, **form: str):  # type: ignore[no-untyped-def]
    page = client.get("/connect").text
    data = {"hospital": "TST", "password": HOSPITAL_PHRASE, "label": "Test reception PC"} | form
    return client.post("/connect", data={"csrf_token": token(page), **data})


def test_an_online_install_sends_every_page_to_connect_until_it_is_connected(
    online: FastAPI,
) -> None:
    client = TestClient(online, follow_redirects=False)

    home = client.get("/")
    login = client.get("/login")
    page = client.get("/connect")

    assert home.status_code == 303 and home.headers["location"] == "/connect"
    assert login.headers["location"] == "/connect"
    assert page.status_code == 200 and "Connect this computer" in page.text
    assert 'value="TST"' in page.text  # the hospital code from .env, ready to use
    assert client.get("/health").status_code == 200


def test_connecting_uses_the_relays_codes_at_once(online: FastAPI, relay: FakeRelay) -> None:
    client = TestClient(online, follow_redirects=False)

    asked = post(client)
    done = post(client, site="B")

    assert "Choose the one this computer is in" in asked.text and 'value="B"' in asked.text
    assert done.status_code == 303 and done.headers["location"] == "/connect"
    assert (online.state.settings.site_code, online.state.settings.device_code) == ("B", "1")
    assert online.state.hlc.device == "1"
    connected = client.get("/connect").text
    assert "This computer is connected" in connected and "Test Branch B (B)" in connected
    assert client.get("/login").status_code == 200  # no longer sent to /connect


def test_a_restarted_app_remembers_it_is_connected(
    tmp_path: Path, online: FastAPI, relay: FakeRelay
) -> None:
    post(TestClient(online, follow_redirects=False), site="A")
    online.state.engine.dispose()

    again = start(online_settings(tmp_path), relay)

    assert again.state.enrolled is True
    assert (again.state.settings.site_code, again.state.settings.device_code) == ("A", "1")
    again.state.engine.dispose()


def test_a_wrong_password_is_explained_and_never_shown_back(online: FastAPI) -> None:
    client = TestClient(online, follow_redirects=False)

    refused = post(client, password=BAD_PHRASE, site="A")

    assert refused.status_code == 422
    assert "hospital code or hospital password is not right" in refused.text
    assert BAD_PHRASE not in refused.text
    assert 'value="Test reception PC"' in refused.text  # the other answers are kept
    with online.state.session_factory() as session:
        assert device.current(session) is None


def test_no_internet_is_explained(online: FastAPI, relay: FakeRelay) -> None:
    relay.offline = True

    refused = post(TestClient(online, follow_redirects=False), site="A")

    assert refused.status_code == 422 and "could not be reached" in refused.text


def test_connecting_needs_the_form_token(online: FastAPI, relay: FakeRelay) -> None:
    client = TestClient(online, follow_redirects=False)
    client.get("/connect")

    forged = client.post("/connect", data={"hospital": "TST", "password": HOSPITAL_PHRASE,
                                           "label": "Test PC", "site": "A"})  # fmt: skip

    assert forged.status_code in {400, 403} and relay.devices == []


def test_an_offline_install_never_shows_the_connect_screen(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    client = TestClient(app, follow_redirects=False)

    page = client.get("/connect")
    home = client.get("/login")

    assert page.status_code == 303 and page.headers["location"] == "/"
    assert home.status_code == 200
