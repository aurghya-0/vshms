from datetime import datetime

import pytest

from vshms.ui.demo import DemoStore

NOW = datetime(2026, 12, 3, 11, 42)


@pytest.fixture
def store() -> DemoStore:
    """A demo store with a frozen clock: 03-12-2026, 11:42 AM."""
    return DemoStore(clock=lambda: NOW)
