import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fake_relay import HOSPITAL_PHRASE, FakeRelay
from tests.helpers import fast_hasher
from vshms.config import Settings
from vshms.db import Base
from vshms.main import create_app


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark everything under tests/integration/ as an integration test."""
    for item in items:
        if "tests/integration/" in item.path.as_posix():
            item.add_marker(pytest.mark.integration)


# ---- an online install connected to the fake relay (docs/SYNC.md) -------------------------------


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay()


@pytest.fixture
def online(tmp_path: Path, relay: FakeRelay) -> Iterator[FastAPI]:
    settings = Settings(data_dir=tmp_path / "data", debug=True, cloud_url=relay.url,
                        hospital_code="TST")  # fmt: skip
    app = create_app(settings)
    app.state.hasher = fast_hasher()
    app.state.relay_transport = relay.transport()
    Base.metadata.create_all(app.state.engine)
    client = TestClient(app, follow_redirects=False)
    page = client.get("/connect").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token is not None
    client.post("/connect", data={"csrf_token": token.group(1), "hospital": "TST",
                                  "password": HOSPITAL_PHRASE, "label": "Test PC"})  # fmt: skip
    yield app
    app.state.engine.dispose()
