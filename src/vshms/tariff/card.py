"""The tariff card: room categories, the charges every stay carries (a rate per room), and the
extras added when given. A master like the medicine catalogue: changed through the ORM, every
change audited, nothing deleted (a room or charge no longer used is switched off)."""

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.tariff.models import TariffCharge, TariffRoom, TariffRoomRate, Unit

MAX_RATE_PAISE = 10_000_000_00  # one crore: anything bigger is a typing mistake


class TariffError(Exception):
    """A change to the card was refused; the message says why in plain words."""


# The usual particulars of a small Indian hospital's card, as names only: every hospital sets
# its own rates (docs/adr/0009). Nothing here is a statutory value.
STARTER_ROOMS: tuple[tuple[str, bool], ...] = (
    ("General", False), ("Semi-private", False), ("Deluxe", False), ("ICU", True),
)  # fmt: skip
STARTER_ROOM_CHARGES: tuple[tuple[str, Unit, bool], ...] = (
    ("Admission charges", Unit.STAY, False),
    ("Bed charges", Unit.DAY, True),
    ("Consultation", Unit.DAY, False),
    ("Nursing charges", Unit.DAY, False),
    ("RMO doctor charges", Unit.DAY, False),
    ("Bio-medical waste (BMW) charges", Unit.DAY, False),
)  # fmt: skip
STARTER_EXTRAS: tuple[tuple[str, Unit], ...] = (
    ("O2 charges", Unit.DAY), ("High-flow oxygen", Unit.DAY), ("Syringe pump", Unit.DAY),
    ("Monitor charges", Unit.DAY), ("Air bed", Unit.DAY), ("Ventilator", Unit.DAY),
    ("Nebulisation", Unit.USE), ("Intubation", Unit.USE), ("Catheterisation", Unit.USE),
    ("ECG", Unit.USE), ("BSL monitoring", Unit.USE), ("Venesection", Unit.USE),
)  # fmt: skip


@dataclass(frozen=True)
class Card:
    rooms: list[TariffRoom]
    room_charges: list[TariffCharge]
    extras: list[TariffCharge]
    rates: dict[tuple[str, str], int | None]  # (charge id, room id) -> paise

    @property
    def empty(self) -> bool:
        return not (self.rooms or self.room_charges or self.extras)

    def rate(self, charge_id: str, room_id: str) -> int | None:
        return self.rates.get((charge_id, room_id))


def card(session: Session, *, include_off: bool = False) -> Card:
    rooms = session.scalars(
        select(TariffRoom).where(TariffRoom.deleted.is_(False)).order_by(TariffRoom.sort)
    ).all()
    all_charges = session.scalars(
        select(TariffCharge).where(TariffCharge.deleted.is_(False)).order_by(TariffCharge.sort)
    ).all()
    rates = {
        (r.charge_id, r.room_id): r.rate_paise
        for r in session.scalars(select(TariffRoomRate).where(TariffRoomRate.deleted.is_(False)))
    }
    shown = [r for r in rooms if include_off or r.active]
    charges = [c for c in all_charges if include_off or c.active]
    return Card(
        shown, [c for c in charges if c.per_room], [c for c in charges if not c.per_room], rates
    )


def _next_sort(session: Session, model: type[TariffRoom] | type[TariffCharge]) -> int:
    rows = session.scalars(select(model.sort)).all()
    return max(rows, default=0) + 1


def _name(text: str, longest: int) -> str:
    name = " ".join(text.split())
    if not name:
        raise TariffError("Type a name.")
    if len(name) > longest:
        raise TariffError(f"Keep the name to {longest} characters.")
    return name


def add_room(session: Session, *, name: str, icu: bool, actor_id: str, now: datetime) -> TariffRoom:
    clean = _name(name, 60)
    taken = {r.name.casefold() for r in card(session, include_off=True).rooms}
    if clean.casefold() in taken:
        raise TariffError("There is already a room category with that name.")
    room = TariffRoom(name=clean, icu=icu, sort=_next_sort(session, TariffRoom))
    session.add(room)
    session.flush()
    audit.record(session, action="tariff.room_added", now=now, actor_id=actor_id,
                 entity_type="tariff_room", entity_id=room.id, detail={"icu": icu})  # fmt: skip
    return room


