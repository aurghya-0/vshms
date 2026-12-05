"""The ``vshms`` command: maintenance commands run from a terminal.

uv run vshms setup-env        ask a few questions and write the .env settings file (first start)
uv run vshms create-admin     first-run setup: the default roles and the first administrator
uv run vshms set-pin NAME     set (or reset) a person's 4-digit PIN (for example a locked-out admin)
uv run vshms audit verify     check the audit log's hash chain
uv run vshms backup           snapshot into <data folder>/backups (and tidy old ones)
uv run vshms backup --to F    snapshot into folder F, for example a USB drive
uv run vshms verify-backup X  check a snapshot against its checksum and for damage
uv run vshms restore X        replace the database with snapshot X (close the app first)
"""

import argparse
import contextlib
import getpass
import sys
from collections.abc import Callable
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from vshms import envfile
from vshms.config import Settings, get_settings
from vshms.core import accounts, audit, auth, backup
from vshms.core.clock import system_clock
from vshms.db import make_engine, make_session_factory
from vshms.masters import loader
from vshms.masters.models import Dataset


def audit_verify(session: Session) -> int:
    result = audit.verify_chain(session)
    if result.ok:
        print(f"Audit log OK: {result.checked} events, chain intact.")
        return 0
    print(f"AUDIT LOG PROBLEM at event {result.bad_seq}: {result.reason}.", file=sys.stderr)
    return 1


def create_admin(
    session: Session, hasher: PasswordHasher, *, username: str, full_name: str, pin: str
) -> int:
    if auth.has_users(session):
        print("Setup has already been done: users exist. Use set-pin to reset a PIN.",
              file=sys.stderr)  # fmt: skip
        return 1
    try:
        auth.create_admin(
            session, hasher, username=username, full_name=full_name, pin=pin,
            now=system_clock(),
        )  # fmt: skip
    except (accounts.AccountError, auth.AuthError) as error:
        print(f"Not created: {error}.", file=sys.stderr)
        session.rollback()
        return 1
    session.commit()
    print(
        f"Administrator {username.strip().lower()} created. Open the app and sign in with the PIN."
    )
    return 0


def set_secret(
    session: Session, hasher: PasswordHasher, *, username: str, kind: str, value: str
) -> int:
    """Set a person's ``pin`` (audited; done at the console, so no actor). ``password`` is kept
    for the cloud relay; the local app signs in with a PIN only."""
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
    pin_row = accounts.device_pin(session, user.id)
    pin_row.failures = 0
    pin_row.locked_until = None  # a reset also lifts a lockout on this computer
    session.commit()
    print(f"The {kind} for {user.username} is set.")
    return 0


def _ask(prompt: str) -> str:
    first = getpass.getpass(prompt)
    if first != getpass.getpass("Type it again: "):
        raise SystemExit("The two entries differ. Nothing was changed.")
    return first


def _audit_after(settings: Settings, action: str, detail: dict[str, str | int]) -> None:
    """Record a backup event in the database's audit log, when it has one."""
    engine = make_engine(settings)
    try:
        with make_session_factory(engine)() as session, contextlib.suppress(OperationalError):
            # OperationalError: a database with no audit table yet (not migrated) has no log.
            audit.record(session, action=action, now=system_clock(), detail=detail)
            session.commit()
    finally:
        engine.dispose()


def backup_now(settings: Settings, *, to: str | None) -> int:
    try:
        db_path = backup.sqlite_path(settings.resolved_database_url)
        if to:
            snapshot = backup.create_snapshot(
                db_path, Path(to), now=system_clock(), key=settings.database_key
            )
        else:
            snapshot = backup.create_snapshot(
                db_path, settings.backup_dir, now=system_clock(), key=settings.database_key
            )
            backup.rotate(
                settings.backup_dir,
                hourly=settings.backup_hourly_keep,
                daily=settings.backup_daily_keep,
            )
    except backup.BackupError as error:
        print(f"Backup failed: {error}", file=sys.stderr)
        return 1
    print(f"Backup saved: {snapshot.path} ({snapshot.size_bytes:,} bytes).")
    if to:
        _audit_after(settings, "backup.exported", {"file": snapshot.path.name})
    return 0


def verify_backup(path: str, key: str = "") -> int:
    try:
        snapshot = backup.verify_snapshot(Path(path), key=key)
    except backup.BackupError as error:
        print(f"NOT SAFE TO RESTORE: {error}", file=sys.stderr)
        return 1
    print(f"Backup OK: made {snapshot.created_at:%d-%m-%Y %H:%M} UTC, checksum matches.")
    return 0


