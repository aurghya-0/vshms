"""A person's language setting switches the shell and the login screen (task B5)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import PIN, fast_hasher, make_user, page_token, sign_in
from vshms.config import Settings
from vshms.core import accounts
from vshms.main import create_app

SHELL_EN = "Sign out"
SHELL_HI = "साइन आउट"


@pytest.fixture
def two_people(app: FastAPI) -> tuple[str, str]:
    app.state.hasher = fast_hasher()
    return (
        make_user(app, "patient.view", username="asha"),
        make_user(app, "patient.view", username="bimal", pin="7305"),
    )


def user_language(app: FastAPI, user_id: str) -> str:
    with app.state.session_factory() as session:
        return session.get(accounts.User, user_id).language  # type: ignore[union-attr]


def test_the_shell_is_in_english_until_a_person_chooses_otherwise(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])
        page = client.get("/").text

    assert SHELL_EN in page and SHELL_HI not in page
    assert '<html lang="en">' in page


def test_switching_to_hindi_translates_the_shell_and_is_remembered(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])

        response = client.post("/account/language", data={"lang": "hi", "next": "/"})
        page = client.get("/").text

    assert response.status_code == 303 and response.headers["location"] == "/"
    assert SHELL_HI in page and SHELL_EN not in page
    assert "मरीज़ पंजीकृत करें" in page and '<html lang="hi">' in page
    assert user_language(app, two_people[0]) == "hi"


@pytest.mark.parametrize(
    ("code", "signed_out"),
    [("bn", "সাইন আউট"), ("mr", "साइन आउट")],
)
def test_switching_to_bengali_or_marathi_translates_the_shell(
    app: FastAPI, two_people: tuple[str, str], code: str, signed_out: str
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])

        client.post("/account/language", data={"lang": code, "next": "/"})
        page = client.get("/").text

    assert signed_out in page and SHELL_EN not in page
    assert f'<html lang="{code}">' in page
    assert user_language(app, two_people[0]) == code


def test_one_persons_language_does_not_change_anothers(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    asha, bimal = two_people
    with TestClient(app, follow_redirects=False) as first:
        sign_in(first, asha)
        first.post("/account/language", data={"lang": "hi"})
    with TestClient(app, follow_redirects=False) as second:
        sign_in(second, bimal, pin="7305")
        page = second.get("/").text

    assert SHELL_EN in page and SHELL_HI not in page


def test_the_language_follows_the_person_to_a_new_session(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])
        client.post("/account/language", data={"lang": "hi"})
        client.post("/logout")
        sign_in(client, two_people[0])

        assert SHELL_HI in client.get("/").text


def test_an_unknown_language_changes_nothing(app: FastAPI, two_people: tuple[str, str]) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])

        client.post("/account/language", data={"lang": "klingon"})

    assert user_language(app, two_people[0]) == ""


def test_the_language_switch_will_not_redirect_to_another_site(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, two_people[0])

        response = client.post("/account/language", data={"lang": "hi", "next": "//evil.example"})

    assert response.headers["location"] == "/"


def test_the_language_switch_needs_sign_in_and_a_csrf_token(
    app: FastAPI, two_people: tuple[str, str]
) -> None:
    with TestClient(app, follow_redirects=False) as client:
        signed_out = client.post(
            "/account/language", data={"lang": "hi"}, headers={"X-CSRF-Token": page_token(client)}
        )
        sign_in(client, two_people[0])
        client.headers.pop("X-CSRF-Token")
        no_token = client.post("/account/language", data={"lang": "hi"})

    assert signed_out.status_code == 303 and signed_out.headers["location"] == "/login"
    assert no_token.status_code == 403
    assert user_language(app, two_people[0]) == ""


def test_the_login_screen_uses_the_hospital_default_language(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(Settings(data_dir=tmp_path / "d", default_language="hi"))
    app.state.hasher = fast_hasher()
    user_id = make_user(app, "patient.view")
    with TestClient(app, follow_redirects=False) as client:
        page = client.get("/login").text
        token = page_token(client)
        wrong = client.post(
            "/login",
            data={"user": user_id, "pin1": "0", "pin2": "0", "pin3": "0", "pin4": "0"},
            headers={"X-CSRF-Token": token},
        )
        short = client.post(
            "/login", data={"user": user_id, "pin1": "1"}, headers={"X-CSRF-Token": token}
        )
    app.state.engine.dispose()

    assert "यह कंप्यूटर कौन इस्तेमाल कर रहा है?" in page and '<html lang="hi">' in page
    assert "यह पिन सही नहीं है। 4 प्रयास बाकी हैं।" in wrong.text
    assert "पिन के सभी 4 अंक डालें।" in short.text


def test_the_screen_lock_message_names_the_person_in_hindi(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from datetime import timedelta

    app = create_app(Settings(data_dir=tmp_path / "d", default_language="hi"))
    app.state.hasher = fast_hasher()
    user_id = make_user(app, "patient.view")
    now = app.state.clock() if hasattr(app.state, "clock") else None
    assert now is None
    from datetime import UTC, datetime

    clock = {"now": datetime(2026, 12, 4, 10, 30, tzinfo=UTC)}
    app.state.clock = lambda: clock["now"]
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, user_id, PIN)
        clock["now"] += timedelta(minutes=11)
        client.get("/")  # notices the idle time and locks
        page = client.get("/login").text
    app.state.engine.dispose()

    assert "स्क्रीन लॉक है" in page and "का पिन डालें, या किसी और को चुनें।" in page
    assert "Test tester" in page
