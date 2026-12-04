"""Users and doctors: the screens where the administrator adds people (permission
``admin.masters``). A user is added with roles and a first PIN and/or password. People are
switched off with Active, never deleted (CLAUDE.md: soft-delete)."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from vshms.admin.models import Department, Practitioner
from vshms.api.deps import DbSession, Now
from vshms.core import accounts, audit, auth
from vshms.core.permissions import Principal
from vshms.ui import formparse
from vshms.ui.access import require_ui
from vshms.ui.routes import render

router = APIRouter()
Admin = Annotated[Principal, Depends(require_ui("admin.masters"))]


def _back(path: str, done: str = "", problem: str = "") -> RedirectResponse:
    if problem:
        return RedirectResponse(f"{path}?problem={quote(problem)}", status_code=303)
    return RedirectResponse(f"{path}?done={quote(done)}" if done else path, status_code=303)


# ---------------------------------------------------------------- users


@router.get("/settings/users", response_class=HTMLResponse)
def users_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    users = list(
        db.scalars(
            select(accounts.User)
            .where(accounts.User.deleted.is_(False))
            .order_by(accounts.User.username)
        )
    )
    roles = list(db.scalars(select(accounts.Role).order_by(accounts.Role.name)))
    held = {u.id: accounts.role_codes_for(db, u.id) for u in users}
    return render(
        request, "settings/users.html",
        {"users": users, "roles": roles, "held": held, "done": done, "problem": problem,
         "nav": "users"},
    )  # fmt: skip


@router.post("/settings/users")
async def add_user(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    pin = formparse.text(form, "pin")
    password = formparse.text(form, "password")
    try:
        if not pin and not password:
            raise auth.AuthError("Give the person a PIN or a password so they can sign in")
        user = accounts.create_user(
            db, username=formparse.text(form, "username"),
            full_name=formparse.text(form, "full_name"),
            role_codes=formparse.column(form, "role"),
        )  # fmt: skip
        hasher = request.app.state.hasher
        if pin:
            auth.set_pin(db, hasher, user, pin, now=now, actor_id=admin.user_id)
        if password:
            auth.set_password(db, hasher, user, password, now=now, actor_id=admin.user_id)
        audit.record(
            db, action="user.created", now=now, actor_id=admin.user_id, entity_type="user",
            entity_id=user.id, detail={"via": "settings"},
        )  # fmt: skip
        db.commit()
    except (accounts.AccountError, auth.AuthError) as error:
        db.rollback()
        return _back("/settings/users", problem=str(error))
    return _back("/settings/users", done=f"{user.full_name} added. They can sign in now.")


@router.post("/settings/users/{user_id}/active")
async def toggle_user(db: DbSession, admin: Admin, now: Now, user_id: str) -> Response:
    user = db.get(accounts.User, user_id)
    if user is None or user.deleted:
        return _back("/settings/users", problem="No such user")
    if user.id == admin.user_id and user.active:
        return _back("/settings/users", problem="You cannot switch yourself off")
    user.active = not user.active
    audit.record(
        db, action="user.activated" if user.active else "user.deactivated", now=now,
        actor_id=admin.user_id, entity_type="user", entity_id=user.id,
    )  # fmt: skip
    db.commit()
    state = "on" if user.active else "off"
    return _back("/settings/users", done=f"{user.full_name} is now {state}.")


@router.post("/settings/users/{user_id}/secret")
async def reset_secret(
    request: Request, db: DbSession, admin: Admin, now: Now, user_id: str
) -> Response:
    form = await request.form()
    user = db.get(accounts.User, user_id)
    if user is None or user.deleted:
        return _back("/settings/users", problem="No such user")
    kind = formparse.text(form, "kind")
    try:
        setter = auth.set_pin if kind == "pin" else auth.set_password
        setter(
            db, request.app.state.hasher, user, formparse.text(form, "value"), now=now,
            actor_id=admin.user_id,
        )  # fmt: skip
        user.pin_failures = 0
        user.pin_locked_until = None  # a reset also lifts a lockout
        db.commit()
    except auth.AuthError as error:
        db.rollback()
        return _back("/settings/users", problem=str(error))
    what = "PIN" if kind == "pin" else "password"
    return _back("/settings/users", done=f"New {what} set for {user.full_name}.")


# ---------------------------------------------------------------- doctors


@router.get("/settings/doctors", response_class=HTMLResponse)
def doctors_page(
    request: Request, db: DbSession, _: Admin, done: str = "", problem: str = ""
) -> Response:
    doctors = list(
        db.scalars(
            select(Practitioner)
            .where(Practitioner.deleted.is_(False))
            .order_by(Practitioner.full_name)
        )
    )
    departments = list(db.scalars(select(Department).where(Department.active.is_(True))))
    return render(
        request, "settings/doctors.html",
        {"doctors": doctors, "departments": departments, "done": done, "problem": problem,
         "nav": "doctors"},
    )  # fmt: skip


@router.post("/settings/doctors")
async def add_doctor(request: Request, db: DbSession, admin: Admin, now: Now) -> Response:
    form = await request.form()
    name = formparse.text(form, "full_name")
    prefix = formparse.text(form, "token_prefix").upper()
    if not name:
        return _back("/settings/doctors", problem="A doctor needs a name")
    if prefix and not (prefix.isascii() and prefix.isalpha() and len(prefix) == 1):
        return _back("/settings/doctors", problem="The token letter is a single letter, like A")
    taken = {p.token_prefix.upper() for p in db.scalars(select(Practitioner)) if p.token_prefix}
    if prefix and prefix in taken:
        return _back(
            "/settings/doctors", problem=f"Token letter {prefix} is already used by another doctor"
        )
    doctor = Practitioner(
        full_name=name,
        qualification=formparse.text(form, "qualification"),
        council=formparse.text(form, "council"),
        registration_number=formparse.text(form, "registration_number"),
        department_id=formparse.text(form, "department_id") or None,
        token_prefix=prefix,
        queue_note=formparse.text(form, "queue_note"),
    )
    db.add(doctor)
    db.flush()
    audit.record(
        db, action="practitioner.created", now=now, actor_id=admin.user_id,
        entity_type="practitioner", entity_id=doctor.id, detail={"via": "settings"},
    )  # fmt: skip
    db.commit()
    return _back(
        "/settings/doctors", done=f"{doctor.full_name} added. They appear in the OPD queue."
    )


@router.post("/settings/doctors/{doctor_id}/active")
async def toggle_doctor(db: DbSession, admin: Admin, now: Now, doctor_id: str) -> Response:
    doctor = db.get(Practitioner, doctor_id)
    if doctor is None or doctor.deleted:
        return _back("/settings/doctors", problem="No such doctor")
    doctor.active = not doctor.active
    audit.record(
        db, action="practitioner.activated" if doctor.active else "practitioner.deactivated",
        now=now, actor_id=admin.user_id, entity_type="practitioner", entity_id=doctor.id,
    )  # fmt: skip
    db.commit()
    state = "taking patients" if doctor.active else "not taking patients"
    return _back("/settings/doctors", done=f"{doctor.full_name} is now {state}.")