def restore_backup(settings: Settings, path: str, *, assume_yes: bool) -> int:
    try:
        snapshot = backup.verify_snapshot(Path(path), key=settings.database_key)
        db_path = backup.sqlite_path(settings.resolved_database_url)
        if not assume_yes:
            answer = input(
                f"Replace the database at {db_path} with the backup made "
                f"{snapshot.created_at:%d-%m-%Y %H:%M} UTC? The current one is kept aside. [y/N] "
            )
            if answer.strip().lower() not in {"y", "yes"}:
                print("Nothing was changed.")
                return 1
        aside = backup.restore(
            snapshot.path, db_path, now=system_clock(), key=settings.database_key
        )
    except backup.BackupError as error:
        print(f"Restore refused: {error}", file=sys.stderr)
        return 1
    print("Restored." + (f" The previous database is kept as {aside}." if aside else ""))
    _audit_after(settings, "backup.restored", {"file": snapshot.path.name})
    return 0


SAMPLE_PINCODES = Path(loader.__file__).with_name("samples") / "pincodes_sample.csv"


def masters_load(
    session: Session, dataset: str, *, file: str | None, source: str, licence: str
) -> int:
    try:
        if dataset == "sample-pincodes":
            result = loader.load_file(
                session, "pincodes", SAMPLE_PINCODES, now=system_clock(),
                source="VSHMS development sample (synthetic)", licence="Not real data",
            )  # fmt: skip
        else:
            if not file:
                raise loader.MastersError("Give the file to load with --file.")
            result = loader.load_file(
                session, dataset, Path(file), source=source, licence=licence, now=system_clock()
            )
    except loader.MastersError as error:
        session.rollback()
        print(f"Not loaded: {error}", file=sys.stderr)
        return 1
    session.commit()
    print(
        f"Loaded {dataset}: {result.inserted} added, {result.updated} updated, "
        f"{result.unchanged} unchanged."
    )
    return 0


def masters_list(session: Session) -> int:
    rows = session.scalars(select(Dataset).order_by(Dataset.name)).all()
    if not rows:
        print("No reference data is loaded yet.")
    for row in rows:
        print(f"{row.name}: {row.row_count} rows, loaded {row.loaded_at:%d-%m-%Y}; "
              f"source: {row.source}; licence: {row.licence}")  # fmt: skip
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vshms")
    commands = parser.add_subparsers(dest="command", required=True)
    audit_cmd = commands.add_parser("audit", help="audit log tools")
    audit_sub = audit_cmd.add_subparsers(dest="action", required=True)
    audit_sub.add_parser("verify", help="check the hash chain")
    env_cmd = commands.add_parser("setup-env", help="ask questions and write the .env file")
    env_cmd.add_argument("--path", default=".env", help="where to write it (default .env)")
    admin_cmd = commands.add_parser("create-admin", help="first-run setup")
    admin_cmd.add_argument("--username", required=True)
    admin_cmd.add_argument("--name", required=True, help="full name, as shown on screen")
    pin_cmd = commands.add_parser("set-pin", help="set or reset a person's 4-digit PIN")
    pin_cmd.add_argument("username")
    backup_cmd = commands.add_parser("backup", help="take a snapshot of the database")
    backup_cmd.add_argument("--to", help="a folder to save into, for example a USB drive")
    verify_cmd = commands.add_parser("verify-backup", help="check a snapshot")
    verify_cmd.add_argument("file")
    restore_cmd = commands.add_parser("restore", help="replace the database with a snapshot")
    restore_cmd.add_argument("file")
    restore_cmd.add_argument("--yes", action="store_true", help="do not ask first")
    masters_cmd = commands.add_parser("masters", help="reference data (PIN codes, drugs, tests)")
    masters_sub = masters_cmd.add_subparsers(dest="action", required=True)
    load_cmd = masters_sub.add_parser("load", help="load a dataset from a CSV file")
    load_cmd.add_argument("dataset", help="pincodes, drugs, labtests or sample-pincodes")
    load_cmd.add_argument("--file")
    load_cmd.add_argument("--source", default="")
    load_cmd.add_argument("--licence", default="")
    masters_sub.add_parser("list", help="show what is loaded")
    args = parser.parse_args(argv)

    if args.command == "setup-env":  # runs before the settings exist, so it reads none
        return envfile.setup_env(Path(args.path))
    # These work on the database file itself, so they must not hold it open through an engine.
    if args.command == "backup":
        return backup_now(get_settings(), to=args.to)
    if args.command == "verify-backup":
        return verify_backup(args.file, get_settings().database_key)
    if args.command == "restore":
        return restore_backup(get_settings(), args.file, assume_yes=args.yes)

    engine = make_engine(get_settings())
    try:
        with make_session_factory(engine)() as session:
            hasher = auth.new_hasher()
            if args.command == "audit":
                return audit_verify(session)
            if args.command == "masters":
                if args.action == "list":
                    return masters_list(session)
                return masters_load(
                    session, args.dataset, file=args.file, source=args.source,
                    licence=args.licence,
                )  # fmt: skip
            if args.command == "create-admin":
                return create_admin(
                    session, hasher, username=args.username, full_name=args.name,
                    pin=_ask("Choose a 4-digit PIN: "),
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
