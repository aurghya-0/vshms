"""The administrator adds staff (with one or more roles and a PIN) and doctors (synthetic data)."""

import contextlib
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import page_token, restrict, signed_in_client
from vshms.admin.models import Practitioner
from vshms.core import accounts, audit, auth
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


def add(admin: TestClient, name: str, pin: str, *roles: str, doctor: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    data: dict[str, str | list[str]] = {
        "full_name": name, "pin": pin, "role": list(roles), **(doctor or {}),
    }  # fmt: skip
    return admin.post("/settings/staff", data=data, follow_redirects=True)


def staff_named(app: FastAPI, full_name: str) -> accounts.User:
    with app.state.session_factory() as session:
        stmt = select(accounts.User).where(accounts.User.full_name == full_name)
        return session.scalars(stmt).one()


def roles_of(app: FastAPI, user_id: str) -> list[str]:
    with app.state.session_factory() as session:
        return accounts.role_codes_for(session, user_id)


def test_the_administrator_adds_a_nurse_who_also_runs_reception(
    admin: TestClient, app: FastAPI
) -> None:
    response = add(admin, "Test Rina Das", "3816", "nurse", "reception")

    assert response.status_code == 200 and "Test Rina Das added" in response.text
    user = staff_named(app, "Test Rina Das")
    assert user.username == "test" and not user.password_hash
    assert roles_of(app, user.id) == ["nurse", "reception"]
    with app.state.session_factory() as session:
        assert accounts.device_pin(session, user.id).pin_hash
        actions = {e.action for e in session.scalars(select(audit.AuditEvent))}
    assert "user.created" in actions


def test_a_new_staff_member_signs_in_with_their_pin(admin: TestClient, app: FastAPI) -> None:
    add(admin, "Pharma Test", "5927", "pharmacist")
    user = staff_named(app, "Pharma Test")

    with TestClient(app, follow_redirects=False) as browser:
        token = page_token(browser)
        digits = {f"pin{i + 1}": d for i, d in enumerate("5927")}
        response = browser.post(
            "/login", data={"user": user.id, **digits}, headers={"X-CSRF-Token": token}
        )

    assert response.status_code == 303


@pytest.mark.parametrize(
    ("name", "pin", "roles", "message"),
    [
        ("", "3816", ["nurse"], "full name"),
        ("No Role", "3816", [], "at least one role"),
        ("Short Pin", "12", ["nurse"], "4 digits"),
        ("Easy Pin", "1234", ["nurse"], "too easy"),
        ("Same Digits", "7777", ["nurse"], "too easy"),
    ],
)
def test_a_staff_member_needs_a_name_a_role_and_a_hard_to_guess_pin(
    admin: TestClient, app: FastAPI, name: str, pin: str, roles: list[str], message: str
) -> None:
    response = add(admin, name, pin, *roles)

    assert message in response.text
    with app.state.session_factory() as session:
        assert (
            session.scalars(select(accounts.User).where(accounts.User.username != "tester")).first()
            is None
        )


def test_two_people_with_the_same_first_name_get_different_sign_in_names(
    admin: TestClient, app: FastAPI
) -> None:
    add(admin, "Asha One", "3816", "nurse")
    add(admin, "Asha Two", "5927", "nurse")

    assert {staff_named(app, "Asha One").username, staff_named(app, "Asha Two").username} == {
        "asha", "asha2",
    }  # fmt: skip


def test_ticking_doctor_adds_a_signed_in_doctor_to_the_opd_queue(
    admin: TestClient, app: FastAPI
) -> None:
    add(
        admin,
        "Dr. Test Roy",
        "3816",
        "doctor",
        doctor={"qualification": "MBBS", "token_prefix": "r"},
    )

    doctor = only_doctor(app)
    assert doctor.user_id == staff_named(app, "Dr. Test Roy").id
    assert (doctor.full_name, doctor.qualification, doctor.token_prefix) == (
        "Dr. Test Roy", "MBBS", "R",
    )  # fmt: skip
    assert "Dr. Test Roy" in admin.get("/settings/doctors").text


def test_changing_roles_and_name_is_saved_and_shown(admin: TestClient, app: FastAPI) -> None:
    add(admin, "Mita Test", "3816", "reception")
    user = staff_named(app, "Mita Test")

    response = admin.post(
        f"/settings/staff/{user.id}",
        data={"full_name": "Mita Test Ghosh", "role": ["reception", "pharmacist"]},
        follow_redirects=True,
    )

    assert "Changes to Mita Test Ghosh saved" in response.text
    assert roles_of(app, user.id) == ["pharmacist", "reception"]
    edit = admin.get(f"/settings/staff/{user.id}").text
    assert 'value="pharmacist" checked' in edit and 'value="nurse" checked' not in edit


def test_removing_the_doctor_role_takes_the_doctor_out_of_service_but_keeps_the_record(
    admin: TestClient, app: FastAPI
) -> None:
    add(admin, "Dr. Test Pal", "3816", "doctor", "admin")
    user = staff_named(app, "Dr. Test Pal")

    admin.post(f"/settings/staff/{user.id}", data={"full_name": "Dr. Test Pal", "role": ["admin"]})

    doctor = only_doctor(app)
    assert doctor.active is False and doctor.deleted is False


def test_a_new_pin_replaces_the_old_one_and_switching_off_stops_sign_in(
    admin: TestClient, app: FastAPI
) -> None:
    add(admin, "Temp Test", "3816", "nurse")
    user = staff_named(app, "Temp Test")

    admin.post(f"/settings/staff/{user.id}/pin", data={"pin": "9753"})
    off = admin.post(
        f"/settings/staff/{user.id}/active", data={"active": "0"}, follow_redirects=True
    )

    assert "switched off" in off.text
    with app.state.session_factory() as session:
        stored = session.get(accounts.User, user.id)
        assert stored is not None and stored.active is False
        assert app.state.hasher.verify(accounts.device_pin(session, user.id).pin_hash, "9753")


def test_the_administrator_cannot_switch_themselves_off(admin: TestClient, app: FastAPI) -> None:
    me = user_named(app, "tester")
    assert me is not None

    response = admin.post(
        f"/settings/staff/{me.id}/active", data={"active": "0"}, follow_redirects=True
    )

    assert "cannot switch yourself off" in response.text
    me = user_named(app, "tester")
    assert me is not None and me.active is True


def test_an_unknown_staff_member_goes_back_to_the_list(admin: TestClient) -> None:
    response = admin.get("/settings/staff/no-such-id", follow_redirects=True)

    assert "No such staff member" in response.text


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

    response = admin.post(
        f"/settings/doctors/{only_doctor(app).id}/available", data={"available": "0"},
        follow_redirects=True,
    )  # fmt: skip

    doctor = only_doctor(app)
    assert "not taking patients" in response.text
    assert doctor.active is False and doctor.deleted is False
    with app.state.session_factory() as session:
        assert [d.full_name for d in queue.doctors(session)] == ["Dr. Away"]


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/settings/staff"), ("post", "/settings/staff"), ("get", "/settings/staff/x"),
     ("post", "/settings/staff/x"), ("post", "/settings/staff/x/pin"),
     ("post", "/settings/staff/x/active"), ("get", "/settings/doctors"),
     ("post", "/settings/doctors"), ("post", "/settings/doctors/x/available")],
)  # fmt: skip
def test_only_someone_with_admin_masters_may_open_these_screens(
    app: FastAPI, method: str, path: str
) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app, "patient.view", "stock.masters") as client:
        response = getattr(client, method)(path)

    assert response.status_code == 403


def test_the_menu_shows_staff_and_doctors_only_to_the_administrator(app: FastAPI) -> None:
    Base.metadata.create_all(app.state.engine)
    with signed_in_client(app) as client:
        admin_page = client.get("/").text
        restrict(app, "patient.view")
        clerk_page = client.get("/").text

    assert 'href="/settings/staff"' in admin_page and 'href="/settings/doctors"' in admin_page
    assert 'href="/settings/staff"' not in clerk_page


def test_a_person_locked_out_on_this_computer_is_marked_in_the_staff_list(
    admin: TestClient, app: FastAPI
) -> None:
    add(admin, "Test Rina Das", "3816", "nurse")
    rina = staff_named(app, "Test Rina Das")
    with app.state.session_factory() as session:
        for _ in range(auth.MAX_FAILURES):
            with contextlib.suppress(auth.SignInError):
                auth.sign_in_pin(session, app.state.hasher, user_id=rina.id, pin="0000",
                                 now=datetime.now(UTC))  # fmt: skip
        session.commit()

    page = admin.get("/settings/staff").text

    row = page[page.index("Test Rina Das") :].split("</tr>")[0]
    assert "May be locked out" in row
