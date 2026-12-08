import time
from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from vshms import cli
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError

T0 = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


def add(session: Session, n: int = 5) -> None:
    for i in range(n):
        audit.record(
            session, action="login.success", now=T0 + timedelta(seconds=i), actor_id=f"user-{i}",
            entity_type="user", entity_id=f"user-{i}", detail={"device": "d1", "ok": True},
        )  # fmt: skip
    session.commit()


def test_an_empty_log_verifies(session: Session) -> None:
    assert audit.verify_chain(session) == audit.ChainResult(True, 0)


def test_events_chain_from_the_genesis_hash(session: Session) -> None:
    add(session, 3)

    events = session.scalars(select(audit.AuditEvent)).all()
    ordered = sorted(events, key=lambda e: e.seq)
    assert ordered[0].prev_hash == audit.GENESIS
    assert ordered[1].prev_hash == ordered[0].hash
    assert [e.seq for e in ordered] == [1, 2, 3]
    assert audit.verify_chain(session) == audit.ChainResult(True, 3)


def test_changing_an_event_behind_the_orms_back_is_detected(session: Session) -> None:
    add(session)

    session.execute(text("update core_audit_event set actor_id = 'someone-else' where seq = 3"))
    session.commit()

    result = audit.verify_chain(session)
    assert (result.ok, result.bad_seq, result.reason) == (False, 3, "the event was changed")


def test_deleting_an_event_is_detected(session: Session) -> None:
    add(session)

    session.execute(text("delete from core_audit_event where seq = 2"))
    session.commit()

    result = audit.verify_chain(session)
    assert (result.ok, result.bad_seq) == (False, 3)


def test_deleting_the_last_event_leaves_a_valid_shorter_chain_but_the_count_shows_it(
    session: Session,
) -> None:
    """Truncation at the tail cannot be seen from inside the chain; the count is the clue and
    the chain head is what a backup or the sync relay compares."""
    add(session)
    session.execute(text("delete from core_audit_event where seq = 5"))
    session.commit()

    assert audit.verify_chain(session) == audit.ChainResult(True, 4)


def test_reordering_events_is_detected(session: Session) -> None:
    add(session)

    session.execute(text("update core_audit_event set seq = 99 where seq = 2"))
    session.execute(text("update core_audit_event set seq = 2 where seq = 3"))
    session.execute(text("update core_audit_event set seq = 3 where seq = 99"))
    session.commit()

    assert audit.verify_chain(session).ok is False


def test_inserting_a_forged_event_is_detected(session: Session) -> None:
    add(session, 3)

    session.execute(
        text(
            "insert into core_audit_event (id, site_id, device_id, created_at, updated_hlc, "
            "deleted, seq, occurred_at, actor_id, action, entity_type, entity_id, detail, "
            "prev_hash, hash) values ('x', '', '', '2026-12-04', '', 0, 4, '2026-12-04', 'a', "
            "'fake', '', '', '{}', 'bad', 'bad')"
        )
    )
    session.commit()

    result = audit.verify_chain(session)
    assert (result.ok, result.bad_seq) == (False, 4)


def test_the_orm_refuses_to_edit_or_delete_an_event(session: Session) -> None:
    add(session, 2)
    event = session.scalars(select(audit.AuditEvent)).first()
    assert event is not None

    event.action = "nothing.happened"
    with pytest.raises(AppendOnlyError):
        session.flush()
    session.rollback()
    event = session.scalars(select(audit.AuditEvent)).first()
    assert event is not None
    session.delete(event)
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_detail_must_be_short_scalars_so_no_personal_data_slips_in(session: Session) -> None:
    with pytest.raises(audit.AuditError, match="short value"):
        audit.record(session, action="x", now=T0, detail={"patient": {"name": "Test"}})
    with pytest.raises(audit.AuditError, match="too long"):
        audit.record(session, action="x", now=T0, detail={"note": "a" * 201})
    with pytest.raises(audit.AuditError, match="needs an action"):
        audit.record(session, action="", now=T0)


def test_an_event_rolls_back_with_its_action(session: Session) -> None:
    audit.record(session, action="stock.adjusted", now=T0)
    session.rollback()

    assert audit.count(session) == 0


@given(
    st.lists(
        st.tuples(
            st.text(alphabet="abcdef.", min_size=1, max_size=20),
            st.text(max_size=30),
            st.dictionaries(st.text(min_size=1, max_size=8), st.integers(), max_size=3),
        ),
        min_size=1,
        max_size=15,
    ),
    st.data(),
)
@settings(max_examples=40, deadline=None)
def test_any_edit_to_any_event_breaks_the_chain(events, data) -> None:  # type: ignore[no-untyped-def]
    """Invariant: an untouched chain always verifies, and changing the action of any one
    event makes verification fail at or before that event."""
    from vshms.db import Base

    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(engine)() as session:
        for i, (action, actor, detail) in enumerate(events):
            audit.record(
                session, action=action, now=T0 + timedelta(seconds=i), actor_id=actor[:36],
                detail=detail,
            )  # fmt: skip
        session.commit()
        assert audit.verify_chain(session).ok
        target = data.draw(st.integers(min_value=1, max_value=len(events)))
        session.execute(
            text("update core_audit_event set action = action || '!' where seq = :s"), {"s": target}
        )
        session.commit()
        result = audit.verify_chain(session)
        assert result.ok is False and result.bad_seq is not None and result.bad_seq <= target
    engine.dispose()


