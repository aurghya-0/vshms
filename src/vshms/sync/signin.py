"""First sign-in on a computer of an online install (docs/SYNC.md, "Sign-in", step 2).

The person types their username and password; the relay checks the password (this computer
never holds password hashes). A temporary password must then be changed, online. Last, the
person chooses a PIN for this computer, and signs in with it from then on, offline.

The person must already be on this computer (their ``core_user`` row arrives by sync), except
the hospital's first administrator, made by the provider with the hospital: on a computer that
doesn't have them yet, they are created here with the administrator role.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import accounts, audit
from vshms.sync import device
from vshms.sync.relay import RelayClient, RelayError


class FirstSignInError(Exception):
    """Refused; ``code`` is the relay's reason or a local one."""

    def __init__(self, code: str, until: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.until = until


@dataclass(frozen=True)
class Checked:
    user_id: str
    username: str
    must_change: bool
    change_ticket: str


def _local_user(session: Session, answer: dict[str, object]) -> accounts.User:
    user_id = str(answer["user_id"])
    username = str(answer["username"])
    user = session.get(accounts.User, user_id)
    if user is not None:
        if not user.active or user.deleted:
            raise FirstSignInError("inactive")
        return user
    if not answer.get("first_admin"):
        raise FirstSignInError("not_here_yet")
    # The first administrator is made here only once this computer has the hospital's records:
    # on a later computer they arrive by sync, with the hospital's own roles.
    enrolment = device.current(session)
    if enrolment is None or enrolment.pulled_at is None:
        raise FirstSignInError("not_here_yet")
    clash = session.scalars(
        select(accounts.User.id).where(accounts.User.username == username)
    ).first()
    if clash is not None:
        raise FirstSignInError("username_clash")
    if session.scalars(select(accounts.Role.id).limit(1)).first() is None:
        accounts.seed_default_roles(session)
    return accounts.create_user(
        session, username=username, full_name=str(answer["full_name"]), role_codes=["admin"],
        user_id=user_id,
    )  # fmt: skip


def check_password(
    session: Session, client: RelayClient, *, username: str, password: str, now: datetime
) -> Checked:
    """Ask the relay; on success make sure the person is on this computer. Does not commit."""
    if not username.strip() or not password:
        raise FirstSignInError("bad_request")
    try:
        answer = client.login(username=username.strip().lower(), password=password)
    except RelayError as error:
        raise FirstSignInError(error.code, str(error.detail.get("until", ""))) from error
    user = _local_user(session, answer)
    audit.record(
        session, action="login.password_online", now=now, actor_id=user.id, entity_type="user",
        entity_id=user.id, detail={"must_change": bool(answer.get("must_change"))},
    )  # fmt: skip
    return Checked(user.id, user.username, bool(answer.get("must_change")),
                   str(answer.get("change_ticket") or ""))  # fmt: skip


def change_temporary_password(
    client: RelayClient, *, username: str, ticket: str, new: str, repeated: str
) -> None:
    if new != repeated:
        raise FirstSignInError("mismatch")
    try:
        client.change_password(username=username, change_ticket=ticket, new_password=new)
    except RelayError as error:
        raise FirstSignInError(error.code, str(error.detail.get("until", ""))) from error
