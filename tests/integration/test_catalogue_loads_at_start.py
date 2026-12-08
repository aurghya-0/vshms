"""The medicine catalogue loads in the background when the app starts (owner's decision,
08-12-2026), not at the first medicine search: that search used to start a load of the
quarter-million-row brand list, and a bill saved at the same moment failed."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.helpers import fast_hasher
from vshms.config import Settings
from vshms.db import Base
from vshms.main import create_app
from vshms.masters import catalogue
from vshms.masters.catalogue import DATASET
from vshms.masters.models import Dataset

REAL_LOAD = catalogue.load_in_background  # read at import, before the tests' stand-in


def test_the_catalogue_is_loaded_in_the_background_when_the_app_starts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalogue, "load_in_background", REAL_LOAD)  # tests turn it off
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.close_days = False
    Base.metadata.create_all(app.state.engine)  # the launcher upgrades the database first

    with TestClient(app):
        app.state.catalogue_loader.join(timeout=60)

    with app.state.session_factory() as session:
        loaded = session.scalars(select(Dataset).where(Dataset.name == DATASET)).first()
    app.state.engine.dispose()
    assert loaded is not None and loaded.checksum


def test_tests_can_start_the_app_without_loading_it(settings: Settings) -> None:
    app = create_app(settings)
    app.state.close_days = False
    app.state.load_catalogue = False

    with TestClient(app):
        assert app.state.catalogue_loader is None

    app.state.engine.dispose()
