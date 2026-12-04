"""Database engine, session factory and the declarative base for all models.

The engine and session factory belong to the app (``app.state``), not to module
globals, so every test can run against its own throwaway database.

The session factory carries the sync capture events (HLC stamping, outbox, rejecting bulk
updates on syncable tables): see vshms.sync.outbox.
SQLCipher encryption is added by task C2.
"""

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


def make_engine(settings: Settings) -> Engine:
    url = settings.resolved_database_url
    if url.startswith("sqlite"):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False})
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

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    clock = clock or HybridClock(device_id or "0")
    install_capture(factory, clock=clock, site_id=site_id, device_id=device_id)
    return factory


def get_session(request: Request) -> Iterator[Session]:
    """FastAPI dependency: one session per request. Services commit explicitly."""
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session
