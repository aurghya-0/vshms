"""Sign-in (task B3): PIN checks, lockout, the signed-in session and CSRF tokens.

On a hospital computer everyone signs in by choosing their name and typing a 4-digit PIN; there
are no passwords on the local app. (Password hashing and checking stay here for the cloud relay,
which is reached over the internet and will need more than a PIN.) PINs and passwords are stored
only as argon2 hashes. Five wrong tries in a row lock the account for a while. Every sign-in,
failure, lockout and sign-out is written to the audit log.

The service functions here take a ``Session`` and a hasher and never touch the request, so they
are easy to test. They do **not** commit: a failed attempt changes the failure counter and writes
an audit event, and the caller must commit that too before answering.

The hasher is created by ``create_app`` and kept on ``app.state`` (CLAUDE.md rule 10).
"""

import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import accounts, audit
from vshms.core.clock import Clock, system_clock
from vshms.core.permissions import Principal

PIN_LENGTH = 4
MIN_PASSWORD_LENGTH = 8
# Five wrong tries lock the account (docs/TASKS.md B3). The lock time is a workflow default,
# not a legal value.
MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=15)
SESSION_COOKIE = "vshms_session"
SESSION_KEY_FILE = "session.key"
CSRF_HEADER = "x-csrf-token"
CSRF_FIELD = "csrf_token"
CSRF_DETAIL = "csrf"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Checked even with no session cookie: no one is signed in when these are used.
ALWAYS_CHECKED = frozenset({"/login", "/login/setup", "/first-start"})


class AuthError(Exception):
    """A password or PIN could not be set (too short, wrong shape)."""


