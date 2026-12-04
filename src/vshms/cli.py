"""The ``vshms`` command: maintenance commands run from a terminal.

    uv run vshms create-admin     first-run setup: the default roles and the first administrator
    uv run vshms set-pin NAME     set (or reset) a person's 4-digit PIN
    uv run vshms set-password NAME  set (or reset) a person's password
    uv run vshms audit verify     check the audit log's hash chain

Backup and restore commands are added by their own tasks.
"""

import argparse
import getpass
import sys
from collections.abc import Callable

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.config import get_settings
from vshms.core import accounts, audit, auth
from vshms.core.clock import system_clock
from vshms.db import make_engine, make_session_factory


def audit_verify(session: Session) -> int:
    result = audit.verify_chain(session)
    if result.ok:
        print(f"Audit log OK: {result.checked} events, chain intact.")
        return 0
    print(f"AUDIT LOG PROBLEM at event {result.bad_seq}: {result.reason}.", file=sys.stderr)
    return 1


def create_admin(
    session: Session, hasher: PasswordHasher, *, username: str, full_name: str, password: str
) -> int:
    if auth.has_users(session):
        print("Setup has already been done: users exist. Use set-password to reset one.",
              file=sys.stderr)  # fmt: skip
        return 1
    try:
        auth.create_admin(
            session, hasher, username=username, full_name=full_name, password=password,
            now=system_clock(),
        )  # fmt: skip
    except (accounts.AccountError, auth.AuthError) as error:
        print(f"Not created: {error}.", file=sys.stderr)
        session.rollback()
        return 1
    session.commit()
    print(f"Administrator {username.strip().lower()} created. Open the app and sign in.")
    return 0


def set_secret(
    session: Session, hasher: PasswordHasher, *, username: str, kind: str, value: str
) -> int:
    """Set a person's ``pin`` or ``password`` (audited; done at the console, so no actor)."""
    user = session.scalars(
        select(accounts.User).where(accounts.User.username == username.strip().lower())
    ).first()
    if user is None:
        print(f"No user called {username}.", file=sys.stderr)
        return 1
    setter: Callable[..., None] = auth.set_pin if kind == "pin" else auth.set_password
    try:
        setter(session, hasher, user, value, now=system_clock())
    except auth.AuthError as error:
        print(f"Not changed: {error}.", file=sys.stderr)
        session.rollback()
        return 1
    user.pin_failures = 0
    user.pin_locked_until = None  # a reset also lifts a lockout
    session.commit()
    print(f"The {kind} for {user.username} is set.")
    return 0


def _ask(prompt: str) -> str:
    first = getpass.getpass(prompt)
    if first != getpass.getpass("Type it again: "):
        raise SystemExit("The two entries differ. Nothing was changed.")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vshms")
    commands = parser.add_subparsers(dest="command", required=True)
    audit_cmd = commands.add_parser("audit", help="audit log tools")
    audit_sub = audit_cmd.add_subparsers(dest="action", required=True)
    audit_sub.add_parser("verify", help="check the hash chain")
    admin_cmd = commands.add_parser("create-admin", help="first-run setup")
    admin_cmd.add_argument("--username", required=True)
    admin_cmd.add_argument("--name", required=True, help="full name, as shown on screen")
    for kind in ("pin", "password"):
        sub = commands.add_parser(f"set-{kind}", help=f"set a person's {kind}")
        sub.add_argument("username")
    args = parser.parse_args(argv)

    engine = make_engine(get_settings())
    try:
        with make_session_factory(engine)() as session:
            hasher = auth.new_hasher()
            if args.command == "audit":
                return audit_verify(session)
            if args.command == "create-admin":
                return create_admin(
                    session, hasher, username=args.username, full_name=args.name,
                    password=_ask("Choose a password: "),
                )  # fmt: skip
            kind = args.command.removeprefix("set-")
            return set_secret(
                session, hasher, username=args.username, kind=kind,
                value=_ask(f"New {kind}: "),
            )  # fmt: skip
    finally:
        engine.dispose()
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
