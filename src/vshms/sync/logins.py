"""Staff passwords and the hospital's computers, for administrators of an online install
(docs/SYNC.md, part 4). Each change goes to the relay at once and needs the internet; the
administrator confirms it with their own password, which the relay checks. Whether they may
manage staff is checked here, by the route's permission, before anything is sent.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from vshms.core import accounts, audit
from vshms.core.clock import INDIA
from vshms.sync import device
from vshms.sync.relay import RelayClient, RelayError


class LoginError(Exception):
    def __init__(self, code: str, until: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.until = until


@dataclass(frozen=True)
class Computer:
    id: str
    label: str
    site_code: str
    site_name: str
    code: str
    enrolled_at: datetime | None
    last_seen_at: datetime | None
    revoked: bool
    this_one: bool


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)).astimezone(INDIA) if value else None
    except ValueError:
        return None


def _call_failed(session: Session, error: RelayError, now: datetime) -> LoginError:
    if error.code == "device_revoked":
        mark_revoked(session, now)
    return LoginError(error.code, str(error.detail.get("until", "")))


def mark_revoked(session: Session, now: datetime) -> None:
    """The relay no longer accepts this computer's token. Work goes on; sync stops."""
    enrolment = device.current(session)
    if enrolment is not None and enrolment.revoked_at is None:
        enrolment.revoked_at = now
        audit.record(session, action="sync.revoked", now=now, entity_type="device",
                     entity_id=enrolment.device_id)  # fmt: skip


def set_temporary_password(
    session: Session, client: RelayClient, *, actor: accounts.User, actor_password: str,
    user: accounts.User, temporary: str, now: datetime,
) -> None:  # fmt: skip
    """Give ``user`` a temporary password on the relay. Does not commit."""
    if not actor_password or not temporary:
        raise LoginError("bad_request")
    try:
        client.set_login(actor=actor.username, actor_password=actor_password, user_id=user.id,
                         username=user.username, full_name=user.full_name,
                         temporary_password=temporary)  # fmt: skip
    except RelayError as error:
        raise _call_failed(session, error, now) from error
    audit.record(session, action="user.temporary_password", now=now, actor_id=actor.id,
                 entity_type="user", entity_id=user.id)  # fmt: skip


def computers(session: Session, client: RelayClient, now: datetime) -> list[Computer]:
    try:
        answer = client.devices()
    except RelayError as error:
        raise _call_failed(session, error, now) from error
    mine = str(answer.get("this_device", ""))
    return [
        Computer(
            str(d["id"]),
            str(d["label"]),
            str(d["site"]),
            str(d.get("site_name") or ""),
            str(d["code"]),
            _when(d.get("enrolled_at")),
            _when(d.get("last_seen_at")),
            d.get("revoked_at") is not None,
            d["id"] == mine,
        )
        for d in answer.get("devices", [])
    ]


def revoke(
    session: Session, client: RelayClient, *, actor: accounts.User, actor_password: str,
    device_id: str, now: datetime,
) -> None:  # fmt: skip
    if not actor_password:
        raise LoginError("bad_request")
    try:
        client.revoke(actor=actor.username, actor_password=actor_password, device_id=device_id)
    except RelayError as error:
        raise _call_failed(session, error, now) from error
    audit.record(session, action="sync.device_revoked", now=now, actor_id=actor.id,
                 entity_type="device", entity_id=device_id)  # fmt: skip
    enrolment = device.current(session)
    if enrolment is not None and enrolment.device_id == device_id:
        mark_revoked(session, now)
