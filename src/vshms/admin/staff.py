"""Staff: the people who work at the hospital, what they may do, and who the doctors are.

A small hospital gives one person several roles (a nurse who also runs the pharmacy counter); a
person may do whatever any of their roles allows. Everyone signs in on the hospital computer by
choosing their name and typing a 4-digit PIN.

A doctor who signs in is a staff member with the Doctor role, linked to a ``Practitioner`` row
(what the OPD queue, tokens and bills show). A visiting consultant who never uses the app is a
``Practitioner`` with no staff member.

Rules kept here (not in the routes):

* nobody is deleted: people are switched off, doctors marked not available (CLAUDE.md rule 3);
* the last active administrator can be neither switched off nor lose the Administrator role,
  so the hospital can never lock itself out of the staff screen;
* every change is written to the audit log, with ids only (never names: they are personal data).
"""

from dataclasses import dataclass
from datetime import datetime

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.core import accounts, audit, auth

ADMIN = "admin"
DOCTOR = "doctor"


class StaffError(Exception):
    """A staff change was refused; the message says why in plain words."""


@dataclass(frozen=True)
class DoctorDetails:
    """What a doctor's tokens, prescriptions and bills show. The registration number is stored
    exactly as the medical council issued it."""

    qualification: str = ""
    council: str = ""
    registration_number: str = ""
    department_id: str | None = None
    token_prefix: str = ""
    queue_note: str = ""


@dataclass(frozen=True)
class StaffMember:
    user: accounts.User
    role_codes: list[str]
    doctor: Practitioner | None
    locked_until: datetime | None = None  # too many wrong tries on this computer
    has_pin: bool = True  # has chosen a PIN on this computer (online installs: one per computer)


# ---- reading ----------------------------------------------------------------------------------


def doctor_for(session: Session, user_id: str) -> Practitioner | None:
    return session.scalars(
        select(Practitioner).where(Practitioner.user_id == user_id, Practitioner.deleted.is_(False))
    ).first()


def _pin(session: Session, user_id: str) -> tuple[datetime | None, bool]:
    """When the person's PIN here is locked until, and whether they have a PIN here at all."""
    found = session.get(accounts.DevicePin, user_id)
    if found is None:
        return None, False
    return found.locked_until, bool(found.pin_hash)


def staff(session: Session) -> list[StaffMember]:
    users = session.scalars(
        select(accounts.User)
        .where(accounts.User.deleted.is_(False))
        .order_by(accounts.User.active.desc(), accounts.User.full_name)
    )
    return [
        StaffMember(
            u,
            accounts.role_codes_for(session, u.id),
            doctor_for(session, u.id),
            *_pin(session, u.id),
        )
        for u in users
    ]


def member(session: Session, user_id: str) -> StaffMember:
    user = session.get(accounts.User, user_id)
    if user is None or user.deleted:
        raise StaffError("No such staff member")
    return StaffMember(
        user, accounts.role_codes_for(session, user.id), doctor_for(session, user.id),
        *_pin(session, user.id),
    )  # fmt: skip


def doctors(session: Session) -> list[Practitioner]:
    return list(
        session.scalars(
            select(Practitioner)
            .where(Practitioner.deleted.is_(False))
            .order_by(Practitioner.active.desc(), Practitioner.full_name)
        )
    )


# ---- checks -----------------------------------------------------------------------------------


def _active_admin_ids(session: Session) -> set[str]:
    rows = session.scalars(
        select(accounts.UserRole.user_id)
        .join(accounts.Role, accounts.Role.id == accounts.UserRole.role_id)
        .join(accounts.User, accounts.User.id == accounts.UserRole.user_id)
        .where(
            accounts.Role.code == ADMIN,
            accounts.UserRole.deleted.is_(False),
            accounts.User.active.is_(True),
            accounts.User.deleted.is_(False),
        )
    )
    return set(rows)


