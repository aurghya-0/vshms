"""Setting up wards and beds: bed categories with their daily rates, wards, and beds.

Names are checked for duplicates here rather than by a database constraint, so two computers
that each add a ward while offline do not fail to sync; the list simply shows both.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.db import this_site
from vshms.ipd.models import Bed, BedCategory, Ward

MAX_BEDS_AT_ONCE = 100
MAX_RATE_PAISE = 10_000_000 * 100  # one crore a day: anything above is a typing mistake


class WardError(Exception):
    """A ward or bed change was refused; the message says why in plain words."""


@dataclass(frozen=True)
class Rates:
    bed_paise: int
    nursing_paise: int = 0
    visit_paise: int = 0


@dataclass(frozen=True)
class WardBeds:
    ward: Ward
    beds: list[tuple[Bed, BedCategory]]


def parse_rupees(raw: str, *, what: str, required: bool = False) -> int:
    """An amount typed in rupees ('1500', '1,500.50', '₹ 800') as paise. Blank is 0."""
    cleaned = raw.replace(",", "").replace("₹", "").strip()
    if not cleaned:
        if required:
            raise WardError(f"Enter the {what}")
        return 0
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise WardError(f"The {what} should be an amount in rupees, like 1500") from error
    paise = value * 100
    if not value.is_finite() or value < 0 or paise != paise.to_integral_value():
        raise WardError(f"The {what} should be an amount in rupees, like 1500")
    if paise > MAX_RATE_PAISE:
        raise WardError(f"The {what} looks too large")
    return int(paise)


def _record(
    session: Session, action: str, entity_type: str, entity_id: str, actor_id: str,
    now: datetime, detail: dict[str, str | int] | None = None,
) -> None:  # fmt: skip
    audit.record(session, action=action, now=now, actor_id=actor_id, entity_type=entity_type,
                 entity_id=entity_id, detail=detail or {})  # fmt: skip


def _clean_name(raw: str, what: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise WardError(f"Enter the {what} name")
    if len(name) > 60:
        raise WardError(f"Keep the {what} name under 60 letters")
    return name


# ---- reading ----------------------------------------------------------------------------------


def categories(session: Session) -> list[BedCategory]:
    return list(
        session.scalars(
            select(BedCategory)
            .where(BedCategory.deleted.is_(False))
            .order_by(BedCategory.active.desc(), BedCategory.name)
        )
    )


def wards(session: Session) -> list[WardBeds]:
    """This branch's wards, each with its beds in label order (out-of-service beds included).
    Wards sync hospital-wide (admissions point at their beds), so other branches' are left out."""
    result = []
    for ward in session.scalars(
        select(Ward)
        .where(Ward.deleted.is_(False), Ward.site_id == this_site(session))
        .order_by(Ward.active.desc(), Ward.name)
    ):
        rows = session.execute(
            select(Bed, BedCategory)
            .join(BedCategory, BedCategory.id == Bed.category_id)
            .where(Bed.ward_id == ward.id, Bed.deleted.is_(False))
            .order_by(func.length(Bed.label), Bed.label)
        ).all()
        result.append(WardBeds(ward, [(bed, category) for bed, category in rows]))
    return result


def bed_count(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(Bed).join(Ward, Ward.id == Bed.ward_id)
        .where(Bed.deleted.is_(False), Bed.active.is_(True), Ward.site_id == this_site(session))
    ) or 0  # fmt: skip


# ---- bed categories ---------------------------------------------------------------------------


def _check_rates(rates: Rates) -> None:
    if rates.bed_paise <= 0:
        raise WardError("Enter the bed charge per day")


def add_category(
    session: Session, *, name: str, icu: bool, rates: Rates, actor_id: str, now: datetime
) -> BedCategory:
    clean = _clean_name(name, "category")
    taken = {c.name.casefold() for c in categories(session)}
    if clean.casefold() in taken:
        raise WardError(f"There is already a category called {clean}")
    _check_rates(rates)
    category = BedCategory(
        name=clean, icu=icu, bed_rate_paise=rates.bed_paise,
        nursing_rate_paise=rates.nursing_paise, visit_rate_paise=rates.visit_paise,
    )  # fmt: skip
    session.add(category)
    session.flush()
    _record(session, "ipd.category.created", "bed_category", category.id, actor_id, now)
    return category


