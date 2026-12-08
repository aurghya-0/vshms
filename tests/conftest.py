"""Shared fixtures. Every test gets its own data directory and SQLite database."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.helpers import fast_hasher
from vshms.config import Settings
from vshms.db import make_engine, make_session_factory
from vshms.main import create_app


@pytest.fixture(autouse=True)
def no_settings_from_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's own .env in the project folder, or VSHMS_ variables in their shell, must not
    change what a test sees (a device code "MAIN" there once failed 90 tests). A test that needs
    a settings file passes it explicitly (``Settings(_env_file=...)``) or sets variables itself."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for key in [key for key in os.environ if key.startswith("VSHMS_")]:
        monkeypatch.delenv(key)


SAMPLE_BRANDS = Path(__file__).resolve().parent / "fixtures" / "brands.csv.gz"


@pytest.fixture(autouse=True)
def small_medicine_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped generics and five made-up brands, not the quarter of a million shipped
    brands, which take some seconds to load into each test's database. The shipped brand file
    has its own test (tests/unit/masters/test_brand_catalogue.py)."""
    from vshms.masters import catalogue

    monkeypatch.setattr(catalogue, "DATA_FILES", (catalogue.DATA_FILE, SAMPLE_BRANDS))
    # No catalogue load on its own thread beside a test, whichever way the test builds its app
    # (tests/integration/test_catalogue_loads_at_start.py puts the real one back).
    monkeypatch.setattr(catalogue, "load_in_background", lambda *args, **kwargs: None)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings pointing at a throwaway data directory. Never touches ~/.vshms."""
    return Settings(data_dir=tmp_path / "data", debug=True, site_code="KM")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    engine = make_engine(settings)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A session on a real (temporary) SQLite database, for unit tests of services."""
    with make_session_factory(engine)() as session:
        yield session


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.close_days = False  # no closing thread writing beside the test (see main._lifespan)
    yield app
    app.state.engine.dispose()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client
