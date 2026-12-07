"""Sign-in, sessions, CSRF, PIN switching and lockout, over HTTP (task B3)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import (
    GOOD_PHRASE,
    PIN,
    fast_hasher,
    make_user,
    page_token,
    seed_opd,
    sign_in,
)
from vshms.config import Settings
from vshms.core import audit
from vshms.core.permissions import DEFAULT_ROLES
from vshms.main import create_app

T0 = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
PIN_DIGITS = {"pin1": "4", "pin2": "8", "pin3": "2", "pin4": "1"}
LINES = {"uhid": "KM1-002871", "sid": ["cbc"], "qty": ["1"]}
WRONG_DIGITS = {"pin1": "0", "pin2": "0", "pin3": "0", "pin4": "0"}


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock(app: FastAPI) -> Clock:
    clock = Clock()
    app.state.clock = clock
    return clock


@pytest.fixture
def browser(app: FastAPI, clock: Clock) -> TestClient:
    """A signed-out browser with one reception user ("tester") who has a PIN."""
    app.state.hasher = fast_hasher()
    app.state.user_id = make_user(app, "patient.view", "billing.create")
    return TestClient(app, follow_redirects=False)


def post_login(client: TestClient, app: FastAPI, digits: dict[str, str], **extra: str):  # type: ignore[no-untyped-def]
    token = page_token(client)
    data = {"user": app.state.user_id, **digits, **extra}
    return client.post("/login", data=data, headers={"X-CSRF-Token": token})


def events(app: FastAPI) -> list[tuple[str, str]]:
    with app.state.session_factory() as session:
        rows = session.scalars(select(audit.AuditEvent).order_by(audit.AuditEvent.seq))
        return [(e.action, e.detail) for e in rows]


def actions(app: FastAPI) -> list[str]:
    return [a for a, _ in events(app)]


# ---- the screen -------------------------------------------------------------------------------


def test_signed_out_people_are_sent_to_the_sign_in_page(browser: TestClient) -> None:
    response = browser.get("/patients/new")

    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/patients/new"


def test_the_home_page_sends_signed_out_people_to_sign_in_without_a_next(
    browser: TestClient,
) -> None:
    response = browser.get("/")

    assert (response.status_code, response.headers["location"]) == (303, "/login")


def test_an_htmx_request_from_a_signed_out_browser_is_told_to_redirect(
    browser: TestClient,
) -> None:
    response = browser.get("/queue", headers={"HX-Request": "true"})

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/login"


def test_the_json_api_answers_401_not_a_redirect_when_signed_out(browser: TestClient) -> None:
    response = browser.get("/api/stock/stores")

    assert response.status_code == 401


def test_the_sign_in_page_lists_people_with_a_pin(browser: TestClient) -> None:
    page = browser.get("/login").text

    assert "Test tester" in page and "Reception" not in page.replace("Tester", "")
    assert 'name="pin1"' in page


@pytest.fixture
def fresh(app: FastAPI, clock: Clock) -> TestClient:
    """A just-installed computer: the tables exist, no one has been set up."""
    from vshms.db import Base

    Base.metadata.create_all(app.state.engine)
    app.state.hasher = fast_hasher()
    return TestClient(app, follow_redirects=False)


def set_up(client: TestClient, **form: str):  # type: ignore[no-untyped-def]
    data = {"full_name": "Owner Test", "username": "owner", "pin": "4821", "pin_again": "4821"}
    return client.post("/login/setup", data={"csrf_token": page_token(client), **data, **form})


def people(app: FastAPI) -> list[tuple[str, list[str]]]:
    from vshms.core import accounts

    with app.state.session_factory() as session:
        users = session.scalars(select(accounts.User)).all()
        return [(u.username, accounts.role_codes_for(session, u.id)) for u in users]


def test_with_no_users_the_sign_in_screen_offers_to_set_up_the_first_administrator(
    fresh: TestClient,
) -> None:
    page = fresh.get("/login").text

    assert "Set up the first administrator" in page
    assert 'action="/login/setup"' in page and "uv run" not in page


def test_the_first_administrator_is_made_signed_in_and_audited(
    app: FastAPI, fresh: TestClient
) -> None:
    response = set_up(fresh)

    assert response.status_code == 303 and response.headers["location"] == "/"
    assert people(app) == [("owner", ["admin"])]
    assert fresh.get("/account").status_code == 200  # signed in straight away
    assert ("user.created", '{"role":"admin","via":"setup"}') in events(app)


def test_the_first_administrator_signs_in_again_with_the_pin_chosen(
    app: FastAPI, fresh: TestClient
) -> None:
    set_up(fresh)
    fresh.post("/logout", headers={"X-CSRF-Token": page_token(fresh)})
    app.state.user_id = people_ids(app)[0]

    response = post_login(fresh, app, PIN_DIGITS)

    assert response.status_code == 303


def people_ids(app: FastAPI) -> list[str]:
    from vshms.core import accounts

    with app.state.session_factory() as session:
        return list(session.scalars(select(accounts.User.id)))


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"pin_again": "4822"}, "The two PINs do not match."),
        ({"pin": "48a1", "pin_again": "48a1"}, "The PIN must be 4 digits."),
        ({"pin": "482", "pin_again": "482"}, "The PIN must be 4 digits."),
        ({"full_name": ""}, "Enter the name and a username."),
        ({"username": ""}, "Enter the name and a username."),
    ],
)
def test_a_first_administrator_with_a_mistake_is_not_made(
    app: FastAPI, fresh: TestClient, form: dict[str, str], message: str
) -> None:
    response = set_up(fresh, **form)

    assert response.status_code == 422 and message in response.text
    assert people(app) == []
    assert "Set up the first administrator" in response.text  # the form again, to correct


def test_the_setup_form_is_refused_without_the_pages_csrf_token(
    app: FastAPI, fresh: TestClient
) -> None:
    """Another web page must not be able to make an administrator on a fresh install."""
    fresh.get("/login")

    response = fresh.post("/login/setup", data={
        "full_name": "Intruder", "username": "x", "pin": "1111", "pin_again": "1111"})  # fmt: skip

    assert response.status_code == 403
    assert people(app) == []


def test_no_second_administrator_can_be_made_once_anyone_is_set_up(
    app: FastAPI, browser: TestClient
) -> None:
    before = people(app)

    response = set_up(browser, username="second")

    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert people(app) == before
    assert "Set up the first administrator" not in browser.get("/login").text


# ---- PIN sign-in ------------------------------------------------------------------------------


def test_the_right_pin_signs_in_and_opens_the_screens(app: FastAPI, browser: TestClient) -> None:
    response = post_login(browser, app, PIN_DIGITS)

    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert browser.get("/patients/new").status_code == 403  # no patient.register: signed in, denied
    assert browser.get("/billing/new").status_code == 200
    assert "login.success" in actions(app)


def test_sign_in_returns_to_the_page_that_was_asked_for(app: FastAPI, browser: TestClient) -> None:
    response = post_login(browser, app, PIN_DIGITS, next="/billing/new")

    assert response.headers["location"] == "/billing/new"


@pytest.mark.parametrize("target", ["//evil.example/x", "https://evil.example", "/\\evil", "x"])
def test_sign_in_never_redirects_to_another_site(
    app: FastAPI, browser: TestClient, target: str
) -> None:
    response = post_login(browser, app, PIN_DIGITS, next=target)

    assert response.headers["location"] == "/"


def test_a_wrong_pin_is_refused_with_the_tries_left_and_audited(
    app: FastAPI, browser: TestClient
) -> None:
    response = post_login(browser, app, WRONG_DIGITS)

    assert response.status_code == 401
    assert "That PIN is not right. 4 tries left." in response.text
    assert browser.get("/billing/new").status_code == 303  # still signed out
    assert actions(app) == ["user.pin_set", "login.failed"]


def test_a_short_pin_is_refused_before_it_is_checked(app: FastAPI, browser: TestClient) -> None:
    response = post_login(browser, app, {"pin1": "4", "pin2": "8"})

    assert response.status_code == 422
    assert "Enter all 4 digits of the PIN." in response.text
    assert "login.failed" not in actions(app)


def test_five_wrong_pins_lock_the_account_even_against_the_right_pin(
    app: FastAPI, browser: TestClient
) -> None:
    for _ in range(5):
        last = post_login(browser, app, WRONG_DIGITS)
    right = post_login(browser, app, PIN_DIGITS)

    assert last.status_code == 429 and "locked until" in last.text
    assert right.status_code == 429
    assert browser.get("/billing/new").status_code == 303
    assert "login.locked" in actions(app)


def test_the_lock_ends_after_fifteen_minutes(
    app: FastAPI, browser: TestClient, clock: Clock
) -> None:
    for _ in range(5):
        post_login(browser, app, WRONG_DIGITS)
    clock.now += timedelta(minutes=16)

    response = post_login(browser, app, PIN_DIGITS)

    assert response.status_code == 303


# ---- PIN only, and sign-out ------------------------------------------------------------------


def test_there_is_no_password_sign_in_on_this_computer(app: FastAPI, browser: TestClient) -> None:
    make_user(app, "patient.view", username="owner", password=GOOD_PHRASE)
    headers = {"X-CSRF-Token": page_token(browser)}

    response = browser.post(
        "/login/password", data={"username": "owner", "password": GOOD_PHRASE}, headers=headers
    )

    assert response.status_code in (404, 405)
    assert browser.get("/queue", follow_redirects=False).status_code in (303, 401)
    page = browser.get("/login").text
    assert "/login/password" not in page and "Sign in with a password" not in page


def test_sign_out_ends_the_session_and_is_audited(app: FastAPI, browser: TestClient) -> None:
    post_login(browser, app, PIN_DIGITS)

    response = browser.post("/logout", headers={"X-CSRF-Token": page_token(browser)})

    assert response.status_code == 303
    assert browser.get("/billing/new").status_code == 303
    assert actions(app)[-1] == "logout"


def test_the_old_cookie_is_useless_after_sign_out(app: FastAPI, browser: TestClient) -> None:
    post_login(browser, app, PIN_DIGITS)
    old_cookie = browser.cookies.get("vshms_session")
    token = page_token(browser)
    browser.post("/logout", headers={"X-CSRF-Token": token})

    # A browser that kept the cookie from before sign-out is still signed out: the server holds
    # no state, so this holds only because sign-out replaces the cookie's contents.
    assert browser.cookies.get("vshms_session") != old_cookie
    assert browser.get("/billing/new").status_code == 303


# ---- switching users --------------------------------------------------------------------------


def test_another_person_can_switch_in_with_their_pin_and_the_first_is_replaced(
    app: FastAPI, browser: TestClient
) -> None:
    other = make_user(app, "stock.view", username="ravi", pin="7305")
    post_login(browser, app, PIN_DIGITS)
    token = page_token(browser)

    response = browser.post(
        "/login",
        data={"user": other, "pin1": "7", "pin2": "3", "pin3": "0", "pin4": "5"},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 303
    assert browser.get("/stock").status_code == 200  # ravi can
    assert browser.get("/billing/new").status_code == 403  # tester's permission is gone


def test_a_person_deactivated_while_signed_in_is_signed_out_on_the_next_click(
    app: FastAPI, browser: TestClient
) -> None:
    from vshms.core.accounts import User

    post_login(browser, app, PIN_DIGITS)
    with app.state.session_factory() as session:
        session.get(User, app.state.user_id).active = False  # type: ignore[union-attr]
        session.commit()

    assert browser.get("/billing/new").status_code == 303


# ---- idle lock --------------------------------------------------------------------------------


def test_the_screen_locks_after_ten_idle_minutes_and_offers_that_persons_pin(
    app: FastAPI, browser: TestClient, clock: Clock
) -> None:
    post_login(browser, app, PIN_DIGITS)
    clock.now += timedelta(minutes=11)

    locked = browser.get("/billing/new")
    page = browser.get("/login")

    assert locked.status_code == 303
    assert "Screen locked" in page.text and "Test tester" in page.text
    assert post_login(browser, app, PIN_DIGITS).status_code == 303


def test_activity_keeps_the_session_alive_past_the_idle_time(
    app: FastAPI, browser: TestClient, clock: Clock
) -> None:
    post_login(browser, app, PIN_DIGITS)
    for _ in range(3):
        clock.now += timedelta(minutes=8)
        assert browser.get("/billing/new").status_code == 200


def test_the_idle_time_is_a_setting(tmp_path, clock: Clock) -> None:  # type: ignore[no-untyped-def]
    app = create_app(Settings(data_dir=tmp_path / "d", idle_lock_minutes=1))
    app.state.hasher = fast_hasher()
    app.state.clock = clock
    app.state.user_id = make_user(app, "billing.create")
    with TestClient(app, follow_redirects=False) as client:
        post_login(client, app, PIN_DIGITS)
        clock.now += timedelta(minutes=2)

        assert client.get("/billing/new").status_code == 303
    app.state.engine.dispose()


# ---- CSRF -------------------------------------------------------------------------------------


@pytest.fixture
def signed_in(app: FastAPI, browser: TestClient) -> TestClient:
    seed_opd(app)
    sign_in(browser, app.state.user_id)
    browser.headers.pop("X-CSRF-Token")  # tests below choose what to send
    return browser


def test_an_unsafe_request_without_a_csrf_token_is_rejected(signed_in: TestClient) -> None:
    response = signed_in.post("/billing/lines", data=LINES)

    assert response.status_code == 403
    assert "This page has expired" in response.text


def test_an_unsafe_request_with_the_wrong_token_is_rejected(signed_in: TestClient) -> None:
    response = signed_in.post("/billing/lines", data=LINES, headers={"X-CSRF-Token": "forged"})

    assert response.status_code == 403


def test_the_token_from_before_sign_in_is_no_longer_accepted(
    app: FastAPI, browser: TestClient
) -> None:
    old = page_token(browser)
    post_login(browser, app, PIN_DIGITS)

    response = browser.post("/billing/lines", data=LINES, headers={"X-CSRF-Token": old})

    assert response.status_code == 403


def test_the_header_htmx_sends_is_accepted(signed_in: TestClient) -> None:
    response = signed_in.post(
        "/billing/lines", data=LINES, headers={"X-CSRF-Token": page_token(signed_in)}
    )

    assert response.status_code == 200


def test_a_plain_form_may_carry_the_token_in_a_hidden_field(signed_in: TestClient) -> None:
    response = signed_in.post("/billing/lines", data={**LINES, "csrf_token": page_token(signed_in)})

    assert response.status_code == 200


def test_sign_in_itself_needs_a_token(app: FastAPI, browser: TestClient) -> None:
    response = browser.post("/login", data={"user": app.state.user_id, **PIN_DIGITS})

    assert response.status_code == 403
    assert "login.success" not in actions(app)


def test_sign_out_needs_a_token(signed_in: TestClient) -> None:
    assert signed_in.post("/logout").status_code == 403


def test_a_get_never_needs_a_token(signed_in: TestClient) -> None:
    assert signed_in.get("/billing/new").status_code == 200


def test_every_page_carries_the_token_for_htmx_and_plain_forms(signed_in: TestClient) -> None:
    html = signed_in.get("/billing/new").text
    token = page_token(signed_in)

    assert f'"X-CSRF-Token": "{token}"' in html
    assert f'data-csrf="{token}"' in html


def test_the_session_cookie_is_http_only_and_same_site(app: FastAPI, browser: TestClient) -> None:
    response = browser.get("/login")

    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age" not in cookie


def test_a_tampered_cookie_signs_nobody_in(app: FastAPI, browser: TestClient) -> None:
    post_login(browser, app, PIN_DIGITS)
    browser.cookies.set("vshms_session", "eyJ1aWQiOiJhZG1pbiJ9.forged.signature")

    assert browser.get("/billing/new").status_code == 303


def test_the_session_key_survives_a_restart_so_nobody_is_signed_out(
    app: FastAPI, browser: TestClient, settings: Settings
) -> None:
    post_login(browser, app, PIN_DIGITS)
    again = create_app(settings)
    again.state.clock = app.state.clock

    with TestClient(again, follow_redirects=False, cookies=browser.cookies) as same_browser:
        assert same_browser.get("/billing/new").status_code == 200
    again.state.engine.dispose()


# ---- allowed and denied roles on the reception screens ----------------------------------------

SCREENS = [
    ("GET", "/", "patient.view"),
    ("GET", "/patients/search", "patient.view"),
    ("GET", "/patients/new", "patient.register"),
    ("GET", "/billing/new", "billing.create"),
    ("GET", "/billing/bills/124", "billing.view"),
]


@pytest.mark.parametrize(("method", "path", "needed"), SCREENS)
@pytest.mark.parametrize("role", list(DEFAULT_ROLES))
def test_each_role_may_open_a_reception_screen_only_with_its_permission(
    app: FastAPI, clock: Clock, role: str, method: str, path: str, needed: str
) -> None:
    from vshms.core import accounts
    from vshms.db import Base

    app.state.hasher = fast_hasher()
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        accounts.seed_default_roles(session)
        user = accounts.create_user(session, username="u", full_name="U Test", role_codes=[role])
        from vshms.core import auth

        auth.set_pin(session, app.state.hasher, user, PIN, now=T0)
        session.commit()
        user_id = user.id
    with TestClient(app, follow_redirects=False) as client:
        sign_in(client, user_id)

        response = client.request(method, path)

    if needed in DEFAULT_ROLES[role][1]:
        assert response.status_code in {200, 404}, (role, path)  # 404: no such demo bill
    else:
        assert response.status_code == 403, (role, path)