def _keep_an_administrator(session: Session, user_id: str) -> None:
    """Refuse a change that would leave no active administrator."""
    if _active_admin_ids(session) <= {user_id}:
        raise StaffError("This is the last administrator. Make someone else an administrator first")


def _clean_prefix(session: Session, raw: str, *, doctor_id: str = "") -> str:
    prefix = raw.strip().upper()
    if not prefix:
        return ""
    if not (len(prefix) == 1 and prefix.isascii() and prefix.isalpha()):
        raise StaffError("The token letter is a single letter, like A")
    clash = session.scalars(
        select(Practitioner.id).where(
            Practitioner.token_prefix == prefix,
            Practitioner.deleted.is_(False),
            Practitioner.id != doctor_id,
        )
    ).first()
    if clash is not None:
        raise StaffError(f"Token letter {prefix} is already used by another doctor")
    return prefix


def _username_for(session: Session, full_name: str) -> str:
    """A short sign-in name made from the person's name ("Dr. Anita Sen" -> "anita"), with a
    number added if it is taken. People pick their name on screen, so it is rarely typed."""
    words = [
        w for w in full_name.lower().replace(".", " ").split() if w not in {"dr", "mr", "mrs", "ms"}
    ]
    base = "".join(ch for ch in (words[0] if words else "") if ch.isascii() and ch.isalnum())
    base = (base or "staff")[:30]
    taken = set(session.scalars(select(accounts.User.username)))
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        candidate = f"{base}{number}"
    return candidate


def _record(
    session: Session, action: str, *, entity_type: str, entity_id: str, actor_id: str,
    now: datetime, detail: dict[str, str | int] | None = None,
) -> None:  # fmt: skip
    audit.record(
        session, action=action, now=now, actor_id=actor_id, entity_type=entity_type,
        entity_id=entity_id, detail=detail or {},
    )  # fmt: skip


# ---- doctors ----------------------------------------------------------------------------------


def _apply_doctor(
    session: Session, doctor: Practitioner, full_name: str, details: DoctorDetails
) -> None:
    doctor.full_name = full_name
    doctor.qualification = details.qualification.strip()
    doctor.council = details.council.strip()
    doctor.registration_number = details.registration_number.strip()
    doctor.department_id = details.department_id or None
    doctor.token_prefix = _clean_prefix(session, details.token_prefix, doctor_id=doctor.id or "")
    doctor.queue_note = details.queue_note.strip()


def add_doctor(
    session: Session, *, full_name: str, details: DoctorDetails, actor_id: str, now: datetime,
    user_id: str | None = None,
) -> Practitioner:  # fmt: skip
    """A doctor for the OPD queue. With ``user_id`` the doctor signs in as that staff member;
    without, it is a visiting consultant who never uses the app."""
    name = full_name.strip()
    if not name:
        raise StaffError("A doctor needs a name")
    doctor = Practitioner(full_name=name, user_id=user_id)
    _apply_doctor(session, doctor, name, details)
    session.add(doctor)
    session.flush()
    _record(session, "practitioner.created", entity_type="practitioner", entity_id=doctor.id,
            actor_id=actor_id, now=now, detail={"signs_in": int(user_id is not None)})  # fmt: skip
    return doctor


def set_doctor_available(
    session: Session, *, doctor_id: str, available: bool, actor_id: str, now: datetime
) -> Practitioner:
    """A doctor who is not available stays in the queue, shown as not taking patients."""
    doctor = session.get(Practitioner, doctor_id)
    if doctor is None or doctor.deleted:
        raise StaffError("No such doctor")
    if doctor.active != available:
        doctor.active = available
        action = "practitioner.available" if available else "practitioner.unavailable"
        _record(session, action, entity_type="practitioner", entity_id=doctor.id,
                actor_id=actor_id, now=now)  # fmt: skip
    return doctor


# ---- staff ------------------------------------------------------------------------------------


def _check_roles(role_codes: list[str]) -> list[str]:
    roles = sorted(set(role_codes))
    if not roles:
        raise StaffError("Tick at least one role")
    return roles


