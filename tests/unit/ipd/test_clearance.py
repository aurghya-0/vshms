"""Discharge clearance: worked-out items, ticks, overrides and undoing them. Synthetic data."""

from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import bills, clearance, deposits
from vshms.ipd.charges import RoomGst
from vshms.ipd.models import Admission, Bed, BillingMode, BillKind, DischargeKind, IpdClearance

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=INDIA)
ROOM_GST = RoomGst(threshold_paise=500_000, rate_bp=500)
OWED = 160_000  # 2 days at 800.00 (1 Dec, 2 Dec; out on 3 Dec before noon)


def entry() -> adm.Entry:
    return adm.Entry("desk-1", NOW, may_enter_late=True, late_reason="Ward register")


@pytest.fixture
def stay(session: Session, ward_beds: list[Bed]) -> Admission:
    return adm.enter_stay(
        session, patient_id=make_patient(session, 1).id,
        moves=[adm.Move(ward_beds[0].id, datetime(2026, 12, 1, 9, 0, tzinfo=INDIA))],
        discharged_at=datetime(2026, 12, 3, 10, 0, tzinfo=INDIA), kind=DischargeKind.NORMAL,
        entry=entry(), device_code="1", today=TODAY, billing_mode=BillingMode.AT_DISCHARGE,
    )  # fmt: skip


def items(session: Session, admission: Admission) -> dict[str, clearance.Item]:
    found = clearance.checklist(session, admission.id, as_of=NOW, room_gst=ROOM_GST)
    return {i.code: i for i in found}


def bill(session: Session, admission: Admission) -> None:
    bills.make_bill(session, admission_id=admission.id, kind=BillKind.FINAL, entry=entry(),
                    device_code="1", today=TODAY, room_gst=ROOM_GST)  # fmt: skip


def pay(session: Session, admission: Admission, paise: int) -> None:
    deposits.take_deposit(session, admission_id=admission.id, amount_paise=paise, mode="Cash",
                          entry=entry(), device_code="1", today=TODAY)  # fmt: skip


def tick_all(session: Session, admission: Admission) -> None:
    for code in ("medicines", "nursing", "belongings"):
        clearance.tick(session, admission_id=admission.id, item=code, entry=entry())


def test_nothing_is_cleared_at_first(session: Session, stay: Admission) -> None:
    found = items(session, stay)

    assert [i.code for i in found.values()] == [code for code, _ in clearance.ITEMS]
    assert not any(i.cleared for i in found.values())
    assert found["balance"].balance_paise == -OWED


def test_a_settled_final_bill_and_three_ticks_clear_the_patient(
    session: Session, stay: Admission
) -> None:
    bill(session, stay)
    pay(session, stay, OWED)
    tick_all(session, stay)

    found = items(session, stay)

    assert found["bill"].met and found["balance"].met
    assert clearance.all_cleared(list(found.values()))


def test_credit_left_over_must_be_given_back(session: Session, stay: Admission) -> None:
    pay(session, stay, OWED + 50_000)
    bill(session, stay)

    assert items(session, stay)["balance"].balance_paise == 50_000
    assert not items(session, stay)["balance"].cleared
    deposits.refund(session, admission_id=stay.id, amount_paise=50_000, mode="Cash",
                    reason="Excess deposit", entry=entry(), device_code="1", today=TODAY,
                    room_gst=ROOM_GST)  # fmt: skip
    assert items(session, stay)["balance"].met


def test_a_zero_balance_without_a_final_bill_is_not_settled(
    session: Session, stay: Admission
) -> None:
    pay(session, stay, OWED)

    assert items(session, stay)["balance"].balance_paise == 0
    assert not items(session, stay)["balance"].cleared


def test_a_manager_lets_an_unpaid_balance_go_with_a_reason(
    session: Session, stay: Admission
) -> None:
    bill(session, stay)

    with pytest.raises(clearance.ClearanceError, match="Say why"):
        clearance.override(session, admission_id=stay.id, item="balance", reason=" ",
                           entry=entry(), as_of=NOW, room_gst=ROOM_GST)  # fmt: skip
    row = clearance.override(session, admission_id=stay.id, item="balance",
                             reason="Will pay on Monday", entry=entry(), as_of=NOW,
                             room_gst=ROOM_GST)  # fmt: skip

    found = items(session, stay)["balance"]
    assert found.cleared and not found.met and found.row is row
    assert (row.override, row.note) == (True, "Will pay on Monday")


def test_a_met_item_cannot_be_overridden_or_ticked_twice(session: Session, stay: Admission) -> None:
    bill(session, stay)
    clearance.tick(session, admission_id=stay.id, item="nursing", entry=entry())

    with pytest.raises(clearance.ClearanceError, match="already cleared"):
        clearance.override(session, admission_id=stay.id, item="bill", reason="x",
                           entry=entry(), as_of=NOW, room_gst=ROOM_GST)  # fmt: skip
    with pytest.raises(clearance.ClearanceError, match="already cleared"):
        clearance.tick(session, admission_id=stay.id, item="nursing", entry=entry())


@pytest.mark.parametrize(
    ("item", "message"), [("bill", "worked out from the account"), ("parking", "No such")]
)
def test_only_ward_and_desk_items_can_be_ticked(
    session: Session, stay: Admission, item: str, message: str
) -> None:
    with pytest.raises(clearance.ClearanceError, match=message):
        clearance.tick(session, admission_id=stay.id, item=item, entry=entry())


def test_an_unknown_admission_is_refused(session: Session, stay: Admission) -> None:
    with pytest.raises(clearance.ClearanceError, match="No such admission"):
        clearance.tick(session, admission_id="nobody", item="nursing", entry=entry())


def test_undoing_a_tick_keeps_the_original_row(session: Session, stay: Admission) -> None:
    row = clearance.tick(session, admission_id=stay.id, item="belongings", entry=entry())

    with pytest.raises(clearance.ClearanceError, match="Say why"):
        clearance.undo(session, clearance_id=row.id, reason="", entry=entry())
    clearance.undo(session, clearance_id=row.id, reason="Ticked the wrong patient", entry=entry())

    assert not items(session, stay)["belongings"].cleared
    assert session.scalars(select(IpdClearance)).all() == [row]  # never deleted
    with pytest.raises(clearance.ClearanceError, match="No such clearance tick"):
        clearance.undo(session, clearance_id=row.id, reason="again", entry=entry())
    clearance.tick(session, admission_id=stay.id, item="belongings", entry=entry())  # again
    assert items(session, stay)["belongings"].cleared


def test_cancelling_the_final_bill_clears_the_bill_item_again(
    session: Session, stay: Admission
) -> None:
    bill(session, stay)
    final = adm.final_bill(session, stay.id)
    assert final is not None

    bills.cancel_bill(session, bill_id=final.id, reason="Missed a charge", entry=entry())

    assert not items(session, stay)["bill"].cleared


def test_tick_times_are_shown_in_indian_time(session: Session, stay: Admission) -> None:
    clearance.tick(session, admission_id=stay.id, item="nursing", entry=entry())
    session.expire_all()  # read back from SQLite, which drops the time zone

    when = items(session, stay)["nursing"].when

    assert when is not None and (when.hour, when.minute) == (15, 0)
