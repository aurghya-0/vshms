"""Fixtures for stock and pharmacy tests (synthetic data only)."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import vshms.pharmacy.models
import vshms.stock.models  # noqa: F401
from vshms.db import Base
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