class SignInError(Exception):
    """A sign-in was refused. ``reason`` is ``wrong``, ``locked`` or ``unknown``."""

    def __init__(
        self, reason: str, *, attempts_left: int = 0, locked_until: datetime | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.attempts_left = attempts_left
        self.locked_until = locked_until


def new_hasher() -> PasswordHasher:
    return PasswordHasher()  # argon2id with the library's current defaults


def _hash(hasher: PasswordHasher, secret: str) -> str:
    return hasher.hash(secret)


def _matches(hasher: PasswordHasher, stored: str, secret: str) -> bool:
    if not stored:
        return False
    try:
        return hasher.verify(stored, secret)
    except (VerificationError, InvalidHashError):
        return False


def _aware(moment: datetime) -> datetime:
    """SQLite hands datetimes back without a zone; everything stored here is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


# ---- setting secrets ---------------------------------------------------------------------------


def set_password(
    session: Session,
    hasher: PasswordHasher,
    user: accounts.User,
    password: str,
    *,
    now: datetime,
    actor_id: str = "",
) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"A password needs at least {MIN_PASSWORD_LENGTH} characters")
    user.password_hash = _hash(hasher, password)
    audit.record(
        session, action="user.password_set", now=now, actor_id=actor_id,
        entity_type="user", entity_id=user.id,
    )  # fmt: skip


def is_guessable_pin(pin: str) -> bool:
    """All one digit (0000) or a running sequence up or down (1234, 6543): the first guesses
    anyone tries. Four digits are already the weak point of a shared computer."""
    steps = {int(b) - int(a) for a, b in pairwise(pin)}
    return len(steps) == 1 and steps <= {-1, 0, 1}


def set_pin(
    session: Session,
    hasher: PasswordHasher,
    user: accounts.User,
    pin: str,
    *,
    now: datetime,
    actor_id: str = "",
) -> None:
    if not (pin.isascii() and pin.isdigit() and len(pin) == PIN_LENGTH):
        raise AuthError(f"A PIN is exactly {PIN_LENGTH} digits")
    if is_guessable_pin(pin):
        raise AuthError("That PIN is too easy to guess. Avoid repeated or running digits")
    pin_row = accounts.device_pin(session, user.id)
    pin_row.pin_hash = _hash(hasher, pin)
    pin_row.failures = 0
    pin_row.locked_until = None  # a new PIN also lifts a lockout
    audit.record(
        session, action="user.pin_set", now=now, actor_id=actor_id,
        entity_type="user", entity_id=user.id,
    )  # fmt: skip


def create_admin(
    session: Session,
    hasher: PasswordHasher,
    *,
    username: str,
    full_name: str,
    pin: str,
    now: datetime,
) -> accounts.User:
    """First-run setup: make the default roles and the first administrator, who signs in with
    ``pin`` like everyone else."""
    accounts.seed_default_roles(session)
    user = accounts.create_user(
        session, username=username, full_name=full_name, role_codes=["admin"]
    )
    set_pin(session, hasher, user, pin, now=now)
    audit.record(
        session, action="user.created", now=now, entity_type="user", entity_id=user.id,
        detail={"role": "admin", "via": "setup"},
    )  # fmt: skip
    return user


# ---- signing in --------------------------------------------------------------------------------


def _attempt(
    session: Session,
    hasher: PasswordHasher,
    user: accounts.User | None,
    secret: str,
    *,
    method: str,
    now: datetime,
    success_action: str = "login.success",
) -> accounts.User:
    def fail(reason: str, actor: str = "") -> None:
        audit.record(
            session, action="login.failed", now=now, actor_id=actor, entity_type="user",
            entity_id=actor, detail={"method": method, "reason": reason},
        )  # fmt: skip

    if user is None or not user.active or user.deleted:
        hasher.hash(secret)  # an unknown name takes as long to refuse as a wrong password
        fail("unknown")
        raise SignInError("unknown")
    # Wrong tries and the lockout are counted per computer, for PINs and passwords alike.
    pin_row = accounts.device_pin(session, user.id)
    if pin_row.locked_until is not None and _aware(pin_row.locked_until) > now:
        fail("locked", user.id)
        raise SignInError("locked", locked_until=_aware(pin_row.locked_until))
    stored = pin_row.pin_hash if method == "pin" else user.password_hash
    if not _matches(hasher, stored, secret):
        pin_row.failures = (pin_row.failures or 0) + 1
        if pin_row.failures >= MAX_FAILURES:
            pin_row.failures = 0
            pin_row.locked_until = now + LOCKOUT
            audit.record(
                session, action="login.locked", now=now, actor_id=user.id, entity_type="user",
                entity_id=user.id, detail={"method": method},
            )  # fmt: skip
            raise SignInError("locked", locked_until=pin_row.locked_until)
        fail("wrong", user.id)
        raise SignInError("wrong", attempts_left=MAX_FAILURES - pin_row.failures)
    pin_row.failures = 0
    pin_row.locked_until = None
    audit.record(
        session, action=success_action, now=now, actor_id=user.id, entity_type="user",
        entity_id=user.id, detail={"method": method},
    )  # fmt: skip
    return user


def change_own_pin(
    session: Session,
    hasher: PasswordHasher,
    *,
    user_id: str,
    current: str,
    new: str,
    now: datetime,
) -> accounts.User:
    """A person changes their own PIN. The current PIN is checked like a sign-in, so wrong
    guesses count towards the lockout. Raises ``SignInError`` for a wrong current PIN and
    ``AuthError`` for an unusable new one; the caller commits either way (the failure count)."""
    user = _attempt(session, hasher, session.get(accounts.User, user_id), current, method="pin",
                    now=now, success_action="user.pin_checked")  # fmt: skip
    if new == current:
        raise AuthError("Choose a PIN different from the current one")
    set_pin(session, hasher, user, new, now=now, actor_id=user.id)
    return user


def sign_in_pin(
    session: Session, hasher: PasswordHasher, *, user_id: str, pin: str, now: datetime
) -> accounts.User:
    user = session.get(accounts.User, user_id)
    return _attempt(session, hasher, user, pin, method="pin", now=now)


def sign_in_password(
    session: Session, hasher: PasswordHasher, *, username: str, password: str, now: datetime
) -> accounts.User:
    user = session.scalars(
        select(accounts.User).where(accounts.User.username == username.strip().lower())
    ).first()
    return _attempt(session, hasher, user, password, method="password", now=now)


def sign_out(session: Session, *, user_id: str, now: datetime) -> None:
    audit.record(
        session, action="logout", now=now, actor_id=user_id, entity_type="user", entity_id=user_id
    )


def people_with_pin(session: Session) -> list[Principal]:
    """The people the quick-switch screen offers: active users who have a PIN."""
    ids = session.scalars(
        select(accounts.User.id)
        .join(accounts.DevicePin, accounts.DevicePin.user_id == accounts.User.id)
        .where(
            accounts.User.active.is_(True),
            accounts.User.deleted.is_(False),
            accounts.DevicePin.pin_hash != "",
        )
        .order_by(accounts.User.full_name)
    )
    people = (accounts.principal_for(session, uid) for uid in ids)
    return [p for p in people if p is not None]


def has_users(session: Session) -> bool:
    return session.scalars(select(accounts.User.id).limit(1)).first() is not None


# ---- the session secret ------------------------------------------------------------------------


def load_session_secret(data_dir: Path) -> str:
    """The key that signs session cookies. Made on first run and kept in the data folder, so a
    restart does not sign everyone out and nothing secret lives in the source code."""
    path = data_dir / SESSION_KEY_FILE
    if path.exists():
        value = path.read_text(encoding="ascii").strip()
        if len(value) >= 32:
            return value
    data_dir.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(value)
    return value


# ---- the signed-in session ---------------------------------------------------------------------
# The browser holds a signed cookie with: uid (who), seen (last activity, epoch seconds), csrf
# (this session's CSRF token) and locked (who was signed in when the screen locked).


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def start_session(request: Request, user_id: str, now: datetime) -> None:
    """Sign in. The session is rebuilt so a token or cookie from before sign-in is useless."""
    request.session.clear()
    request.session["uid"] = user_id
    request.session["seen"] = int(now.timestamp())
    request.session["csrf"] = secrets.token_urlsafe(32)
    request.state.principal = None


def end_session(request: Request) -> None:
    request.session.clear()
    request.state.principal = None


def locked_user_id(request: Request) -> str:
    value = request.session.get("locked", "")
    return value if isinstance(value, str) else ""


def _now(request: Request) -> datetime:
    clock: Clock = getattr(request.app.state, "clock", system_clock)
    return clock()


def session_authenticator(request: Request) -> Principal | None:
    """The ``app.state.authenticate`` for real use: who is signed in on this request.

    A session idle for longer than ``Settings.idle_lock_minutes`` locks: the person is signed out
    but remembered, so the sign-in screen can offer their PIN first.
    """
    if "session" not in request.scope:
        return None
    cached = getattr(request.state, "principal", None)
    if isinstance(cached, Principal):
        return cached
    uid = request.session.get("uid")
    seen = request.session.get("seen")
    if not isinstance(uid, str) or not isinstance(seen, int):
        return None
    now = _now(request)
    idle = timedelta(minutes=request.app.state.settings.idle_lock_minutes)
    if now - datetime.fromtimestamp(seen, UTC) > idle:
        request.session.pop("uid", None)
        request.session.pop("seen", None)
        request.session["locked"] = uid
        return None
    with request.app.state.session_factory() as session:
        principal = accounts.principal_for(session, uid)
    if principal is None:  # deactivated since they signed in
        request.session.clear()
        return None
    request.session["seen"] = int(now.timestamp())
    request.state.principal = principal
    return principal


# ---- CSRF --------------------------------------------------------------------------------------


async def csrf_protect(request: Request) -> None:
    """Reject an unsafe request that does not carry this session's CSRF token.

    HTMX sends it in the ``X-CSRF-Token`` header; a plain form carries it in a hidden field.
    A browser only attaches a session cookie it already holds, so a request with no session
    cookie has no ambient credential to abuse and is left to the sign-in check, except sign-in
    itself, which is always checked (an attacker must not be able to sign a victim in as someone
    else), the first administrator's setup (a web page must not be able to make one), and the
    first-start questions (a web page must not be able to write this computer's
    settings).
    """
    if request.method not in UNSAFE_METHODS:
        return
    if SESSION_COOKIE not in request.cookies and request.url.path not in ALWAYS_CHECKED:
        return
    expected = request.session.get("csrf")
    sent = request.headers.get(CSRF_HEADER, "")
    if not sent and "form" in request.headers.get("content-type", ""):
        value = (await request.form()).get(CSRF_FIELD)
        sent = value if isinstance(value, str) else ""
    if not isinstance(expected, str) or not sent or not hmac.compare_digest(expected, sent):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CSRF_DETAIL)
