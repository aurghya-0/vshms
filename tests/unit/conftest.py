"""Fixtures for unit tests: a temporary database with every table (synthetic data only)."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import vshms.admin.models
import vshms.billing.models
import vshms.opd.models
import vshms.patients.models
import vshms.pharmacy.models
import vshms.stock.models
import vshms.sync.device
import vshms.sync.inbox
import vshms.sync.outbox  # noqa: F401
from tests.helpers import IST_NOW
from vshms.config import Settings
from vshms.db import Base
from vshms.opd import demo_seed
from vshms.opd.reception import Reception
from vshms.stock import services
from vshms.stock.models import Store, StoreKind, Supplier


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A session on a temporary SQLite database with every table created."""
    from vshms.db import make_session_factory

    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as session:
        yield session


@pytest.fixture
def pharmacy(session: Session) -> Store:
    return services.create_store(session, code="PH1", name="Main pharmacy", kind=StoreKind.PHARMACY)


@pytest.fixture
def hospital_store(session: Session) -> Store:
    return services.create_store(session, code="HS1", name="General store", kind=StoreKind.HOSPITAL)


@pytest.fixture
def supplier(session: Session) -> Supplier:
    return services.create_supplier(session, name="Test Distributors", gstin="19AAAAA0000A1Z5")


@pytest.fixture
def store(session: Session, settings: Settings) -> Reception:
    """The reception desk over a seeded temporary database, clock fixed at 03-12-2026 11:42 IST."""
    Base.metadata.create_all(session.get_bind())
    demo_seed.seed(session, IST_NOW, "KM", "1")
    session.commit()
    return Reception(session, settings, lambda: IST_NOW)
