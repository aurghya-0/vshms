"""Users, roles and what they may do (PLAN.md section 4, task B2).

A user holds one or more roles; a role holds permission codes from the catalogue in
``vshms.core.permissions``. Passwords and PINs are stored only as hashes (task B3 sets and
checks them). A PIN belongs to one computer and lives in ``core_device_pin``, which never
syncs. Users are never deleted:
they are deactivated, so past records keep a name to point at.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core.permissions import CATALOGUE, DEFAULT_ROLES, Principal
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class AccountError(Exception):
    """A user or role change was refused; the message says why in plain words."""


class User(SyncBase, Base):
    __tablename__ = "core_user"

    username: Mapped[str] = mapped_column(String(40), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Language of the screens for this person ("en", "hi"); empty means the hospital default.
    language: Mapped[str] = mapped_column(String(8), default="", server_default="")


class DevicePin(Base):
    """A person's PIN on this computer, with its wrong-try count and lockout (docs/SYNC.md,
    part 2). Local only: not a ``SyncBase`` table, so it never reaches the outbox or the
    relay. A PIN exists only on the device where it was chosen; with online sync the same
    person picks a PIN on each computer, after their first sign-in with a password."""

    __tablename__ = "core_device_pin"

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_user.id"), primary_key=True)
    pin_hash: Mapped[str] = mapped_column(String(200), default="")
    failures: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def device_pin(session: Session, user_id: str) -> DevicePin:
    """This computer's PIN record for a person, made (empty) the first time it is needed."""
    found = session.get(DevicePin, user_id)
    if found is None:
        found = DevicePin(user_id=user_id, pin_hash="", failures=0)
        session.add(found)
    return found


class Role(SyncBase, Base):
    __tablename__ = "core_role"

    code: Mapped[str] = mapped_column(String(24), unique=True)
    name: Mapped[str] = mapped_column(String(60))


class RolePermission(SyncBase, Base):
    __tablename__ = "core_role_permission"
    __table_args__ = (UniqueConstraint("role_id", "permission", name="uq_role_permission"),)

    role_id: Mapped[str] = mapped_column(ForeignKey("core_role.id"), index=True)
    permission: Mapped[str] = mapped_column(String(40))


class UserRole(SyncBase, Base):
    __tablename__ = "core_user_role"
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="uq_user_role"),)

    user_id: Mapped[str] = mapped_column(ForeignKey("core_user.id"), index=True)
    role_id: Mapped[str] = mapped_column(ForeignKey("core_role.id"), index=True)


def seed_default_roles(session: Session) -> list[str]:
    """Create any default role that does not exist yet. A role that exists is left alone, so a
    hospital's edits to it survive. Returns the codes created."""
    existing = set(session.scalars(select(Role.code)))
    created = []
    for code, (name, permissions) in DEFAULT_ROLES.items():
        if code in existing:
            continue
        role = Role(code=code, name=name)
        session.add(role)
        session.flush()
        for permission in sorted(permissions):
            session.add(RolePermission(role_id=role.id, permission=permission))
        created.append(code)
    session.flush()
    return created


def create_user(
    session: Session, *, username: str, full_name: str, role_codes: list[str], user_id: str = ""
) -> User:
    """``user_id`` is given only for a person who already exists elsewhere in the hospital (the
    first administrator, made on the relay); otherwise a new id is made."""
    name = username.strip().lower()
    if not name or not full_name.strip():
        raise AccountError("A user needs a username and a full name")
    if session.scalars(select(User).where(User.username == name)).first() is not None:
        raise AccountError("That username is taken")
    user = User(username=name, full_name=full_name.strip())
    if user_id:
        user.id = user_id
    session.add(user)
    session.flush()
    for code in role_codes:
        assign_role(session, user_id=user.id, role_code=code)
    return user


def set_language(session: Session, *, user_id: str, language: str) -> None:
    from vshms.i18n import LANGUAGES

    user = session.get(User, user_id)
    if user is None:
        raise AccountError("Unknown user")
    if language not in LANGUAGES:
        raise AccountError(f"Unknown language {language}")
    user.language = language
    session.flush()


def assign_role(session: Session, *, user_id: str, role_code: str) -> None:
    role = session.scalars(select(Role).where(Role.code == role_code)).first()
    if role is None:
        raise AccountError(f"Unknown role {role_code}")
    held = session.scalars(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role.id)
    ).first()
    if held is None:
        session.add(UserRole(user_id=user_id, role_id=role.id))
        session.flush()
    elif held.deleted:
        held.deleted = False
        session.flush()


def remove_role(session: Session, *, user_id: str, role_code: str) -> None:
    """Take a role away from a user (a tombstone, never a hard delete)."""
    role = session.scalars(select(Role).where(Role.code == role_code)).first()
    if role is None:
        raise AccountError(f"Unknown role {role_code}")
    held = session.scalars(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role.id)
    ).first()
    if held is not None:
        held.deleted = True
        session.flush()


def set_roles(session: Session, *, user_id: str, role_codes: list[str]) -> None:
    """Make the user hold exactly ``role_codes``: add the new ones, tombstone the rest."""
    wanted = set(role_codes)
    known = set(session.scalars(select(Role.code).where(Role.deleted.is_(False))))
    unknown = wanted - known
    if unknown:
        raise AccountError(f"Unknown role {sorted(unknown)[0]}")
    for code in sorted(wanted):
        assign_role(session, user_id=user_id, role_code=code)
    for code in set(role_codes_for(session, user_id)) - wanted:
        remove_role(session, user_id=user_id, role_code=code)


def set_role_permission(
    session: Session, *, role_code: str, permission: str, granted: bool
) -> None:
    if permission not in CATALOGUE:
        raise AccountError(f"Unknown permission {permission}")
    role = session.scalars(select(Role).where(Role.code == role_code)).first()
    if role is None:
        raise AccountError(f"Unknown role {role_code}")
    row = session.scalars(
        select(RolePermission).where(
            RolePermission.role_id == role.id, RolePermission.permission == permission
        )
    ).first()
    if row is None and granted:
        session.add(RolePermission(role_id=role.id, permission=permission))
    elif row is not None:
        row.deleted = not granted
    session.flush()


def permissions_for(session: Session, user_id: str) -> frozenset[str]:
    """Everything the user may do: the union of their roles. Inactive users may do nothing."""
    user = session.get(User, user_id)
    if user is None or not user.active or user.deleted:
        return frozenset()
    rows = session.scalars(
        select(RolePermission.permission)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(
            UserRole.user_id == user_id,
            UserRole.deleted.is_(False),
            RolePermission.deleted.is_(False),
        )
    )
    return frozenset(rows)


def role_codes_for(session: Session, user_id: str) -> list[str]:
    return list(
        session.scalars(
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id, UserRole.deleted.is_(False))
            .order_by(Role.code)
        )
    )


def principal_for(session: Session, user_id: str) -> Principal | None:
    """The authorisation view of a user, or ``None`` for an unknown or inactive user."""
    user = session.get(User, user_id)
    if user is None or not user.active or user.deleted:
        return None
    names = session.scalars(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id, UserRole.deleted.is_(False))
        .order_by(Role.name)
    )
    return Principal(
        user_id,
        permissions_for(session, user_id),
        name=user.full_name,
        roles=tuple(names),
        language=user.language,
    )