def change_rates(
    session: Session, *, category_id: str, rates: Rates, actor_id: str, now: datetime
) -> BedCategory:
    """New daily rates for a category. Charges already made keep the rate they were made at."""
    category = session.get(BedCategory, category_id)
    if category is None or category.deleted:
        raise WardError("No such bed category")
    _check_rates(rates)
    before = (category.bed_rate_paise, category.nursing_rate_paise, category.visit_rate_paise)
    category.bed_rate_paise = rates.bed_paise
    category.nursing_rate_paise = rates.nursing_paise
    category.visit_rate_paise = rates.visit_paise
    if before != (rates.bed_paise, rates.nursing_paise, rates.visit_paise):
        _record(session, "ipd.category.rates_changed", "bed_category", category.id, actor_id, now,
                {"bed_paise_before": before[0], "bed_paise": rates.bed_paise})  # fmt: skip
    return category


# ---- wards and beds ---------------------------------------------------------------------------


def add_ward(session: Session, *, name: str, actor_id: str, now: datetime) -> Ward:
    clean = _clean_name(name, "ward")
    if clean.casefold() in {w.ward.name.casefold() for w in wards(session)}:
        raise WardError(f"There is already a ward called {clean}")
    ward = Ward(name=clean)
    session.add(ward)
    session.flush()
    _record(session, "ipd.ward.created", "ward", ward.id, actor_id, now)
    return ward


_TRAILING_NUMBER = re.compile(r"^(.*?)(\d+)$")


def bed_labels(first: str, count: int) -> list[str]:
    """Labels for ``count`` beds starting at ``first``: 'G-08', 3 -> G-08, G-09, G-10.
    Leading zeros are kept ('G-08' -> 'G-09', '9' -> '10')."""
    label = first.strip().upper()
    if not label:
        raise WardError("Enter the bed number, like G-01")
    if len(label) > 16:
        raise WardError("Keep the bed number under 16 letters")
    if not 1 <= count <= MAX_BEDS_AT_ONCE:
        raise WardError(f"Add between 1 and {MAX_BEDS_AT_ONCE} beds at a time")
    if count == 1:
        return [label]
    match = _TRAILING_NUMBER.match(label)
    if match is None:
        raise WardError("To add several beds, end the first bed number with a number, like G-01")
    prefix, digits = match.groups()
    start = int(digits)
    labels = [f"{prefix}{start + i:0{len(digits)}d}" for i in range(count)]
    if any(len(x) > 16 for x in labels):
        raise WardError("Keep the bed number under 16 letters")
    return labels


def add_beds(
    session: Session, *, ward_id: str, first_label: str, count: int, room: str,
    category_id: str, actor_id: str, now: datetime,
) -> list[Bed]:  # fmt: skip
    """Add one bed, or a run of beds numbered on from ``first_label``."""
    ward = session.get(Ward, ward_id)
    if ward is None or ward.deleted:
        raise WardError("No such ward")
    category = session.get(BedCategory, category_id)
    if category is None or category.deleted or not category.active:
        raise WardError("Choose a bed category")
    labels = bed_labels(first_label, count)
    room_label = room.strip().upper()
    if len(room_label) > 16:
        raise WardError("Keep the room number under 16 letters")
    existing = set(
        session.scalars(select(Bed.label).where(Bed.ward_id == ward.id, Bed.deleted.is_(False)))
    )
    clash = [x for x in labels if x in existing]
    if clash:
        raise WardError(f"{ward.name} already has bed {clash[0]}")
    beds = [Bed(ward_id=ward.id, label=x, room=room_label, category_id=category.id) for x in labels]
    session.add_all(beds)
    session.flush()
    _record(session, "ipd.beds.created", "ward", ward.id, actor_id, now,
            {"beds": len(beds), "category_id": category.id})  # fmt: skip
    return beds


def set_bed_in_service(
    session: Session, *, bed_id: str, in_service: bool, actor_id: str, now: datetime
) -> Bed:
    """Take a bed out of service (broken, being repaired) or bring it back. Nothing is deleted."""
    bed = session.get(Bed, bed_id)
    if bed is None or bed.deleted:
        raise WardError("No such bed")
    if bed.active != in_service:
        bed.active = in_service
        action = "ipd.bed.in_service" if in_service else "ipd.bed.out_of_service"
        _record(session, action, "bed", bed.id, actor_id, now)
    return bed
