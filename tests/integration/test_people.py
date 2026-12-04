"""The administrator adds users and doctors from the settings screens (synthetic data only)."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import restrict, signed_in_client
from vshms.admin.models import Practitioner
from vshms.core import accounts, audit
from vshms.db import Base
from vshms.opd import services as queue


@pytest.fixture
def admin(app: FastAPI) -> Iterator[TestClient]:
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as session:
        accounts.seed_default_roles(session)
        session.commit()
    with signed_in_client(app) as client:
        yield client


def user_named(app: FastAPI, username: str) -> accounts.User | None:
    with app.state.session_factory() as session:
        stmt = select(accounts.User).where(accounts.User.username == username)
        return session.scalars(stmt).first()


def only_doctor(app: FastAPI) -> Practitioner:
    with app.state.session_factory() as session:
        doctor = session.scalars(select(Practitioner)).one()
    return doctor


def test_the_administrator_adds_a_user_with_a_role_and_a_pin(
    admin: TestClient, app: FastAPI
) -> None:
    response = admin.post(
        "/settings/users",
        data={"full_name": "Nita Roy", "username": "Nita", "pin": "4821", "role": ["pharmacist"]},
        follow_redirects=True,
    )

    assert response.status_code == 200 and "Nita Roy added" in response.text
    user = user_named(app, "nita")
    assert user is not None and user.pin_hash
    with app.state.session_factory() as session:
        assert accounts.role_codes_for(session, user.id) == ["pharmacist"]
        actions = {e.action for e in session.scalars(select(audit.AuditEvent))}
    assert {"user.created", "user.pin_set"} <= actions


def test_a_new_user_can_sign_in_with_the_pin_they_were_given(
    admin: TestClient, app: FastAPI
) -> None:
    admin.post(
        "/settings/users",
        data={"full_name": "Ravi Das", "username": "ravi", "pin": "5173", "role": ["reception"]},
    )
    user = user_named(app, "ravi")
    assert user is not None

    with app.state.session_factory() as session:
        principal = accounts.principal_for(session, user.id)

    assert principal is not None and "patient.register" in principal.permissions
    assert app.state.hasher.verify(user.pin_hash, "5173")


def test_a_user_needs_a_pin_or_password_and_a_unique_username(
    admin: TestClient, app: FastAPI
) -> None:
    admin.post("/settings/users", data={"full_name": "A", "username": "dup", "pin": "1357"})

    no_secret = admin.post(
        "/settings/users", data={"full_name": "No Secret", "username": "nosecret"},
        follow_redirects=True,
    )  # fmt: skip
    again = admin.post(
        "/settings/users", data={"full_name": "B", "username": "DUP", "pin": "2468"},
        follow_redirects=True,
    )  # fmt: skip
    bad_pin = admin.post(
        "/settings/users", data={"full_name": "C", "username": "c", "pin": "12"},
        follow_redirects=True,
    )  # fmt: skip

    assert "PIN or a password" in no_secret.text and user_named(app, "nosecret") is None
    assert "username is taken" in again.text
    assert "exactly 4 digits" in bad_pin.text and user_named(app, "c") is None


def test_a_user_can_be_given_a_new_pin_and_switched_off(admin: TestClient, app: FastAPI) -> None:
    admin.post("/settings/users", data={"full_name": "Temp", "username": "temp", "pin": "1357"})
    user = user_named(app, "temp")
    assert user is not None
    old_hash = user.pin_hash

    admin.post(f"/settings/users/{user.id}/secret", data={"kind": "pin", "value": "9753"})
    admin.post(f"/settings/users/{user.id}/active")

    after = user_named(app, "temp")
    assert after is not None and after.pin_hash != old_hash and after.active is False


def test_the_administrator_cannot_switch_themselves_off(admin: TestClient, app: FastAPI) -> None:
    with app.state.session_factory() as session:
        me = session.scalars(select(accounts.User)).one()

    response = admin.post(f"/settings/users/{me.id}/active", follow_redirects=True)

    assert "cannot switch yourself off" in response.text
    assert user_named(app, me.username).active is True  # type: ignore[union-attr]


def test_the_administrator_adds_a_doctor_who_appears_in_the_opd_queue(
    admin: TestClient, app: FastAPI
) -> None:
    response = admin.post(
        "/settings/doctors",
        data={"full_name": "Dr. Test Sen", "qualification": "MBBS", "token_prefix": "d"},
        follow_redirects=True,
    )

    assert response.status_code == 200 and "Dr. Test Sen added" in response.text
    with app.state.session_factory() as session:
        names = [d.full_name for d in queue.doctors(session)]
        actions = {e.action for e in session.scalars(select(audit.AuditEvent))}
    assert names == ["Dr. Test Sen"] and "practitioner.created" in actions
    assert queue.prefix_of(only_doctor(app)) == "D"


def test_a_doctors_token_letter_must_be_one_unused_letter(admin: TestClient) -> None:
    admin.post("/settings/doctors", data={"full_name": "First", "token_prefix": "A"})

    same = admin.post(
        "/settings/doctors", data={"full_name": "Second", "token_prefix": "a"},
        follow_redirects=True,
    )  # fmt: skip
    long = admin.post(
        "/settings/doctors", data={"full_name": "Third", "token_prefix": "AB"},
        follow_redirects=True,
    )  # fmt: skip

    assert "already used" in same.text and "single letter" in long.text


def test_a_doctor_marked_not_available_stays_listed_but_gets_no_tokens(
    admin: TestClient, app: FastAPI
) -> None:
    admin.post("/settings/doctors", data={"full_name": "Dr. Away", "token_prefix": "G"})

    response = admin.post(f"/settings/doctors/{only_doctor(app).id}/active", follow_redirects=True)

    doctor = only_doctor(app)
    assert "not taking patients" in response.text
    assert doctor.active is False and doctor.deleted is False
    with app.state.session_factory() as session:
        assert [d.full_name for d in queue.doctors(session)] == ["Dr. Away"]


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/settings/users"), ("get", "/settings/doctors"),
     ("post", "/settings/users"), ("post", "/settings/doctors")],
)  # fmt: skip
def test_only_someone_with_admin_masters_may_open_these_screens(
    app: FastAPI, method: str, path: str
) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "patient.view") as client:
        response = getattr(client, method)(path)

    assert response.status_code == 403


def test_the_menu_shows_users_and_doctors_only_to_the_administrator(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        admin_page = client.get("/").text
        restrict(app, "patient.view")
        clerk_page = client.get("/").text

    assert 'href="/settings/users"' in admin_page and 'href="/settings/doctors"' in admin_page
    assert 'href="/settings/users"' not in clerk_page
