"""Stock corrections leave an audit trail."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, USER, make_item, receive
from vshms.core import audit
from vshms.stock import services
from vshms.stock.models import Store, Supplier


def test_stock_corrections_are_audited(
    session: Session, pharmacy: Store, supplier: Supplier
) -> None:
    item = make_item(session)
    batch = receive(session, pharmacy, supplier, item, quantity=10)
    services.adjust_to_count(
        session, store_id=pharmacy.id, batch_id=batch.id, counted=95, reason="Count",
        actor_id=USER, now=NOW,
    )  # fmt: skip
    written = services.write_off(
        session, store_id=pharmacy.id, batch_id=batch.id, quantity=5, reason="Damaged",
        actor_id=USER, now=NOW,
    )  # fmt: skip
    services.void_movement(
        session, movement_id=written.id, reason="Mistake", actor_id=USER, now=NOW
    )

    events = session.scalars(select(audit.AuditEvent).order_by(audit.AuditEvent.seq)).all()
    assert [e.action for e in events] == ["stock.adjusted", "stock.written_off", "stock.voided"]
    assert all(e.actor_id == USER for e in events)
    assert audit.verify_chain(session).ok
