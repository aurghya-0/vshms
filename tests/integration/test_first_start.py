"""The first-start screen: the run script's .env questions, answered in the browser (synthetic)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import fast_hasher
from vshms.config import Settings
from vshms.db import Base
from vshms.main import create_app
from vshms.ui import first_start

THIS_COMPUTER = ("127.0.0.1", 50123)
ANOTHER_PC = ("192.168.1.20", 50123)


@pytest.fixture
def env_path(tmp_path: Path) -> Path:
    return tmp_path / "install" / ".env"


@pytest.fixture
def fresh(settings: Settings, env_path: Path) -> Iterator[FastAPI]:
    """An app started with no .env yet, as the run script or the desktop program would."""
    env_path.parent.mkdir()
    app = create_app(settings, first_start_env=env_path)
    app.state.hasher = fast_hasher()
    Base.metadata.create_all(app.state.engine)
    yield app
    app.state.engine.dispose()


def local(app: FastAPI) -> TestClient:
    return TestClient(app, client=THIS_COMPUTER, follow_redirects=False)


def token(page: str) -> str:
    found = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert found is not None
    return found.group(1)


def answer(client: TestClient, **answers: str):  # type: ignore[no-untyped-def]
    page = client.get("/first-start").text
    return client.post("/first-start", data={"csrf_token": token(page), **answers})


def test_every_page_goes_to_the_questions_until_they_are_answered(fresh: FastAPI) -> None:
    client = local(fresh)

    home = client.get("/", follow_redirects=False)
    login = client.get("/login", follow_redirects=False)
    page = client.get("/first-start")

    assert home.status_code == 303 and home.headers["location"] == "/first-start"
    assert login.headers["location"] == "/first-start"
    assert page.status_code == 200 and "Set up this computer" in page.text
    assert 'name="device_code" value="1"' in page.text  # the run script's defaults
    assert client.get("/health").status_code == 200
    assert client.get("/static/css/app.css").status_code == 200


def test_saving_writes_the_settings_file_with_the_answers(fresh: FastAPI, env_path: Path) -> None:
    client = local(fresh)

    done = answer(
        client, action="save", hospital_name="Asha Nursing Home", hospital_phone="033 0000 0000",
        device_code="R2", default_language="bn", idle_lock_minutes="15",
    )  # fmt: skip

    assert done.status_code == 200 and "Settings saved" in done.text
    assert "start it again" in done.text
    saved = Settings(_env_file=env_path)  # type: ignore[call-arg]
    assert (saved.hospital_name, saved.hospital_phone) == ("Asha Nursing Home", "033 0000 0000")
    assert (saved.device_code, saved.default_language, saved.idle_lock_minutes) == ("R2", "bn", 15)
    assert saved.cloud_url == "" and "VSHMS_CLOUD_URL" not in env_path.read_text("utf-8")
    assert client.get("/login", follow_redirects=False).status_code == 200  # asked once only


def test_cloud_details_are_saved_only_when_chosen(fresh: FastAPI, env_path: Path) -> None:
    answer(
        local(fresh), action="save", cloud="yes",
        cloud_url="https://relay.example.workers.dev", hospital_code="KMH",
    )  # fmt: skip

    saved = Settings(_env_file=env_path)  # type: ignore[call-arg]
    assert (saved.cloud_url, saved.hospital_code) == ("https://relay.example.workers.dev", "KMH")


def test_the_computer_code_hint_gives_the_length_the_setting_accepts(
    fresh: FastAPI, env_path: Path
) -> None:
    """The setting takes 1 to 3 letters or digits; the screen once said 1 to 4, so a four-letter
    code that the hint allowed was then refused."""
    form = local(fresh).get("/first-start").text

    page = answer(local(fresh), action="save", hospital_name="Asha Nursing Home",
                  device_code="ABCD")  # fmt: skip

    assert "1 to 3 letters or digits" in form and "1 to 4" not in form
    assert 'name="device_code"' in form and 'maxlength="3"' in form
    assert page.status_code == 422 and "Use 1 to 3 letters or digits" in page.text
    assert not env_path.exists()


def test_a_refused_answer_shows_why_and_keeps_what_was_typed(
    fresh: FastAPI, env_path: Path
) -> None:
    page = answer(
        local(fresh), action="save", hospital_name="Asha Nursing Home", device_code="KM-01",
        cloud="yes", cloud_url="http://plain.example",
    )  # fmt: skip

    assert page.status_code == 422
    assert "Use 1 to 3 letters or digits" in page.text
    assert "must start with https://" in page.text
    assert 'value="Asha Nursing Home"' in page.text and 'value="KM-01"' in page.text
    assert not env_path.exists()


def test_skipping_writes_nothing_and_opens_the_app(fresh: FastAPI, env_path: Path) -> None:
    client = local(fresh)

    skipped = answer(client, action="skip")

    assert skipped.status_code == 303 and skipped.headers["location"] == "/"
    assert not env_path.exists()
    assert client.get("/login", follow_redirects=False).status_code == 200


def test_another_pc_on_the_network_is_never_sent_to_the_questions(
    fresh: FastAPI, env_path: Path
) -> None:
    remote = TestClient(fresh, client=ANOTHER_PC)

    login = remote.get("/login", follow_redirects=False)
    page = remote.get("/first-start", follow_redirects=False)
    posted = remote.post("/first-start", data={"action": "save", "device_code": "X"})

    assert login.status_code == 200
    assert page.status_code == 303 and page.headers["location"] == "/"
    assert posted.status_code in (303, 403) and not env_path.exists()


def test_a_post_without_this_sessions_token_is_refused(fresh: FastAPI, env_path: Path) -> None:
    """A web page open in the same browser cannot write this computer's settings."""
    forged = local(fresh).post(
        "/first-start", data={"action": "save", "cloud": "yes",
                              "cloud_url": "https://attacker.example", "hospital_code": "X"},
    )  # fmt: skip

    assert forged.status_code == 403
    assert not env_path.exists()