def add_staff(
    session: Session, hasher: PasswordHasher, *, full_name: str, pin: str | None,
    role_codes: list[str], actor_id: str, now: datetime, doctor: DoctorDetails | None = None,
) -> accounts.User:  # fmt: skip
    """A new staff member who can sign in with ``pin`` straight away. With no PIN (online
    installs) they sign in first with a temporary password and choose their own PIN."""
    name = full_name.strip()
    if not name:
        raise StaffError("Enter the person's full name")
    roles = _check_roles(role_codes)
    try:
        user = accounts.create_user(
            session, username=_username_for(session, name), full_name=name, role_codes=roles
        )
        if pin is not None:
            auth.set_pin(session, hasher, user, pin, now=now, actor_id=actor_id)
    except (accounts.AccountError, auth.AuthError) as error:
        raise StaffError(str(error)) from error
    _record(session, "user.created", entity_type="user", entity_id=user.id, actor_id=actor_id,
            now=now, detail={"roles": ",".join(roles)})  # fmt: skip
    if DOCTOR in roles:
        add_doctor(session, full_name=name, details=doctor or DoctorDetails(), actor_id=actor_id,
                   now=now, user_id=user.id)  # fmt: skip
    return user


def update_staff(
    session: Session, *, user_id: str, full_name: str, role_codes: list[str], actor_id: str,
    now: datetime, doctor: DoctorDetails | None = None,
) -> accounts.User:  # fmt: skip
    """Change a person's name, roles and (for a doctor) doctor details."""
    current = member(session, user_id)
    user = current.user
    name = full_name.strip()
    if not name:
        raise StaffError("Enter the person's full name")
    roles = _check_roles(role_codes)
    if ADMIN in current.role_codes and ADMIN not in roles and user.active:
        _keep_an_administrator(session, user.id)
    try:
        accounts.set_roles(session, user_id=user.id, role_codes=roles)
    except accounts.AccountError as error:
        raise StaffError(str(error)) from error
    user.full_name = name
    linked = current.doctor
    if DOCTOR in roles:
        if linked is None:
            add_doctor(session, full_name=name, details=doctor or DoctorDetails(),
                       actor_id=actor_id, now=now, user_id=user.id)  # fmt: skip
        else:
            _apply_doctor(session, linked, name, doctor or DoctorDetails())
            if DOCTOR not in current.role_codes:
                linked.active = True  # a doctor again: back in the queue
    elif linked is not None:
        linked.full_name = name
        linked.active = False  # no longer a doctor here: stays on old bills, takes no tokens
    _record(session, "user.changed", entity_type="user", entity_id=user.id, actor_id=actor_id,
            now=now, detail={"roles": ",".join(roles)})  # fmt: skip
    session.flush()
    return user


def set_active(
    session: Session, *, user_id: str, active: bool, actor_id: str, now: datetime
) -> accounts.User:
    """Switch a person on or off. Someone switched off cannot sign in; their past work keeps
    their name."""
    current = member(session, user_id)
    user = current.user
    if user.active == active:
        return user
    if not active:
        if user.id == actor_id:
            raise StaffError("You cannot switch yourself off")
        if ADMIN in current.role_codes:
            _keep_an_administrator(session, user.id)
    user.active = active
    if current.doctor is not None and not active:
        current.doctor.active = False
    _record(session, "user.activated" if active else "user.deactivated", entity_type="user",
            entity_id=user.id, actor_id=actor_id, now=now)  # fmt: skip
    return user


def reset_pin(
    session: Session, hasher: PasswordHasher, *, user_id: str, pin: str, actor_id: str,
    now: datetime,
) -> accounts.User:  # fmt: skip
    """Give a person a new PIN. This also lifts a lockout from too many wrong tries."""
    user = member(session, user_id).user
    try:
        auth.set_pin(session, hasher, user, pin, now=now, actor_id=actor_id)
    except auth.AuthError as error:
        raise StaffError(str(error)) from error
    return user