def test_recording_is_fast_enough_for_every_page_view(session: Session) -> None:
    """Measured: well under a millisecond per event on a laptop. The bound is generous so a
    slow CI machine does not make it flaky; it still catches an accidental full-table scan."""
    started = time.perf_counter()
    for i in range(500):
        audit.record(session, action="page.viewed", now=T0 + timedelta(seconds=i), actor_id="u")
    session.commit()
    per_event = (time.perf_counter() - started) / 500

    assert per_event < 0.02


def test_cli_reports_ok_and_problems(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    add(session, 3)
    assert cli.audit_verify(session) == 0
    assert "3 events, chain intact" in capsys.readouterr().out

    session.execute(text("update core_audit_event set action = 'x' where seq = 2"))
    session.commit()
    assert cli.audit_verify(session) == 1
    assert "event 2" in capsys.readouterr().err


def _other_computers_events(session: Session, chain: str, n: int) -> None:
    """Events as another computer made them and sync brought them here: their own chain."""
    prev = audit.GENESIS
    for seq in range(1, n + 1):
        moment = datetime(2026, 12, 5, 9, seq, tzinfo=UTC)
        canonical = audit._canonical(seq, moment, "", "test.elsewhere", "", "", "{}")
        event = audit.AuditEvent(chain=chain, seq=seq, occurred_at=moment, action="test.elsewhere",
                                 prev_hash=prev, hash=audit._hash(prev, canonical))  # fmt: skip
        session.add(event)
        prev = event.hash
    session.commit()


def test_events_from_other_computers_keep_their_own_chain(session: Session) -> None:
    add(session, 3)
    _other_computers_events(session, "other-computer", 2)

    add(session, 1)

    result = audit.verify_chain(session)
    mine = audit.own_chain(session)
    seqs = session.scalars(
        select(audit.AuditEvent.seq)
        .where(audit.AuditEvent.chain == mine)
        .order_by(audit.AuditEvent.seq)
    ).all()
    assert result == audit.ChainResult(True, 6)
    assert list(seqs) == [1, 2, 3, 4]


def test_a_changed_event_in_another_computers_chain_is_detected(session: Session) -> None:
    add(session, 2)
    _other_computers_events(session, "other-computer", 3)

    session.execute(text("update core_audit_event set action = 'edited' "
                         "where chain = 'other-computer' and seq = 2"))  # fmt: skip
    session.commit()

    result = audit.verify_chain(session)
    assert (result.ok, result.bad_seq) == (False, 2)


def test_this_databases_chain_id_stays_the_same(session: Session) -> None:
    first = audit.own_chain(session)
    session.commit()

    assert audit.own_chain(session) == first and len(first) == 32


IST = datetime(2026, 12, 3, 22, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def test_an_event_recorded_in_indian_time_still_verifies_when_read_back(session: Session) -> None:
    """Bug: SQLite keeps a timestamp's wall-clock time without its zone, so an event recorded
    with an Indian-time clock read back as UTC and looked changed."""
    audit.record(session, action="day.closed", now=IST)
    session.commit()
    session.expire_all()

    event = session.scalars(select(audit.AuditEvent)).one()

    assert audit.verify_chain(session) == audit.ChainResult(True, 1)
    assert event.occurred_at.replace(tzinfo=UTC) == IST.astimezone(UTC)


def test_an_event_already_stored_in_indian_wall_clock_time_still_verifies(
    session: Session,
) -> None:
    """Events written before the fix hold the Indian wall-clock time; they are still read
    correctly, and still fail if changed."""
    chain = audit.own_chain(session)
    canonical = audit._canonical(1, IST, "", "day.closed", "", "", "{}")
    session.add(audit.AuditEvent(
        chain=chain, seq=1, occurred_at=IST.replace(tzinfo=None), actor_id="",
        action="day.closed", entity_type="", entity_id="", detail="{}",
        prev_hash=audit.GENESIS, hash=audit._hash(audit.GENESIS, canonical),
    ))  # fmt: skip
    session.commit()
    session.expire_all()

    assert audit.verify_chain(session) == audit.ChainResult(True, 1)
    session.execute(text("update core_audit_event set action = 'day.opened'"))
    session.commit()
    assert not audit.verify_chain(session).ok
