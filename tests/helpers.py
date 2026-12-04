"""Test helpers for signing in. Every sign-in goes through the real login route."""

import re
from datetime import datetime

from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vshms.core import accounts, auth
from vshms.core.clock import INDIA
from vshms.core.permissions import CATALOGUE
from vshms.db import Base
from vshms.opd import demo_seed

PIN = "4821"  # synthetic
# Synthetic phrases, kept in constants so no literal sits next to a ``password=`` argument.
GOOD_PHRASE = "correct horse"
BAD_PHRASE = "nope nope nope"
LONG_PHRASE = "long enough phrase"
SHORT_PHRASE = "short"
ALL_PERMISSIONS = frozenset(CATALOGUE)


def fast_hasher() -> PasswordHasher:
    """The cheapest argon2 settings: tests do not need to be hard to guess, only to be real."""
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def make_user(
    app: FastAPI, *codes: str, username: str = "tester", pin: str = PIN, password: str = ""
) -> str:
    """A user whose own role holds exactly ``codes``. Returns the user id."""
    Base.metadata.create_all(app.state.engine)
    role_code = f"r-{username}"[:24]
    with app.state.session_factory() as session:
        if (
            session.scalars(
                accounts.select(accounts.Role).where(accounts.Role.code == role_code)
            ).first()
            is None
        ):
            session.add(accounts.Role(code=role_code, name="Tester"))
            session.flush()
        for code in CATALOGUE:
            accounts.set_role_permission(
                session, role_code=role_code, permission=code, granted=code in codes
            )
        user = accounts.create_user(
            session, username=username, full_name=f"Test {username}", role_codes=[role_code]
        )
        now = app.state.clock() if hasattr(app.state, "clock") else auth.system_clock()
        if pin:
            auth.set_pin(session, app.state.hasher, user, pin, now=now)
        if password:
            auth.set_password(session, app.state.hasher, user, password, now=now)
        session.commit()
        return user.id


def page_token(client: TestClient) -> str:
    """The CSRF token the current session shows on a page."""
    html = client.get("/login").text
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "the login page carries a CSRF token"
    return match.group(1)


def sign_in(client: TestClient, user_id: str, pin: str = PIN) -> None:
    """Sign in over HTTP and give the client the CSRF header an HTMX page would send."""
    token = page_token(client)
    digits = {f"pin{i + 1}": d for i, d in enumerate(pin)}
    response = client.post(
        "/login", data={"user": user_id, **digits}, headers={"X-CSRF-Token": token}
    )
    assert response.status_code == 303, response.text
    client.headers["X-CSRF-Token"] = page_token(client)


def signed_in_client(app: FastAPI, *codes: str, follow_redirects: bool = False) -> TestClient:
    """A client signed in as a user holding exactly ``codes`` (default: every permission)."""
    app.state.hasher = fast_hasher()
    user_id = make_user(app, *(codes or ALL_PERMISSIONS))
    client = TestClient(app, follow_redirects=follow_redirects)
    sign_in(client, user_id)
    return client


def restrict(app: FastAPI, *codes: str, username: str = "tester") -> None:
    """Change what the signed-in test user may do, from the next request on."""
    with app.state.session_factory() as session:
        for code in CATALOGUE:
            accounts.set_role_permission(
                session, role_code=f"r-{username}"[:24], permission=code, granted=code in codes
            )
        session.commit()


# 03-12-2026, 11:42 AM Indian time: the clock the reception tests run on.
IST_NOW = datetime(2026, 12, 3, 11, 42, tzinfo=INDIA)


def seed_opd(app: FastAPI, now: datetime = IST_NOW) -> None:
    """Fix the app's clock and fill its database with the synthetic OPD demo data."""
    Base.metadata.create_all(app.state.engine)
    app.state.clock = lambda: now
    with app.state.session_factory() as session:
        demo_seed.seed(session, now, "KM", "1")
        session.commit()


def save_bill(client: TestClient, **form: object) -> str:
    """Save an OPD bill through the real route and return its id (what its web address holds)."""
    data: dict[str, object] = {"uhid": "KM1-002871", "sid": ["cbc"], "qty": ["1"]}
    data.update(form)
    response = client.post("/billing", data=data)  # type: ignore[arg-type]
    assert response.status_code == 303, response.text
    return response.headers["location"].rsplit("/", 1)[1]
