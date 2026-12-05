"""Pushing the outbox to the relay (docs/SYNC.md, part 5), against the fake relay.
Synthetic data only."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests.fake_relay import HOSPITAL_PHRASE, FakeRelay
from vshms.core import accounts
from vshms.core.hlc import HybridClock
from vshms.sync import device, push
from vshms.sync.outbox import Outbox
from vshms.sync.relay import RelayClient
from vshms.sync.runner import SyncRunner

T0 = datetime(2026, 12, 5, 11, 0, tzinfo=UTC)


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay()


@pytest.fixture
def clock() -> HybridClock:
    return HybridClock("1")


def connected(session: Session, relay: FakeRelay) -> RelayClient:
    enrolment = device.connect(session, RelayClient(relay.url, transport=relay.transport()),
                               hospital="TST", password=HOSPITAL_PHRASE, label="Test PC", site="",
                               current_device_code="1", now=T0)  # fmt: skip
    assert isinstance(enrolment, device.Enrolment)
    session.commit()
    return RelayClient(relay.url, token=enrolment.token, transport=relay.transport())


def add_role(session: Session, code: str) -> accounts.Role:
    role = accounts.Role(code=code, name=f"Test {code}")
    session.add(role)
    session.commit()
    return role


def unsent(session: Session) -> int:
    return push.waiting(session)


def test_waiting_changes_reach_the_relay_and_are_marked_sent(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    role = add_role(session, "t-ward")

    result = push.push_pending(session, client, clock, T0)

    assert result.error == "" and result.sent >= 1
    assert unsent(session) == 0
    assert any(c["row_id"] == role.id and c["tbl"] == "core_role" for c in relay.changes)
    enrolment = device.current(session)
    assert enrolment is not None and enrolment.last_contact_at is not None


def test_rows_that_never_had_an_outbox_entry_are_sent_once(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    session.execute(text("INSERT INTO core_role (id, site_id, device_id, created_at, updated_hlc, "
                         "deleted, code, name) VALUES ('raw-1', 'A', '1', '2026-12-05', '', 0, "
                         "'t-raw', 'Test raw')"))  # fmt: skip
    session.commit()

    push.push_pending(session, client, clock, T0)
    push.push_pending(session, client, clock, T0 + timedelta(minutes=1))

    sent = [c for c in relay.changes if c["row_id"] == "raw-1"]
    assert len(sent) == 1 and sent[0]["op"] == "insert" and sent[0]["hlc"] != ""
    enrolment = device.current(session)
    assert enrolment is not None and enrolment.backfilled_at is not None


def test_large_backlogs_go_in_batches(
    session: Session, relay: FakeRelay, clock: HybridClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = connected(session, relay)
    push.push_pending(session, client, clock, T0)
    for i in range(5):
        add_role(session, f"t-{i}")
    monkeypatch.setattr(push, "BATCH", 2)
    before = len([r for r in relay.requests if r[0] == "POST /v1/push"])

    result = push.push_pending(session, client, clock, T0)

    pushes = [r for r in relay.requests if r[0] == "POST /v1/push"][before:]
    assert result.sent == 5 and [len(b["changes"]) for _, b in pushes] == [2, 2, 1]


def test_a_push_whose_answer_was_lost_is_not_stored_twice(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    add_role(session, "t-ward")
    push.push_pending(session, client, clock, T0)
    held = len(relay.changes)
    session.execute(text("UPDATE sync_outbox SET pushed_at = NULL"))  # as if never confirmed
    session.commit()

    again = push.push_pending(session, client, clock, T0)

    assert again.error == "" and len(relay.changes) == held and unsent(session) == 0


def test_with_no_internet_nothing_is_marked_sent_and_the_outage_is_noted(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    add_role(session, "t-ward")
    relay.offline = True

    first = push.push_pending(session, client, clock, T0)
    later = push.push_pending(session, client, clock, T0 + timedelta(hours=30))
    enrolment = device.current(session)

    assert first.error == later.error == "offline" and unsent(session) > 0
    assert enrolment is not None and enrolment.last_error == "offline"
    assert enrolment.offline_since is not None
    assert enrolment.offline_since.replace(tzinfo=UTC) == T0  # since the first failure


def test_back_online_everything_waiting_goes_and_the_outage_clears(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    add_role(session, "t-ward")
    relay.offline = True
    push.push_pending(session, client, clock, T0)
    relay.offline = False

    result = push.push_pending(session, client, clock, T0 + timedelta(days=3))

    enrolment = device.current(session)
    assert result.error == "" and unsent(session) == 0
    assert enrolment is not None and enrolment.offline_since is None and enrolment.last_error == ""


def test_a_quiet_round_still_checks_the_relay(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    push.push_pending(session, client, clock, T0)
    relay.offline = True

    quiet = push.push_pending(session, client, clock, T0 + timedelta(minutes=1))

    assert quiet.sent == 0 and quiet.error == ""
    enrolment = device.current(session)
    assert enrolment is not None and enrolment.offline_since is not None


def test_a_revoked_computer_stops_pushing(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    client = connected(session, relay)
    add_role(session, "t-ward")
    relay.devices[0].revoked = True

    first = push.push_pending(session, client, clock, T0)
    calls = len(relay.requests)
    second = push.push_pending(session, client, clock, T0)

    enrolment = device.current(session)
    assert first.error == "device_revoked" and second.error == "not_connected"
    assert enrolment is not None and enrolment.revoked_at is not None
    assert len(relay.requests) == calls  # the second round didn't call the relay
    assert unsent(session) > 0


def test_an_unconnected_computer_pushes_nothing(session: Session, clock: HybridClock) -> None:
    add_role(session, "t-ward")

    result = push.push_pending(session, RelayClient("https://relay.example.test"), clock, T0)

    assert result == push.Pushed(0, "not_connected")
    assert session.scalars(select(Outbox).where(Outbox.pushed_at.is_not(None))).first() is None


# ---- the background loop ------------------------------------------------------------------------


class FakeWake:
    """Stands in for the runner's event: records each wait instead of sleeping."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        return True

    def clear(self) -> None: ...

    def set(self) -> None: ...