def add_charge(
    session: Session, *, name: str, unit: str, per_room: bool, actor_id: str, now: datetime,
    room_rent: bool = False,
) -> TariffCharge:  # fmt: skip
    clean = _name(name, 120)
    if unit not in set(Unit):
        raise TariffError("Choose how it is charged.")
    if not per_room and unit == Unit.STAY:
        raise TariffError("A charge made once a stay belongs with the room charges.")
    taken = {
        c.name.casefold()
        for c in session.scalars(select(TariffCharge).where(TariffCharge.deleted.is_(False)))
    }
    if clean.casefold() in taken:
        raise TariffError("That charge is already on the card.")
    charge = TariffCharge(name=clean, unit=unit, per_room=per_room, room_rent=room_rent,
                          sort=_next_sort(session, TariffCharge))  # fmt: skip
    session.add(charge)
    session.flush()
    audit.record(session, action="tariff.charge_added", now=now, actor_id=actor_id,
                 entity_type="tariff_charge", entity_id=charge.id,
                 detail={"unit": unit, "per_room": per_room})  # fmt: skip
    return charge


def start_from_usual(session: Session, *, actor_id: str, now: datetime) -> None:
    """Fill an empty card with the usual rooms and particulars, rates blank."""
    if not card(session, include_off=True).empty:
        raise TariffError("The tariff card already has entries.")
    for name, icu in STARTER_ROOMS:
        add_room(session, name=name, icu=icu, actor_id=actor_id, now=now)
    for name, unit, rent in STARTER_ROOM_CHARGES:
        add_charge(session, name=name, unit=unit, per_room=True, room_rent=rent,
                   actor_id=actor_id, now=now)  # fmt: skip
    for name, unit in STARTER_EXTRAS:
        add_charge(session, name=name, unit=unit, per_room=False, actor_id=actor_id, now=now)


def _check(rate: int | None) -> int | None:
    if rate is not None and not 0 <= rate <= MAX_RATE_PAISE:
        raise TariffError("A rate must be between ₹0 and ₹1,00,00,000.")
    return rate


@dataclass(frozen=True)
class Changes:
    room_rates: dict[tuple[str, str], int | None]  # (charge id, room id) -> paise or blank
    extra_rates: dict[str, int | None]
    off: frozenset[str]  # ids of rooms and charges to switch off; the rest of those shown are on


def save(session: Session, changes: Changes, *, actor_id: str, now: datetime) -> int:
    """Store the rates typed on the card screen. Returns how many values changed."""
    current = card(session, include_off=True)
    existing = {
        (r.charge_id, r.room_id): r
        for r in session.scalars(select(TariffRoomRate).where(TariffRoomRate.deleted.is_(False)))
    }
    room_ids = {r.id for r in current.rooms}
    charge_ids = {c.id for c in current.room_charges}
    changed = 0
    for (charge_id, room_id), rate in changes.room_rates.items():
        if charge_id not in charge_ids or room_id not in room_ids:
            continue
        row = existing.get((charge_id, room_id))
        if row is None:
            session.add(
                TariffRoomRate(charge_id=charge_id, room_id=room_id, rate_paise=_check(rate))
            )
            changed += rate is not None
        elif row.rate_paise != rate:
            row.rate_paise = _check(rate)
            changed += 1
    extras = {c.id: c for c in current.extras}
    for charge_id, rate in changes.extra_rates.items():
        extra = extras.get(charge_id)
        if extra is not None and extra.rate_paise != rate:
            extra.rate_paise = _check(rate)
            changed += 1
    things: list[TariffRoom | TariffCharge] = [
        *current.rooms,
        *current.room_charges,
        *current.extras,
    ]
    for thing in things:
        on = thing.id not in changes.off
        if thing.active != on:
            thing.active = on
            changed += 1
    session.flush()
    if changed:
        audit.record(session, action="tariff.rates_changed", now=now, actor_id=actor_id,
                     entity_type="tariff", entity_id="card",
                     detail={"changed": changed})  # fmt: skip
    return changed


