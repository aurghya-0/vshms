"""The staff screens (permission ``admin.masters``): add people with one or more roles and a PIN,
change their roles, reset a PIN, switch someone off; and the doctors list, including visiting
consultants who never sign in. Routes stay thin: the rules live in ``vshms.admin.staff``."""

from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from vshms.admin import staff
from vshms.admin.models import Department
from vshms.api.deps import DbSession, Now
from vshms.core import accounts
from vshms.core.permissions import Principal
from vshms.sync import logins
from vshms.ui import formparse, relay_words
from vshms.ui.access import require_ui
from vshms.ui.connect_routes import relay_for
from vshms.ui.routes import render

router = APIRouter()
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]


def _back(path: str, done: str = "", problem: str = "") -> RedirectResponse:
    if problem:
        return RedirectResponse(f"{path}?problem={quote(problem)}", status_code=303)
    return RedirectResponse(f"{path}?done={quote(done)}" if done else path, status_code=303)


def _doctor_details(form: FormData) -> staff.DoctorDetails:
    return staff.DoctorDetails(
        qualification=formparse.text(form, "qualification"),
        council=formparse.text(form, "council"),
        registration_number=formparse.text(form, "registration_number"),
        department_id=formparse.text(form, "department_id") or None,
        token_prefix=formparse.text(form, "token_prefix"),
        queue_note=formparse.text(form, "queue_note"),
    )


def _choices(db: DbSession) -> dict[str, Any]:
    return {
        "roles": list(
            db.scalars(
                select(accounts.Role)
                .where(accounts.Role.deleted.is_(False))
                .order_by(accounts.Role.name)
            )
        ),
        "departments": list(db.scalars(select(Department).where(Department.active.is_(True)))),
    }


# ---------------------------------------------------------------- staff


@router.get("/settings/staff", response_class=HTMLResponse)
def staff_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    context = {
        "people": staff.staff(db), "done": done, "problem": problem, "nav": "staff",
        **_choices(db),
    }  # fmt: skip
    return render(request, "settings/staff.html", context)


def _online(request: Request) -> bool:
    state = request.app.state
    return bool(state.settings.online and getattr(state, "enrolled", False))


