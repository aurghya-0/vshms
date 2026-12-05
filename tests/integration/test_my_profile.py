"""Each person's own profile: details, what they can do, language and PIN (synthetic data)."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import PIN, signed_in_client
from vshms.core import accounts, auth
from vshms.core.accounts import User
from vshms.core.audit import AuditEvent


def pin_change(current: str = PIN, new: str = "5937", again: str = "") -> dict[str, str]:
    return {"current": current, "new": new, "again": again or new}


def test_my_profile_shows_who_i_am_and_what_i_can_do(app: FastAPI) -> None:
    with signed_in_client(app, "nursing.chart", "ipd.view") as client:
        shown = client.get("/account").text
        rail = client.get("/").text

    assert "Test tester" in shown and "tester" in shown
    assert "Chart vitals, intake and output" in shown  # the permission's description
    assert "Refund or cancel a bill" not in shown
    assert 'href="/account"' in rail and 'href="/login"' in rail  # profile, and switch user


def test_signing_out_people_cannot_see_a_profile(app: FastAPI) -> None:
    with TestClient(app) as anonymous:
        response = anonymous.get("/account", follow_redirects=False)

    assert response.status_code in (302, 303, 401)


def test_i_change_my_own_pin(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        shown = client.post("/account/pin", data=pin_change(), follow_redirects=True).text

    assert "Your PIN is changed" in shown
    with app.state.session_factory() as session:
        user = session.scalars(select(User).where(User.username == "tester")).one()
        auth.sign_in_pin(session, app.state.hasher, user_id=user.id, pin="5937",
                         now=user.created_at)  # fmt: skip
        actions = set(session.scalars(select(AuditEvent.action)))
    assert {"user.pin_checked", "user.pin_set"} <= actions


def test_a_wrong_current_pin_counts_towards_the_lockout(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        shown = client.post("/account/pin", data=pin_change(current="1357"),
                            follow_redirects=True).text  # fmt: skip

    assert "The current PIN is wrong" in shown
    with app.state.session_factory() as session:
        user = session.scalars(select(User).where(User.username == "tester")).one()
        assert accounts.device_pin(session, user.id).failures == 1


def test_too_many_wrong_pins_lock_the_account(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        for _ in range(auth.MAX_FAILURES):
            shown = client.post("/account/pin", data=pin_change(current="1357"),
                                follow_redirects=True).text  # fmt: skip

    assert "Too many wrong PINs" in shown


def test_the_new_pin_is_checked(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        mismatch = client.post("/account/pin", data=pin_change(again="5938"),
                               follow_redirects=True).text  # fmt: skip
        easy = client.post("/account/pin", data=pin_change(new="1234"),
                           follow_redirects=True).text  # fmt: skip
        same = client.post("/account/pin", data=pin_change(new=PIN), follow_redirects=True).text

    assert "do not match" in mismatch
    assert "too easy to guess" in easy
    assert "different from the current one" in same
    with app.state.session_factory() as session:
        user = session.scalars(select(User).where(User.username == "tester")).one()
        auth.sign_in_pin(session, app.state.hasher, user_id=user.id, pin=PIN,
                         now=user.created_at)  # fmt: skip  # the old PIN still works


def test_my_language_is_saved_from_my_profile(app: FastAPI) -> None:
    with signed_in_client(app) as client:
        client.post("/account/language", data={"lang": "bn", "next": "/account"})
        shown = client.get("/account").text

    assert 'value="bn" lang="bn" selected' in shown