# ---- importing a card from a CSV file ---------------------------------------------------------
#
# One row per particular. "Particular" and "Charged" (once a stay / per day / each time) come
# first; a row with amounts under room columns (any other heading but "Rate") is a room charge,
# a row with an amount under "Rate" is an extra. Rooms and particulars not yet on the card are
# added; ones already there (same name, any case) get the rates in the file. Blank stays blank.

MAX_IMPORT_BYTES = 200_000
UNIT_WORDS = {
    "once a stay": Unit.STAY, "once": Unit.STAY, "stay": Unit.STAY, "per stay": Unit.STAY,
    "per day": Unit.DAY, "day": Unit.DAY, "daily": Unit.DAY, "/day": Unit.DAY,
    "each time": Unit.USE, "per use": Unit.USE, "use": Unit.USE, "each": Unit.USE, "": Unit.USE,
}  # fmt: skip


def _amount(text: str, where: str) -> int | None:
    cleaned = text.replace(",", "").replace("₹", "").replace("/-", "").strip()
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise TariffError(f"{where}: {text!r} is not an amount in rupees.") from error
    paise = value * 100
    if not value.is_finite() or paise != paise.to_integral_value():
        raise TariffError(f"{where}: {text!r} is not an amount in rupees.")
    return _check(int(paise))


def import_csv(session: Session, data: bytes, *, actor_id: str, now: datetime) -> int:
    """Add or update the card from a CSV file. Returns how many particulars it named."""
    if len(data) > MAX_IMPORT_BYTES:
        raise TariffError("The file is too large for a tariff card.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise TariffError("Save the file as CSV (UTF-8) and try again.") from error
    reader = csv.reader(io.StringIO(text))
    heads = [h.strip() for h in next(reader, [])]
    lowered = [h.casefold() for h in heads]
    if lowered[:2] != ["particular", "charged"]:
        raise TariffError('The first two columns must be "Particular" and "Charged".')
    rate_at = lowered.index("rate") if "rate" in lowered else None
    room_columns = [(i, h) for i, h in enumerate(heads[2:], 2) if h and i != rate_at]
    current = card(session, include_off=True)
    rooms = {r.name.casefold(): r for r in current.rooms}
    for _, name in room_columns:
        if name.casefold() not in rooms:
            rooms[name.casefold()] = add_room(session, name=name, icu="icu" in name.casefold(),
                                              actor_id=actor_id, now=now)  # fmt: skip
    charges = {c.name.casefold(): c for c in [*current.room_charges, *current.extras]}
    room_rates: dict[tuple[str, str], int | None] = {}
    extra_rates: dict[str, int | None] = {}
    named = 0
    for number, row in enumerate(reader, 2):
        cells = [c.strip() for c in row] + [""] * len(heads)
        name = " ".join(cells[0].split())
        if not name:
            continue
        unit = UNIT_WORDS.get(cells[1].casefold())
        if unit is None:
            raise TariffError(
                f"Line {number}: charged {cells[1]!r}: use once a stay, per day or each time."
            )
        where = f"Line {number} ({name})"
        per_room = {rooms[h.casefold()].id: _amount(cells[i], where) for i, h in room_columns}
        flat = _amount(cells[rate_at], where) if rate_at is not None else None
        is_room = any(v is not None for v in per_room.values())
        charge = charges.get(name.casefold())
        if charge is None:
            charge = add_charge(session, name=name, unit=unit,
                                per_room=is_room or unit == Unit.STAY,
                                room_rent=name.casefold().startswith("bed"), actor_id=actor_id,
                                now=now)  # fmt: skip
            charges[name.casefold()] = charge
        if charge.per_room:
            room_rates.update({(charge.id, room_id): v for room_id, v in per_room.items()})
        else:
            extra_rates[charge.id] = flat
        named += 1
    if not named:
        raise TariffError("The file has no particulars in it.")
    on_now = card(session, include_off=True)
    things: list[TariffRoom | TariffCharge] = [*on_now.rooms, *on_now.room_charges, *on_now.extras]
    off = frozenset(x.id for x in things if not x.active)
    save(session, Changes(room_rates, extra_rates, off), actor_id=actor_id, now=now)
    audit.record(session, action="tariff.imported", now=now, actor_id=actor_id,
                 entity_type="tariff", entity_id="card", detail={"particulars": named})  # fmt: skip
    return named
