"""Database engine, session factory and the declarative base for all models.

The engine and session factory belong to the app (``app.state``), not to module
globals, so every test can run against its own throwaway database.

The session factory carries the sync capture events (HLC stamping, outbox, rejecting bulk
updates on syncable tables): see vshms.sync.outbox.
With ``Settings.database_key`` the SQLite file is encrypted with SQLCipher (task C2).
"""

import sqlite3
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from vshms.config import Settings

if TYPE_CHECKING:
    from vshms.core.hlc import HybridClock


class Base(DeclarativeBase):
    """Declarative base for every VSHMS model."""


def _set_sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=FULL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def sqlite_driver(key: str = "") -> Any:
    """The DB-API module to use: plain ``sqlite3``, or ``sqlcipher3`` when a key is set."""
    if not key:
        return sqlite3
    try:
        import sqlcipher3  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except ImportError as error:
        raise RuntimeError(
            "An encryption key is set but SQLCipher is not installed: uv sync --extra encrypted"
        ) from error
    return sqlcipher3


def _apply_key(connection: Any, key: str) -> None:
    # ``key`` is validated as 64 hex digits by Settings, so it cannot carry SQL.
    if not (len(key) == 64 and all(c in "0123456789abcdefABCDEF" for c in key)):
        raise ValueError("The database key must be 64 hex characters")
    connection.execute(f"PRAGMA key = \"x'{key}'\"")


def raw_connect(target: str, key: str = "", **kwargs: Any) -> Any:
    """A plain DB-API connection (for backup and restore), encrypted when ``key`` is set."""
    connection = sqlite_driver(key).connect(target, **kwargs)
    if key:
        _apply_key(connection, key)
    return connection


def make_engine(settings: Settings) -> Engine:
    url = settings.resolved_database_url
    if url.startswith("sqlite"):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        key = settings.database_key
        extra: dict[str, Any] = {"module": sqlite_driver(key)} if key else {}
        engine = create_engine(url, connect_args={"check_same_thread": False}, **extra)
        if key:  # first, before any other statement touches the file
            event.listen(engine, "connect", lambda conn, _record: _apply_key(conn, key))
        event.listen(engine, "connect", _set_sqlite_pragmas)
        return engine
    return create_engine(url, pool_pre_ping=True)


def make_session_factory(
    engine: Engine,
    *,
    site_id: str = "",
    device_id: str = "",
    clock: "HybridClock | None" = None,
) -> sessionmaker[Session]:
    """The session factory, with outbox capture attached (see vshms.sync.outbox)."""
    from vshms.core.hlc import HybridClock
    from vshms.sync.outbox import install_capture

    clock = clock or HybridClock(device_id or "0")
    # What every session can ask: which branch and computer it writes for (see this_site).
    info = {"site_id": site_id, "device_id": device_id or clock.device}
    factory = sessionmaker(bind=engine, expire_on_commit=False, info=info)
    install_capture(factory, clock=clock, site_id=site_id, device_id=device_id)
    return factory


def this_site(session: Session) -> str:
    """The branch this session's new rows belong to (their ``site_id``)."""
    return str(session.info.get("site_id", ""))


def this_device(session: Session) -> str:
    """The computer this session's new rows come from (their ``device_id``)."""
    return str(session.info.get("device_id", ""))


def get_session(request: Request) -> Iterator[Session]:
    """FastAPI dependency: one session per request. Services commit explicitly."""
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session
