"""Discharge clearance: what must be done before the patient leaves (docs/IPD.md, part 7).

Two items are worked out from the account: the final bill is made, and the balance is settled
(nothing to pay, nothing to give back). Three are ticked by staff: unused medicines returned,
nursing clearance, and belongings handed over. The discharge slip prints only when every item
is cleared. An item not met (a family that will pay later, say) can be let go by a manager with
a reason; that override is printed on the slip.

Clearance never blocks the discharge itself: the doctor discharges, the desk clears.
Every tick and override is an append-only row; a mistaken one is undone with a reason.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.accounts import User
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import charges, deposits
from vshms.ipd.models import IpdClearance, IpdVoid

# (code, worked out from the account?) in the order shown and printed
ITEMS: tuple[tuple[str, bool], ...] = (
    ("bill", True),
    ("balance", True),
    ("medicines", False),
    ("nursing", False),
    ("belongings", False),
)
AUTOMATIC = {code for code, auto in ITEMS if auto}


class ClearanceError(Exception):
    """A tick, override or undo was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Item:
    code: str
    automatic: bool
    met: bool  # an automatic item's condition holds (always False for a ticked item)
    row: IpdClearance | None  # the standing tick or override, if any
    balance_paise: int = 0  # for "balance": + in credit (to give back), - still to pay

    @property
    def cleared(self) -> bool:
        return self.met or self.row is not None

    @property
    def when(self) -> datetime | None:
        """When it was ticked or let go, in Indian time (stored in UTC)."""
        return adm.utc(self.row.cleared_at).astimezone(INDIA) if self.row else None


def _rows(session: Session, admission_id: str) -> dict[str, IpdClearance]:
    voided = set(
        session.scalars(select(IpdVoid.target_id).where(IpdVoid.target_kind == "clearance"))
    )
    rows = session.scalars(
        select(IpdClearance)
        .where(IpdClearance.admission_id == admission_id)
        .order_by(IpdClearance.cleared_at)
    )
    return {r.item: r for r in rows if r.id not in voided}


def checklist(
    session: Session, admission_id: str, *, as_of: datetime, room_gst: charges.RoomGst
) -> list[Item]:
    billed = adm.final_bill(session, admission_id) is not None
    balance = deposits.account(session, admission_id, as_of=as_of, room_gst=room_gst).balance_paise
    rows = _rows(session, admission_id)
    met = {"bill": billed, "balance": billed and balance == 0}
    items = []
    for code, auto in ITEMS:
        is_met = met.get(code, False)
        # an override stops counting once the item is met on its own
        row = None if is_met else rows.get(code)
        items.append(Item(code, auto, is_met, row, balance if code == "balance" else 0))
    return items


def all_cleared(items: list[Item]) -> bool:
    return all(i.cleared for i in items)


def _check(session: Session, admission_id: str, item: str) -> None:
    try:
        adm.get(session, admission_id)
    except adm.AdmissionError as error:
        raise ClearanceError(str(error)) from error
    if item not in dict(ITEMS):
        raise ClearanceError("No such clearance item")
    if item in _rows(session, admission_id):
        raise ClearanceError("That item is already cleared")


def _add(session: Session, *, admission_id: str, item: str, entry: adm.Entry, override: bool,
         note: str) -> IpdClearance:  # fmt: skip
    row = IpdClearance(admission_id=admission_id, item=item, override=override, note=note,
                       cleared_at=adm.utc(entry.now), cleared_by_id=entry.actor_id)  # fmt: skip
    session.add(row)
    session.flush()
    audit.record(session, action="ipd.clearance." + ("overridden" if override else "ticked"),
                 now=entry.now, actor_id=entry.actor_id, entity_type="admission",
                 entity_id=admission_id, detail={"item": item})  # fmt: skip
    return row


def tick(session: Session, *, admission_id: str, item: str, entry: adm.Entry) -> IpdClearance:
    """Staff confirm a ward or desk item is done."""
    _check(session, admission_id, item)
    if item in AUTOMATIC:
        raise ClearanceError("This item is worked out from the account and cannot be ticked")
    return _add(session, admission_id=admission_id, item=item, entry=entry, override=False,
                note="")  # fmt: skip


def override(
    session: Session, *, admission_id: str, item: str, reason: str, entry: adm.Entry,
    as_of: datetime, room_gst: charges.RoomGst,
) -> IpdClearance:  # fmt: skip
    """A manager lets the patient go with an item not met. The reason is printed on the slip."""
    _check(session, admission_id, item)
    current = {i.code: i for i in checklist(session, admission_id, as_of=as_of,
                                            room_gst=room_gst)}  # fmt: skip
    if current[item].met:
        raise ClearanceError("That item is already cleared")
    why = " ".join(reason.split())
    if not why:
        raise ClearanceError("Say why the patient may leave without this")
    return _add(session, admission_id=admission_id, item=item, entry=entry, override=True,
                note=why)  # fmt: skip


def undo(session: Session, *, clearance_id: str, reason: str, entry: adm.Entry) -> IpdVoid:
    """Take back a tick or override made by mistake."""
    row = session.get(IpdClearance, clearance_id)
    if row is None or row.id not in {r.id for r in _rows(session, row.admission_id).values()}:
        raise ClearanceError("No such clearance tick")
    why = " ".join(reason.split())
    if not why:
        raise ClearanceError("Say why this is being undone")
    void = IpdVoid(target_id=row.id, target_kind="clearance", reason=why,
                   voided_at=adm.utc(entry.now), voided_by_id=entry.actor_id)  # fmt: skip
    session.add(void)
    session.flush()
    audit.record(session, action="ipd.clearance.undone", now=entry.now, actor_id=entry.actor_id,
                 entity_type="admission", entity_id=row.admission_id,
                 detail={"item": row.item})  # fmt: skip
    return void


def cleared_by(session: Session, items: list[Item]) -> dict[str, str]:
    """Staff names for the ticks and overrides shown (user id -> full name)."""
    ids = {i.row.cleared_by_id for i in items if i.row is not None}
    if not ids:
        return {}
    rows = session.execute(select(User.id, User.full_name).where(User.id.in_(ids)))
    return {user_id: name for user_id, name in rows}
