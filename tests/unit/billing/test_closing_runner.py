"""The background loop that closes each day as it ends (vshms.billing.closing_runner)."""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, select

from tests.unit.billing.test_closing import at, bill, services_rate
from tests.unit.ipd.conftest import make_patient
from vshms.billing.closing_runner import DayCloser
from vshms.billing.models import DayClosing
from vshms.db import Base, make_session_factory


def test_a_round_closes_the_ended_day_and_commits(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        services_rate(session)
        bill(session, make_patient(session, 1), at(9))
        session.commit()
    closer = DayCloser(SimpleNamespace(session_factory=factory), lambda: at(22, 5).astimezone(UTC))

    closed = closer.run_once()

    with factory() as session:
        assert closed == 1 and len(session.scalars(select(DayClosing)).all()) == 1


def test_a_failing_round_is_logged_without_row_values_and_the_loop_goes_on(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """No tables: every round fails. The loop logs the kind of failure and stops when asked."""
    state = SimpleNamespace(session_factory=make_session_factory(engine))
    closer = DayCloser(state, lambda: datetime(2026, 12, 10, 17, 0, tzinfo=UTC), interval=0.01)

    with caplog.at_level(logging.ERROR, logger="vshms.billing.closing_runner"):
        closer.start()
        closer.stop()

    assert "automatic day closing failed: OperationalError" in caplog.text