def test_the_loop_waits_longer_while_failing_and_returns_to_normal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcomes = ["offline", "offline", "offline", "", "not_connected"]
    runner = SyncRunner(object(), interval=60, max_wait=200)
    runner._wake = FakeWake()  # type: ignore[assignment]

    def once() -> push.Pushed:
        if not outcomes:
            runner._stop.set()
            return push.Pushed(0)
        return push.Pushed(0, outcomes.pop(0))

    monkeypatch.setattr(runner, "run_once", once)
    runner._loop()

    assert runner._wake.waits == [0.0, 60, 120, 200, 60, 60]  # type: ignore[attr-defined]


def test_the_loop_survives_an_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = SyncRunner(object(), interval=60, max_wait=200)
    runner._wake = FakeWake()  # type: ignore[assignment]
    calls: list[int] = []

    def once() -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("Test failure")
        runner._stop.set()
        return push.Pushed(0)

    monkeypatch.setattr(runner, "run_once", once)
    runner._loop()

    assert len(calls) == 2 and runner._wake.waits == [0.0, 60]  # type: ignore[attr-defined]


def test_run_once_pushes_with_the_apps_current_session_and_clock(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    connected(session, relay)
    add_role(session, "t-ward")
    bind = session.get_bind()

    class State:
        hlc = clock
        relay_transport = relay.transport()

        @staticmethod
        def session_factory() -> Session:
            return Session(bind)

    result = SyncRunner(State()).run_once()

    assert result.error == "" and result.sent >= 1


def test_run_once_does_nothing_before_connecting(session: Session) -> None:
    bind = session.get_bind()

    class State:
        hlc = HybridClock("1")

        @staticmethod
        def session_factory() -> Session:
            return Session(bind)

    assert SyncRunner(State()).run_once() == push.Pushed(0, "not_connected")


def test_run_once_stops_after_a_failed_push(
    session: Session, relay: FakeRelay, clock: HybridClock
) -> None:
    connected(session, relay)
    add_role(session, "t-ward")
    relay.offline = True
    bind = session.get_bind()

    class State:
        hlc = clock
        relay_transport = relay.transport()

        @staticmethod
        def session_factory() -> Session:
            return Session(bind)

    result = SyncRunner(State()).run_once()

    assert result.error == "offline"
    assert not [r for r in relay.requests if r[0] == "GET /v1/pull"]


def test_waking_the_loop_runs_a_round_and_stop_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = SyncRunner(object(), interval=3600)
    rounds: list[int] = []

    def once() -> push.Pushed:
        rounds.append(1)
        runner._stop.set()  # one round is enough
        return push.Pushed(0)

    monkeypatch.setattr(runner, "run_once", once)
    runner.start()
    runner.wake()
    runner.stop()

    assert rounds == [1] and runner._thread is not None and not runner._thread.is_alive()
