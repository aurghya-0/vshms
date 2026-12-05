"""Sync simulation (docs/SYNC.md, part 7): three computers of one hospital make changes while
cut off from each other for a while, with skewed clocks, lost answers and replayed pushes.

Invariant: once every computer has synced twice with nothing new happening, all of them hold
exactly the same rows: every append-only row anyone made (audit events here) is everywhere,
none lost or doubled, and every mutable row (roles here) has the same version everywhere,
the one with the highest HLC. The relay holds every outbox entry exactly once.

Synthetic data only.
"""

import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import select, text

from tests.fake_relay import FakeRelay
from tests.sync_helpers import T0, Computer, computer
from vshms.core import accounts, audit

pytestmark = pytest.mark.slow

NAMES = ("a", "b", "c")

step = st.one_of(
    st.tuples(st.just("role"), st.sampled_from(NAMES)),
    st.tuples(st.just("rename"), st.sampled_from(NAMES), st.integers(0, 20)),
    st.tuples(st.just("audit"), st.sampled_from(NAMES)),
    st.tuples(st.just("sync"), st.sampled_from(NAMES)),
    st.tuples(st.just("tick"), st.sampled_from(NAMES), st.integers(0, 3_600_000)),
    st.tuples(st.just("lost_answer"), st.sampled_from(NAMES)),
)


def _state(c: Computer) -> tuple[dict[str, str], set[str]]:
    with c.session() as session:
        roles = {r.id: r.name for r in session.scalars(select(accounts.Role))}
        events = set(session.scalars(select(audit.AuditEvent.id)))
    return roles, events


def run(steps: list[tuple], skews: list[int]) -> None:  # type: ignore[type-arg]
    relay = FakeRelay()
    walls = {n: [1_800_000_000_000 + s] for n, s in zip(NAMES, skews, strict=True)}
    with tempfile.TemporaryDirectory() as tmp:
        computers = {n: computer(Path(tmp), relay, n, wall=walls[n]) for n in NAMES}
        made_roles: list[str] = []
        made_events: set[str] = set()
        counter = 0
        try:
            for kind, name, *arg in steps:
                c = computers[name]
                walls[name][0] += 1  # each computer's own clock moves on
                counter += 1
                with c.session() as session:
                    if kind == "role":
                        role = accounts.Role(code=f"t-{name}-{counter}", name=f"Test {counter}")
                        session.add(role)
                        session.commit()
                        made_roles.append(role.id)
                    elif kind == "rename" and made_roles:
                        role = session.get(accounts.Role, made_roles[arg[0] % len(made_roles)])
                        if role is not None:  # not yet on this computer: nothing to rename
                            role.name = f"Test renamed {counter} on {name}"
                            session.commit()
                    elif kind == "audit":
                        made_events.add(audit.record(session, action="test.sim", now=T0).id)
                        session.commit()
                    elif kind == "lost_answer":  # the relay stored a push but the answer was lost
                        session.execute(text("UPDATE sync_outbox SET pushed_at = NULL"))
                        session.commit()
                if kind == "sync":
                    c.sync()
                elif kind == "tick":
                    walls[name][0] += arg[0]

            for _ in range(2):  # quiet: everyone syncs until nothing is left to exchange
                for c in computers.values():
                    c.sync()

            states = [_state(c) for c in computers.values()]
            roles, events = states[0]
            for other_roles, other_events in states[1:]:
                assert other_roles == roles
                assert other_events == events
            assert set(made_roles) <= set(roles)
            assert made_events <= events
            keys = [(ch["device"], ch["outbox_seq"]) for ch in relay.changes]
            assert len(keys) == len(set(keys))  # nothing stored twice
            for c in computers.values():
                with c.session() as session:
                    assert audit.verify_chain(session).ok
                    pending = session.scalar(
                        text("SELECT COUNT(*) FROM sync_outbox WHERE pushed_at IS NULL")
                    )
                    assert pending == 0
        finally:
            for c in computers.values():
                c.engine.dispose()


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    steps=st.lists(step, min_size=1, max_size=30),
    skews=st.lists(st.integers(-7_200_000, 7_200_000), min_size=3, max_size=3),
)
def test_computers_converge_after_partitions_skew_and_replays(
    steps: list[tuple],
    skews: list[int],  # type: ignore[type-arg]
) -> None:
    run(steps, skews)


def test_a_worked_example_converges() -> None:
    """The same, written out: every kind of step at least once, one computer far behind."""
    run(
        [("role", "a"), ("sync", "a"), ("sync", "b"), ("rename", "b", 0), ("rename", "a", 0),
         ("tick", "c", 3_000_000), ("audit", "c"), ("lost_answer", "a"), ("sync", "a"),
         ("role", "c"), ("audit", "b"), ("sync", "c")],
        [0, 3_600_000, -3_600_000],
    )  # fmt: skip
