"""Outbox capture: stamping, one entry per change, commit/rollback together, bulk guards."""

import itertools
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, create_engine, delete, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from vshms.core import accounts, audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.hlc import Hlc, HybridClock
from vshms.db import Base, make_session_factory
from vshms.sync import outbox
from vshms.sync.outbox import Outbox, SyncCaptureError

T0 = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


class FakeWall:
    def __init__(self, ms: int = 1_796_400_000_000) -> None:
        self.ms = ms

    def __call__(self) -> int:
        return self.ms


@pytest.fixture
def wall() -> FakeWall:
    return FakeWall()


@pytest.fixture
def factory(engine: Engine, wall: FakeWall):  # type: ignore[no-untyped-def]
    Base.metadata.create_all(engine)
    return make_session_factory(
        engine, site_id="SITE1", device_id="DEV1", clock=HybridClock("DEV1", wall)
    )


@pytest.fixture
def db(factory) -> Iterator[Session]:  # type: ignore[no-untyped-def]
    with factory() as session:
        yield session


def entries(db: Session) -> list[Outbox]:
    return list(db.scalars(select(Outbox).order_by(Outbox.seq)))


def new_user(db: Session, name: str = "ravi") -> accounts.User:
    user = accounts.User(username=name, full_name=f"Test {name}")
    db.add(user)
    db.flush()
    return user


# ---- stamping and the outbox entry ------------------------------------------------------------


def test_a_new_row_is_stamped_and_gets_an_insert_entry(db: Session) -> None:
    user = new_user(db)
    db.commit()

    (entry,) = entries(db)
    assert (user.site_id, user.device_id) == ("SITE1", "DEV1")
    assert Hlc.parse(user.updated_hlc).device == "DEV1"
    assert (entry.table_name, entry.row_id, entry.op) == ("core_user", user.id, "insert")
    assert entry.hlc == user.updated_hlc
    assert entry.pushed_at is None


def test_the_snapshot_holds_every_column_of_the_row_as_json(db: Session) -> None:
    user = new_user(db)
    db.commit()

    snapshot = json.loads(entries(db)[0].snapshot)

    assert snapshot["id"] == user.id and snapshot["username"] == "ravi"
    assert snapshot["site_id"] == "SITE1" and snapshot["updated_hlc"] == user.updated_hlc
    assert snapshot["active"] is True and snapshot["deleted"] is False
    assert snapshot["created_at"].startswith("20")  # defaults are filled in, as ISO text


def test_a_change_adds_an_update_entry_with_a_later_hlc(db: Session) -> None:
    user = new_user(db)
    db.commit()

    user.full_name = "Ravi Changed"
    db.commit()

    first, second = entries(db)
    assert second.op == "update" and second.hlc > first.hlc
    assert json.loads(second.snapshot)["full_name"] == "Ravi Changed"
    assert user.updated_hlc == second.hlc


def test_touching_a_row_without_changing_it_writes_nothing(db: Session) -> None:
    user = new_user(db)
    db.commit()

    user.full_name = user.full_name  # same value
    db.commit()

    assert len(entries(db)) == 1


def test_a_tombstone_is_a_delete_entry_and_a_restore_is_an_update(db: Session) -> None:
    user = new_user(db)
    db.commit()

    user.deleted = True
    db.commit()
    user.deleted = False
    db.commit()

    assert [e.op for e in entries(db)] == ["insert", "delete", "update"]
    assert json.loads(entries(db)[1].snapshot)["deleted"] is True


def test_rows_changed_together_get_distinct_increasing_stamps(db: Session) -> None:
    for name in ("a1", "b2", "c3"):
        db.add(accounts.User(username=name, full_name=name))
    db.commit()

    stamps = [e.hlc for e in entries(db)]

    assert len(set(stamps)) == 3 and stamps == sorted(stamps)


def test_a_row_received_from_another_device_keeps_its_origin(db: Session) -> None:
    db.add(accounts.User(username="far", full_name="Far", site_id="OTHER", device_id="DEV9"))
    db.commit()

    user = db.scalars(select(accounts.User)).one()
    assert (user.site_id, user.device_id) == ("OTHER", "DEV9")


# ---- commit and roll back together ------------------------------------------------------------


def test_the_row_and_its_entry_roll_back_together(db: Session) -> None:
    new_user(db)
    assert len(entries(db)) == 1  # visible inside the transaction

    db.rollback()

    assert entries(db) == []
    assert db.scalars(select(accounts.User)).all() == []


def test_the_row_and_its_entry_commit_together(factory) -> None:  # type: ignore[no-untyped-def]
    with factory() as writer:
        new_user(writer)
        writer.commit()

    with factory() as reader:
        assert len(reader.scalars(select(accounts.User)).all()) == len(entries(reader)) == 1


def test_a_failed_flush_leaves_neither_the_row_nor_an_entry(db: Session) -> None:
    new_user(db, "dup")
    db.commit()

    db.add(accounts.User(username="dup", full_name="Duplicate"))  # username is unique
    with pytest.raises(Exception, match="UNIQUE"):
        db.commit()
    db.rollback()

    assert len(entries(db)) == 1


def test_a_failed_flush_does_not_leak_into_the_next_one(db: Session) -> None:
    new_user(db, "dup")
    db.commit()
    db.add(accounts.User(username="dup", full_name="Duplicate"))
    with pytest.raises(Exception, match="UNIQUE"):
        db.flush()
    db.rollback()

    new_user(db, "fresh")
    db.commit()

    assert [e.op for e in entries(db)] == ["insert", "insert"]


# ---- what is refused --------------------------------------------------------------------------


