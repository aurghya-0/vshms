"""Changing a medicine's GST rate and HSN code after it is added (services.set_item_tax)."""

import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, USER, make_item
from vshms.core.audit import AuditEvent
from vshms.stock import services
from vshms.stock.errors import StockError


def test_gst_and_hsn_change_and_the_old_values_are_audited(session: Session) -> None:
    item = make_item(session, gst_rate_bp=1200)

    services.set_item_tax(
        session, item_id=item.id, gst_rate_bp=500, hsn_code="3004", actor_id=USER, now=NOW
    )

    assert (item.gst_rate_bp, item.hsn_code) == (500, "3004")
    event = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "stock.item_tax_changed")
    ).one()
    detail = json.loads(event.detail)
    assert (detail["gst_before_bp"], detail["gst_after_bp"]) == (1200, 500)
    assert detail["hsn_after"] == "3004"


def test_a_blank_rate_sets_gst_back_to_not_set(session: Session) -> None:
    item = make_item(session, gst_rate_bp=1200)

    services.set_item_tax(
        session, item_id=item.id, gst_rate_bp=None, hsn_code="", actor_id=USER, now=NOW
    )

    assert item.gst_rate_bp is None


@pytest.mark.parametrize(
    ("rate", "hsn"), [(10_001, ""), (-1, ""), (500, "30A4"), (500, "123456789")]
)
def test_an_impossible_rate_or_hsn_is_refused(session: Session, rate: int, hsn: str) -> None:
    item = make_item(session, gst_rate_bp=1200)

    with pytest.raises(StockError):
        services.set_item_tax(
            session, item_id=item.id, gst_rate_bp=rate, hsn_code=hsn, actor_id=USER, now=NOW
        )

    assert item.gst_rate_bp == 1200
