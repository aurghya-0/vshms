"""Sorting out codes two computers both used (vshms.sync.clashes). Synthetic data only."""

from pathlib import Path

import pytest
from sqlalchemy import select

from tests.fake_relay import FakeRelay
from tests.sync_helpers import T0, Computer, computer
from vshms.admin.models import Department
from vshms.core import accounts, audit
from vshms.sync import clashes, inbox


@pytest.fixture
def relay() -> FakeRelay:
    return FakeRelay()


@pytest.fixture
def a(tmp_path: Path, relay: FakeRelay) -> Computer:
    return computer(tmp_path, relay, "a")


@pytest.fixture
def b(tmp_path: Path, relay: FakeRelay) -> Computer:
    return computer(tmp_path, relay, "b")


def add_department(c: Computer, code: str, name: str) -> str:
    with c.session() as session:
        department = Department(code=code, name=name)
        session.add(department)
        session.commit()
        return department.id


def departments(c: Computer) -> dict[str, str]:
    with c.session() as session:
        return {d.code: d.name for d in session.scalars(select(Department))}


@pytest.fixture
def clashed(a: Computer, b: Computer) -> tuple[str, str]:
    """Both computers made a department with code TGEN; b has a's set aside."""
    theirs = add_department(a, "TGEN", "Test general (a)")
    ours = add_department(b, "TGEN", "Test general (b)")
    a.sync()
    b.sync()
    return theirs, ours


def test_a_code_made_on_two_computers_is_listed_with_both_names(
    b: Computer, clashed: tuple[str, str]
) -> None:
    with b.session() as session:
        found = clashes.clashes(session)

    assert len(found) == 1
    clash = found[0]
    assert (clash.kind, clash.field, clash.value) == ("Department", "code", "TGEN")
    assert (clash.theirs_name, clash.ours_name, clash.ours_id) == (
        "Test general (a)",
        "Test general (b)",
        clashed[1],
    )
    assert clash.can_rename


def test_renaming_ours_lets_theirs_in_and_reaches_the_other_computer(
    a: Computer, b: Computer, clashed: tuple[str, str]
) -> None:
    with b.session() as session:
        parked_id = clashes.clashes(session)[0].parked_id
        fitted = clashes.rename_ours(session, parked_id=parked_id, new_code=" tgen2 ",
                                     clock=b.clock, actor_id="", now=T0)  # fmt: skip
        session.commit()

    b.sync()
    a.sync()

    assert fitted
    expected = {"TGEN": "Test general (a)", "TGEN2": "Test general (b)"}
    assert departments(a) == departments(b) == expected
    with b.session() as session:
        assert clashes.clashes(session) == [] and inbox.parked_count(session) == 0
        event = session.scalars(
            select(audit.AuditEvent).where(audit.AuditEvent.action == "sync.clash_renamed")
        ).one()
        assert event.entity_id == clashed[1]


@pytest.mark.parametrize(
    ("typed", "words"),
    [("", "new code"), ("T GEN", "without spaces"), ("X" * 17, "up to 16"),
     ("tgen", "different code"), ("TTAKEN", "already used")],
)  # fmt: skip
def test_a_bad_new_code_is_refused_and_nothing_changes(
    b: Computer, clashed: tuple[str, str], typed: str, words: str
) -> None:
    add_department(b, "TTAKEN", "Test taken")

    with b.session() as session:
        parked_id = clashes.clashes(session)[0].parked_id
        with pytest.raises(clashes.ClashError, match=words):
            clashes.rename_ours(session, parked_id=parked_id, new_code=typed, clock=b.clock,
                                actor_id="", now=T0)  # fmt: skip

    assert departments(b) == {"TGEN": "Test general (b)", "TTAKEN": "Test taken"}


def test_a_change_waiting_for_another_row_is_not_listed(b: Computer) -> None:
    with b.session() as session:
        snapshot = '{"id": "x", "code": "TNEW", "name": "Test"}'  # its code is free here
        session.add(inbox.Parked(relay_seq=1, table_name="master_department", row_id="x",
                                 hlc="h", op="insert", reason="clash",
                                 snapshot=snapshot))  # fmt: skip
        session.commit()

        assert clashes.clashes(session) == []


def test_a_username_clash_is_listed_but_not_renamed(a: Computer, b: Computer) -> None:
    for c in (a, b):
        with c.session() as session:
            accounts.create_user(session, username="test.same", full_name=f"Test {c.name}",
                                 role_codes=[])  # fmt: skip
            session.commit()
    a.sync()
    b.sync()

    with b.session() as session:
        found = clashes.clashes(session)
        assert [(c.kind, c.value, c.can_rename) for c in found] == [
            ("Staff member", "test.same", False)
        ]
        with pytest.raises(clashes.ClashError, match="can't be changed"):
            clashes.rename_ours(session, parked_id=found[0].parked_id, new_code="other",
                                clock=b.clock, actor_id="", now=T0)  # fmt: skip
