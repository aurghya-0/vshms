"""Applying pulled changes (docs/SYNC.md, part 6): computers of one hospital, each with its own
database, syncing through the fake relay. Synthetic data only."""

from pathlib import Path

import pytest
from sqlalchemy import select

from tests.fake_relay import FakeRelay
from tests.sync_helpers import T0, Computer, computer
from vshms.core import accounts, audit
from vshms.core.hlc import HybridClock
from vshms.stock.models import Store, StoreKind
from vshms.sync import device, inbox, scope
from vshms.sync.outbox import Outbox, syncable_tables


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay(sites={"A": "Test Branch A", "B": "Test Branch B"})


@pytest.fixture
def a(tmp_path: Path, relay: FakeRelay) -> Computer:
    return computer(tmp_path, relay, "a", "A")


@pytest.fixture
def b(tmp_path: Path, relay: FakeRelay) -> Computer:
    return computer(tmp_path, relay, "b", "B")


def add_role(c: Computer, code: str, name: str) -> str:
    with c.session() as session:
        role = accounts.Role(code=code, name=name)
        session.add(role)
        session.commit()
        return role.id


def role_name(c: Computer, role_id: str) -> str | None:
    with c.session() as session:
        found = session.get(accounts.Role, role_id)
        return None if found is None else found.name


def rename_role(c: Computer, role_id: str, name: str) -> None:
    with c.session() as session:
        role = session.get(accounts.Role, role_id)
        assert role is not None
        role.name = name
        session.commit()


def test_every_syncable_table_has_a_scope() -> None:
    tables = {t.name for t in syncable_tables()}

    assert set(scope.SCOPE) == tables


def test_a_row_made_on_one_computer_reaches_another_and_is_not_sent_back(
    a: Computer, b: Computer
) -> None:
    role_id = add_role(a, "t-ward", "Test ward")

    a.sync()
    pulled = b.sync()

    assert pulled.applied >= 1 and role_name(b, role_id) == "Test ward"
    with b.session() as session:
        queued = session.scalars(select(Outbox).where(Outbox.row_id == role_id)).first()
    assert queued is None  # applied without capture: b doesn't push it back


def test_the_later_edit_wins_on_every_computer(a: Computer, b: Computer) -> None:
    role_id = add_role(a, "t-ward", "Test ward")
    a.sync()
    b.sync()
    rename_role(a, role_id, "Test ward (a)")
    rename_role(b, role_id, "Test ward (b)")  # later: b's clock stamp is higher

    for c in (a, b, a):
        c.sync()

    assert role_name(a, role_id) == role_name(b, role_id) == "Test ward (b)"


def test_an_older_edit_arriving_late_does_not_overwrite(a: Computer, b: Computer) -> None:
    role_id = add_role(a, "t-ward", "Test ward")
    a.sync()
    b.sync()
    rename_role(a, role_id, "Test ward (old)")
    rename_role(b, role_id, "Test ward (new)")
    b.sync()

    a.sync()  # a pushes its older edit and pulls b's newer one

    b.sync()
    assert role_name(a, role_id) == role_name(b, role_id) == "Test ward (new)"


def test_audit_logs_of_both_computers_reach_each_other_and_still_verify(
    a: Computer, b: Computer
) -> None:
    for c in (a, b):
        with c.session() as session:
            audit.record(session, action=f"test.on_{c.name}", now=T0)
            session.commit()

    for c in (a, b, a):
        c.sync()

    for c in (a, b):
        with c.session() as session:
            actions = set(session.scalars(select(audit.AuditEvent.action)))
            assert {"test.on_a", "test.on_b"} <= actions
            assert audit.verify_chain(session).ok


def test_branch_stock_stays_in_its_branch(
    tmp_path: Path, relay: FakeRelay, a: Computer, b: Computer
) -> None:
    a2 = computer(tmp_path, relay, "a2", "A")
    with a.session() as session:
        store = Store(code="T-PH", name="Test pharmacy", kind=StoreKind.PHARMACY)
        session.add(store)
        session.commit()
        store_id = store.id

    a.sync()
    b.sync()
    a2.sync()

    with b.session() as session:
        assert session.get(Store, store_id) is None
    with a2.session() as session:
        assert session.get(Store, store_id) is not None


def test_a_code_both_computers_used_is_set_aside_not_lost(a: Computer, b: Computer) -> None:
    add_role(a, "t-ward", "Test ward (a)")
    b_role = add_role(b, "t-ward", "Test ward (b)")

    a.sync()
    pulled = b.sync()

    assert pulled.parked == 1
    with b.session() as session:
        parked = session.scalars(select(inbox.Parked)).one()
        assert (parked.reason, parked.table_name) == ("clash", "core_role")
        assert inbox.parked_count(session) == 1
    assert role_name(b, b_role) == "Test ward (b)"  # its own row untouched


def test_a_set_aside_change_is_applied_once_it_can_be(a: Computer, b: Computer) -> None:
    add_role(a, "t-ward", "Test ward (a)")
    b_role = add_role(b, "t-ward", "Test ward (b)")
    a.sync()
    b.sync()
    with b.session() as session:  # someone renames b's code; the clash is gone
        role = session.get(accounts.Role, b_role)
        assert role is not None
        role.code = "t-ward-b"
        session.commit()

    pulled = b.pull()

    assert pulled.applied == 1
    with b.session() as session:
        assert inbox.parked_count(session) == 0


def test_a_table_from_a_newer_version_is_kept_for_later(a: Computer, relay: FakeRelay) -> None:
    stamp = HybridClock("9").now().encode()
    relay.changes.append({"seq": 1, "tbl": "future_table", "row_id": "r1", "hlc": stamp,
                          "op": "insert", "snapshot": '{"id": "r1"}', "device": "elsewhere",
                          "site": "A", "outbox_seq": 1})  # fmt: skip

    pulled = a.pull()

    assert pulled.parked == 1
    with a.session() as session:
        assert session.scalars(select(inbox.Parked.reason)).one() == "unknown_table"


def test_an_interrupted_pull_starts_again_where_it_stopped(
    a: Computer, b: Computer, relay: FakeRelay
) -> None:
    ids = [add_role(a, f"t-{i}", f"Test {i}") for i in range(5)]
    a.sync()
    relay.page = 2
    original = relay.pull

    calls: list[int] = []

    def flaky(me, after):  # type: ignore[no-untyped-def]
        calls.append(after)
        if len(calls) == 2:
            relay.offline = True
        return original(me, after)

    relay.pull = flaky  # type: ignore[method-assign]
    first = b.pull()
    relay.offline = False
    with b.session() as session:
        enrolment = device.current(session)
        assert enrolment is not None
        stopped_at = enrolment.pulled_seq

    second = b.pull()

    assert first.error == "offline" and stopped_at > 0
    assert second.error == "" and all(role_name(b, i) is not None for i in ids)
    with b.session() as session:
        enrolment = device.current(session)
        assert enrolment is not None and enrolment.pulled_at is not None
