"""The status bar says how this computer syncs (docs/SYNC.md, part 5). Synthetic data only."""

from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.fake_relay import FakeRelay
from tests.helpers import signed_in_client
from vshms.sync import device


def status(client: TestClient) -> str:
    page = client.get("/").text
    return page[page.index('class="statusbar"') :].split("</footer>")[0]


def set_enrolment(app: FastAPI, **values: object) -> None:
    with app.state.session_factory() as session:
        enrolment = device.current(session)
        assert enrolment is not None
        for key, value in values.items():
            setattr(enrolment, key, value)
        session.commit()


def test_a_solo_install_works_offline(app: FastAPI) -> None:
    assert "Solo · works offline" in status(signed_in_client(app))


def test_a_connected_computer_that_has_not_synced_says_so(online: FastAPI) -> None:
    assert "Not synced yet" in status(signed_in_client(online))


def test_after_a_sync_it_says_how_long_ago(online: FastAPI) -> None:
    client = signed_in_client(online)
    three_ago = datetime.now(UTC) - timedelta(minutes=3)
    set_enrolment(online, last_contact_at=three_ago, backfilled_at=three_ago)

    assert "Synced 3 min ago" in status(client)


def test_while_the_relay_cannot_be_reached_it_says_since_when(online: FastAPI) -> None:
    client = signed_in_client(online)
    # 05:00 UTC is 10:30 in India
    set_enrolment(online, offline_since=datetime(2026, 12, 5, 5, 0, tzinfo=UTC))

    assert "Offline since 10:30 AM" in status(client)


def test_a_revoked_computer_says_it_no_longer_syncs(online: FastAPI) -> None:
    client = signed_in_client(online)
    set_enrolment(online, revoked_at=datetime.now(UTC))

    assert "Computer revoked" in status(client)


def test_an_online_app_runs_the_sync_loop_while_it_is_up(online: FastAPI, relay: FakeRelay) -> None:
    with TestClient(online):
        runner = online.state.sync_runner
        assert runner is not None and runner._thread.is_alive()

    assert not runner._thread.is_alive()


def test_a_solo_app_has_no_sync_loop(app: FastAPI) -> None:
    with TestClient(app):
        assert app.state.sync_runner is None


def test_a_changed_relay_address_replaces_the_stored_one_at_start_up(online: FastAPI) -> None:
    from vshms.core import audit
    from vshms.main import create_app
    from vshms.sync import device

    moved = "https://relay-moved.example.test"
    online.state.engine.dispose()
    settings = online.state.settings.model_copy(update={"cloud_url": moved + "/"})

    restarted = create_app(settings)

    with restarted.state.session_factory() as session:
        enrolment = device.current(session)
        assert enrolment is not None and enrolment.relay_url == moved
        events = session.scalars(
            select(audit.AuditEvent).where(audit.AuditEvent.action == "sync.relay_moved")
        ).all()
        assert len(events) == 1 and events[0].site_id == enrolment.site_code
    restarted.state.engine.dispose()
