"""Killing a computer in the middle of a pull or a push (docs/SYNC.md, part 7).

Each cycle starts ``sync_worker.main`` in a new process and kills it without warning at a random
moment. Then, on the same database:

* SQLite's ``integrity_check`` is ``ok``;
* pull: every change up to the saved server sequence is applied, nothing after it is half
  applied, and finishing the pull afterwards leaves every row exactly once;
* push: every outbox entry marked sent is really on the relay (nothing is lost by claiming a
  send that didn't happen), and finishing afterwards leaves every entry on the relay once.

Cycles come from ``VSHMS_KILL_CYCLES`` (default 8 here, to keep CI short).
"""

import json
import multiprocessing
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, text

from tests.durability import sync_worker
from tests.fake_relay import FakeRelay
from tests.sync_helpers import computer
from vshms.core import accounts
from vshms.sync import device, inbox
from vshms.sync.outbox import Outbox
from vshms.sync.relay import RelayClient

pytestmark = pytest.mark.slow

CYCLES = min(int(os.environ.get("VSHMS_KILL_CYCLES", "8")), 50)
ROLES = 2000


def run_and_kill(folder: Path, mode: str, runtime: float) -> bool:
    """Run the worker, kill it after ``runtime`` seconds; True if it finished first."""
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=sync_worker.main, args=(folder, mode, sender))
    process.start()
    sender.close()
    assert receiver.recv() == "ready"
    process.join(timeout=runtime)
    process.kill()
    process.join()
    finished = False
    try:
        while receiver.poll():
            finished = receiver.recv() == "done" or finished
    except (EOFError, OSError):
        pass
    receiver.close()
    return finished


def integrity_ok(c_engine) -> None:  # type: ignore[no-untyped-def]
    with c_engine.connect() as db:
        assert db.execute(text("pragma integrity_check")).scalars().all() == ["ok"]


def test_a_pull_survives_being_killed(tmp_path: Path) -> None:
    relay = FakeRelay()
    source = computer(tmp_path, relay, "source")
    with source.session() as session:
        for i in range(ROLES):
            session.add(accounts.Role(code=f"t-{i}", name=f"Test {i}"))
        session.commit()
    source.push()
    target = computer(tmp_path / "t", relay, "data")  # the folder the worker opens
    target.engine.dispose()
    source.engine.dispose()
    folder = tmp_path / "t"
    sync_worker.save_relay(folder, relay, page=20)
    by_seq = {c["seq"]: c["row_id"] for c in relay.changes if c["tbl"] == "core_role"}
    rng = secrets.SystemRandom()
    killed = 0

    for _ in range(CYCLES):
        finished = run_and_kill(folder, "pull", rng.uniform(0.0, 0.6))
        factory, _clock, _token = sync_worker.session_factory(folder)
        with factory() as session:
            integrity_ok(session.get_bind())
            enrolment = device.current(session)
            assert enrolment is not None
            here = set(session.scalars(select(accounts.Role.id)))
            upto = enrolment.pulled_seq
            assert {r for s, r in by_seq.items() if s <= upto} <= here
            assert not {r for s, r in by_seq.items() if s > upto} & here  # no half page kept
        session.get_bind().dispose()  # type: ignore[union-attr]
        killed += not finished
        if finished:
            break

    assert killed >= 1, "at least one cycle was cut off mid-pull"
    relay_after = sync_worker.load_relay(folder)
    factory, clock, token = sync_worker.session_factory(folder)
    with factory() as session:
        client = RelayClient(relay_after.url, token=token, transport=relay_after.transport())
        inbox.pull_pending(session, client, clock, datetime.now(UTC))
        ids = list(session.scalars(select(accounts.Role.id)))
        assert set(by_seq.values()) <= set(ids) and len(ids) == len(set(ids))
    session.get_bind().dispose()  # type: ignore[union-attr]


def test_a_push_survives_being_killed(tmp_path: Path) -> None:
    relay = FakeRelay()
    c = computer(tmp_path, relay, "data")
    with c.session() as session:
        for i in range(ROLES):
            session.add(accounts.Role(code=f"t-{i}", name=f"Test {i}"))
        session.commit()
    c.engine.dispose()
    sync_worker.save_relay(tmp_path, relay)
    rng = secrets.SystemRandom()
    killed = 0

    for _ in range(CYCLES):
        finished = run_and_kill(tmp_path, "push", rng.uniform(0.0, 0.6))
        stored = sync_worker.load_relay(tmp_path)
        on_relay = {ch["outbox_seq"] for ch in stored.changes}
        factory, _clock, _token = sync_worker.session_factory(tmp_path)
        with factory() as session:
            integrity_ok(session.get_bind())
            sent = set(session.scalars(select(Outbox.seq).where(Outbox.pushed_at.is_not(None))))
            assert sent <= on_relay, "an entry was marked sent that the relay never stored"
        session.get_bind().dispose()  # type: ignore[union-attr]
        killed += not finished
        if finished:
            break

    assert killed >= 1, "at least one cycle was cut off mid-push"
    assert run_and_kill(tmp_path, "push", 60.0), "the last push finishes"
    stored = sync_worker.load_relay(tmp_path)
    keys = [ch["outbox_seq"] for ch in stored.changes]
    factory, _clock, _token = sync_worker.session_factory(tmp_path)
    with factory() as session:
        everything = set(session.scalars(select(Outbox.seq)))
        assert session.scalar(text("SELECT COUNT(*) FROM sync_outbox WHERE pushed_at IS NULL")) == 0
    session.get_bind().dispose()  # type: ignore[union-attr]
    assert set(keys) == everything and len(keys) == len(set(keys))
    assert json.loads((tmp_path / "relay.json").read_text(encoding="utf-8"))["devices"]