def test_an_existing_settings_file_is_never_replaced(fresh: FastAPI, env_path: Path) -> None:
    client = local(fresh)
    page = client.get("/first-start").text
    env_path.write_text('VSHMS_HOSPITAL_NAME="Written by hand"\n', "utf-8")

    after = client.post("/first-start", data={"csrf_token": token(page), "action": "save"})

    assert after.status_code == 303
    assert env_path.read_text("utf-8") == 'VSHMS_HOSPITAL_NAME="Written by hand"\n'


def test_the_questions_are_asked_only_when_the_app_reads_its_own_settings(
    tmp_path: Path,
) -> None:
    (tmp_path / "with").mkdir()
    (tmp_path / "with" / ".env").write_text("", "utf-8")

    missing = first_start.env_to_ask(tmp_path, {})
    present = first_start.env_to_ask(tmp_path / "with", {})
    from_environment = first_start.env_to_ask(tmp_path, {"VSHMS_DATA_DIR": "D:/vshms"})

    assert missing == tmp_path / ".env"
    assert present is None and from_environment is None


def test_an_app_given_its_settings_never_asks(app: FastAPI) -> None:
    """Tests and other callers that pass settings in are not sent to the questions."""
    Base.metadata.create_all(app.state.engine)

    login = local(app).get("/login", follow_redirects=False)

    assert login.status_code == 200


def test_after_a_refused_save_the_cursor_goes_to_the_answer_to_fix(fresh: FastAPI) -> None:
    page = answer(local(fresh), action="save", device_code="KM-01", idle_lock_minutes="0").text

    assert (
        'name="device_code" value="KM-01" maxlength="3" autocomplete="off" aria-invalid="true"'
        in page
    )
    assert (
        page.count("autofocus") == 1 and 'aria-describedby="device_code-problem" autofocus' in page
    )


def test_a_pharmacy_only_install_can_be_chosen_on_the_screen(
    fresh: FastAPI, env_path: Path
) -> None:
    client = local(fresh)
    page = client.get("/first-start").text

    done = answer(client, action="save", edition="pharmacy", hospital_name="Asha Medical Hall")

    assert 'name="edition" value="pharmacy"' in page and "Pharmacy and stock only" in page
    assert done.status_code == 200
    assert Settings(_env_file=env_path).edition == "pharmacy"  # type: ignore[call-arg]


def test_an_unknown_use_is_refused_on_the_screen(fresh: FastAPI, env_path: Path) -> None:
    refused = answer(local(fresh), action="save", edition="clinic")

    assert "Choose whole hospital or pharmacy" in refused.text and not env_path.exists()