@router.post("/settings/staff")
async def add_staff(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    online = _online(request)
    try:
        user = staff.add_staff(
            db, request.app.state.hasher, full_name=formparse.text(form, "full_name"),
            pin=None if online else formparse.text(form, "pin"),
            role_codes=formparse.column(form, "role"), doctor=_doctor_details(form),
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        if online:  # the relay first: if it refuses, nothing is saved here either
            _temporary_password(request, db, admin, user, form, now)
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back("/settings/staff", problem=str(error))
    except logins.LoginError as error:
        _refused(db, error, now)
        return _back(
            "/settings/staff", problem=relay_words.message(request, error.code, error.until)
        )
    if online:
        done = f"{user.full_name} added. They sign in the first time with the temporary password."
        return _back("/settings/staff", done=done)
    return _back(
        "/settings/staff", done=f"{user.full_name} added. They can sign in with their PIN now."
    )


def _temporary_password(
    request: Request, db: DbSession, admin: Principal, user: accounts.User, form: FormData,
    now: datetime,
) -> None:  # fmt: skip
    actor = db.get(accounts.User, admin.user_id)
    if actor is None:
        raise logins.LoginError("bad_request")
    logins.set_temporary_password(
        db, relay_for(request, db), actor=actor,
        actor_password=formparse.text(form, "my_password"), user=user,
        temporary=formparse.text(form, "temporary"), now=now,
    )  # fmt: skip


def _refused(db: DbSession, error: logins.LoginError, now: datetime) -> None:
    """Nothing is saved, except a note that the relay no longer accepts this computer."""
    db.rollback()
    if error.code == "device_revoked":
        logins.mark_revoked(db, now)
        db.commit()


@router.post("/settings/staff/{user_id}/password")
async def temporary_password(
    request: Request, db: DbSession, admin: Admin, now: Now, user_id: str
) -> Response:
    form = await request.form()
    here = f"/settings/staff/{user_id}"
    if not _online(request):
        return _back(here)
    try:
        user = staff.member(db, user_id).user
        _temporary_password(request, db, admin, user, form, now)
        db.commit()
    except staff.StaffError as error:
        return _back(here, problem=str(error))
    except logins.LoginError as error:
        _refused(db, error, now)
        return _back(here, problem=relay_words.message(request, error.code, error.until))
    return _back(here, done=f"Temporary password set for {user.full_name}.")


@router.get("/settings/staff/{user_id}", response_class=HTMLResponse)
def edit_page(
    request: Request, db: DbSession, _: Admin, user_id: str, done: str = "", problem: str = ""
) -> Response:
    try:
        person = staff.member(db, user_id)
    except staff.StaffError:
        return _back("/settings/staff", problem="No such staff member")
    context = {
        "person": person, "done": done, "problem": problem, "nav": "staff", **_choices(db),
    }  # fmt: skip
    return render(request, "settings/staff_edit.html", context)


@router.post("/settings/staff/{user_id}")
async def save_staff(
    request: Request, db: DbSession, admin: Admin, now: Now, user_id: str
) -> Response:
    form = await request.form()
    here = f"/settings/staff/{user_id}"
    try:
        user = staff.update_staff(
            db, user_id=user_id, full_name=formparse.text(form, "full_name"),
            role_codes=formparse.column(form, "role"), doctor=_doctor_details(form),
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back(here, problem=str(error))
    return _back("/settings/staff", done=f"Changes to {user.full_name} saved.")


@router.post("/settings/staff/{user_id}/pin")
async def reset_pin(
    request: Request, db: DbSession, admin: Admin, now: Now, user_id: str
) -> Response:
    form = await request.form()
    here = f"/settings/staff/{user_id}"
    try:
        user = staff.reset_pin(
            db, request.app.state.hasher, user_id=user_id, pin=formparse.text(form, "pin"),
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back(here, problem=str(error))
    return _back(here, done=f"New PIN set for {user.full_name}.")


@router.post("/settings/staff/{user_id}/active")
async def toggle_staff(
    request: Request, db: DbSession, admin: Admin, now: Now, user_id: str
) -> Response:
    form = await request.form()
    here = f"/settings/staff/{user_id}"
    try:
        user = staff.set_active(
            db, user_id=user_id, active=formparse.text(form, "active") == "1",
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back(here, problem=str(error))
    state = "can sign in again" if user.active else "is switched off and cannot sign in"
    return _back(here, done=f"{user.full_name} {state}.")


# ---------------------------------------------------------------- doctors


@router.get("/settings/doctors", response_class=HTMLResponse)
def doctors_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    context = {
        "doctors": staff.doctors(db), "done": done, "problem": problem, "nav": "doctors",
        **_choices(db),
    }  # fmt: skip
    return render(request, "settings/doctors.html", context)


@router.post("/settings/doctors")
async def add_visiting_doctor(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    try:
        doctor = staff.add_doctor(
            db, full_name=formparse.text(form, "full_name"), details=_doctor_details(form),
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back("/settings/doctors", problem=str(error))
    return _back("/settings/doctors", done=f"{doctor.full_name} added to the OPD queue.")


@router.post("/settings/doctors/{doctor_id}/available")
async def doctor_available(
    request: Request, db: DbSession, admin: Admin, now: Now, doctor_id: str
) -> Response:
    form = await request.form()
    try:
        doctor = staff.set_doctor_available(
            db, doctor_id=doctor_id, available=formparse.text(form, "available") == "1",
            actor_id=admin.user_id, now=now,
        )  # fmt: skip
        db.commit()
    except staff.StaffError as error:
        db.rollback()
        return _back("/settings/doctors", problem=str(error))
    state = "taking patients" if doctor.active else "not taking patients"
    return _back("/settings/doctors", done=f"{doctor.full_name} is now {state}.")
