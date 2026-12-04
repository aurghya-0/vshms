from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import make_user, signed_in_client
from vshms.admin.models import Department
from vshms.core import audit


def test_a_person_who_is_not_signed_in_is_sent_to_the_login_page(client: TestClient) -> None:
    response = client.get("/admin/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_a_user_without_the_masters_permission_cannot_open_the_admin(app: FastAPI) -> None:
    ui = signed_in_client(app, "patient.view")

    response = ui.get("/admin/", follow_redirects=False)

    assert response.status_code != 200
    assert ui.get("/admin/department/list", follow_redirects=False).status_code != 200


def test_an_administrator_can_open_the_admin_lists(app: FastAPI) -> None:
    ui = signed_in_client(app, "admin.masters")

    for path in ("/admin/", "/admin/user/list", "/admin/role/list", "/admin/department/list",
                 "/admin/practitioner/list"):  # fmt: skip
        assert ui.get(path).status_code == 200, path


def test_creating_a_department_and_a_doctor_is_audited(app: FastAPI) -> None:
    ui = signed_in_client(app, "admin.masters")

    created = ui.post(
        "/admin/department/create",
        data={"code": "MED", "name": "General Medicine", "active": "y"},
        follow_redirects=False,
    )
    with app.state.session_factory() as db:
        department = db.scalars(select(Department)).one()
    doctor = ui.post(
        "/admin/practitioner/create",
        data={
            "full_name": "Dr Test Doctor",
            "qualification": "MBBS",
            "council": "Test Medical Council",
            "registration_number": "TEST-0001",
            "department": department.id,
            "active": "y",
        },
        follow_redirects=False,
    )

    assert created.status_code == 302 and doctor.status_code == 302
    with app.state.session_factory() as db:
        actions = [e.action for e in db.scalars(select(audit.AuditEvent)) if "created" in e.action]
        assert "department.created" in actions and "practitioner.created" in actions
        assert audit.verify_chain(db).ok
    assert "Dr Test Doctor" in ui.get("/admin/practitioner/list").text


def test_nothing_can_be_deleted_and_hashes_are_not_editable(app: FastAPI) -> None:
    ui = signed_in_client(app, "admin.masters")
    user_id = make_user(app, username="other")

    page = ui.get(f"/admin/user/edit/{user_id}").text

    assert "password_hash" not in page and "pin_hash" not in page
    assert ui.delete(f"/admin/user/delete?pks={user_id}").status_code in (400, 403, 404, 405)


def test_a_form_posted_from_another_site_is_refused(app: FastAPI) -> None:
    ui = signed_in_client(app, "admin.masters")

    response = ui.post(
        "/admin/department/create",
        data={"code": "X", "name": "Evil", "active": "y"},
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    )

    assert response.status_code in (302, 303, 400, 401, 403)
    with app.state.session_factory() as db:
        assert db.scalars(select(Department)).first() is None