def test_a_bulk_update_of_a_syncable_table_is_refused_with_a_clear_message(db: Session) -> None:
    new_user(db)
    db.commit()

    with pytest.raises(SyncCaptureError, match=r"Bulk update.*core_user.*through the ORM"):
        db.execute(update(accounts.User).values(active=False))
    with pytest.raises(SyncCaptureError, match="Bulk update"):
        db.execute(update(accounts.User.__table__).values(active=False))

    assert db.scalars(select(accounts.User.active)).one() is True


def test_a_bulk_delete_of_a_syncable_table_is_refused(db: Session) -> None:
    new_user(db)
    db.commit()

    with pytest.raises(SyncCaptureError, match="Bulk delete"):
        db.execute(delete(accounts.User))

    assert len(db.scalars(select(accounts.User)).all()) == 1


def test_bulk_statements_on_non_syncable_tables_are_allowed(db: Session) -> None:
    new_user(db)
    db.commit()

    db.execute(update(Outbox).values(pushed_at=T0))
    db.commit()

    assert outbox.pending(db) == []
    db.execute(delete(Outbox))
    db.commit()
    assert entries(db) == []


def test_reading_and_orm_changes_are_not_blocked(db: Session) -> None:
    user = new_user(db)
    db.commit()

    db.execute(select(accounts.User)).all()
    db.execute(select(accounts.User).with_for_update()).all()
    user.active = False
    db.commit()

    assert entries(db)[-1].op == "update"


def test_hard_deleting_a_syncable_row_is_refused(db: Session) -> None:
    user = new_user(db)
    db.commit()

    db.delete(user)
    with pytest.raises(SyncCaptureError, match=r"never deleted.*tombstone"):
        db.flush()


def test_append_only_rows_keep_their_own_error(db: Session) -> None:
    audit.record(db, action="x.y", now=T0)
    event = db.scalars(select(audit.AuditEvent)).one()

    db.delete(event)
    with pytest.raises(AppendOnlyError):
        db.flush()


def test_raw_sql_is_left_alone(db: Session) -> None:
    new_user(db)
    db.commit()

    db.execute(text("update core_user set active = 0"))
    db.commit()

    assert len(entries(db)) == 1  # raw SQL is for maintenance and tests, not application code


def test_non_syncable_rows_never_write_outbox_entries(db: Session) -> None:
    db.add(Outbox(table_name="t", row_id="r", op="insert", hlc="h", snapshot="{}"))
    db.commit()

    assert len(entries(db)) == 1


# ---- the clock after a restart ----------------------------------------------------------------


def test_after_a_restart_with_a_slow_clock_new_stamps_still_sort_after_old_ones(
    engine: Engine,
    factory,
    wall: FakeWall,  # type: ignore[no-untyped-def]
) -> None:
    with factory() as first:
        new_user(first, "one")
        first.commit()
        last = entries(first)[-1].hlc

    slow = FakeWall(wall.ms - 3_600_000)  # the PC restarted an hour behind
    restarted = make_session_factory(
        engine, site_id="SITE1", device_id="DEV1", clock=HybridClock("DEV1", slow)
    )
    with restarted() as second:
        new_user(second, "two")
        second.commit()

        assert entries(second)[-1].hlc > last


# ---- reading the outbox -----------------------------------------------------------------------


def test_pending_lists_unpushed_entries_oldest_first_and_pushing_marks_them(db: Session) -> None:
    for name in ("a1", "b2", "c3"):
        new_user(db, name)
    db.commit()

    waiting = outbox.pending(db, limit=2)
    outbox.mark_pushed(db, [e.seq for e in waiting], now=T0)
    db.commit()

    assert [e.seq for e in waiting] == sorted(e.seq for e in waiting)
    assert len(outbox.pending(db)) == 1


def test_sequence_numbers_are_never_reused(db: Session) -> None:
    new_user(db, "a1")
    db.commit()
    first = entries(db)[-1].seq
    db.execute(delete(Outbox))
    db.commit()

    new_user(db, "b2")
    db.commit()

    assert entries(db)[-1].seq > first


# ---- snapshot values --------------------------------------------------------------------------


class Colour(StrEnum):
    RED = "red"


def test_snapshot_values_are_plain_json() -> None:
    assert outbox._json_value(Decimal("12.50")) == "12.50"
    assert outbox._json_value(date(2026, 12, 4)) == "2026-12-04"
    assert outbox._json_value(T0) == "2026-12-04T10:30:00+00:00"
    assert outbox._json_value(Colour.RED) == "red"
    assert outbox._json_value(7) == 7 and outbox._json_value(None) is None


@given(
    st.lists(
        st.tuples(st.sampled_from(["add", "rename", "tombstone", "restore"]), st.integers(0, 3)),
        min_size=1,
        max_size=25,
    )
)
@settings(max_examples=40, deadline=None)
def test_every_committed_change_has_exactly_one_entry_with_increasing_stamps(
    steps: list[tuple[str, int]],
) -> None:
    """Invariant: for any sequence of committed changes, the outbox holds one entry per change
    that altered a row, in order, with strictly increasing HLC stamps."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine, device_id="DEV1")
    changes = 0
    with factory() as db:
        users: dict[int, accounts.User] = {}
        for action, slot in steps:
            user = users.get(slot)
            if action == "add" and user is None:
                users[slot] = accounts.User(username=f"u{slot}", full_name="x")
                db.add(users[slot])
                changes += 1
            elif user is not None and action == "rename":
                user.full_name += "!"
                changes += 1
            elif user is not None and action == "tombstone" and not user.deleted:
                user.deleted = True
                changes += 1
            elif user is not None and action == "restore" and user.deleted:
                user.deleted = False
                changes += 1
            db.commit()
        stored = entries(db)
    engine.dispose()

    assert len(stored) == changes
    stamps = [e.hlc for e in stored]
    assert all(a < b for a, b in itertools.pairwise(stamps))
