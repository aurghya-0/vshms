"""Idempotent CSV loaders for the reference datasets (task C5).

``vshms masters load <dataset> --file F --source S --licence L``. The source and the licence are
required and are stored with the data, so nothing can be loaded without saying where it came
from. Loading the same file twice changes nothing; loading a corrected file updates the rows. A
file with any bad row is refused whole, with the first problems listed: nothing is half loaded.

No dataset is bundled except a tiny synthetic sample for development. The real files (the PIN
code directory, the National List of Essential Medicines, a lab test list reviewed by a doctor)
are fetched by the hospital's administrator; see ``masters/README.md`` for sources and licences.
"""

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.masters.models import Dataset, GenericDrug, LabTest, PinCode


class MastersError(Exception):
    """A dataset could not be loaded; the message says why in plain words."""


@dataclass
class LoadResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.unchanged


def _decimal(value: str) -> Decimal | None:
    if value == "":
        return None
    try:
        return Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{value!r} is not a number") from error


def _pin(row: dict[str, str]) -> dict[str, Any]:
    pin = row["pin"]
    if not (len(pin) == 6 and pin.isascii() and pin.isdigit() and pin[0] != "0"):
        raise ValueError("a PIN code is 6 digits and does not start with 0")
    return {"pin": pin, "office": row["office"], "district": row["district"], "state": row["state"]}


def _drug(row: dict[str, str]) -> dict[str, Any]:
    pack_size = row.get("pack_size") or "1"
    if not (pack_size.isdigit() and int(pack_size) >= 1):
        raise ValueError("pack_size is a whole number, at least 1")
    return {
        "name": row["name"], "form": row["form"], "strength": row.get("strength", ""),
        "category": row.get("category", ""), "source": row.get("source", ""),
        "code": row.get("code", ""), "unit": row.get("unit", ""), "pack_size": int(pack_size),
        "pack": row.get("pack", ""),
    }  # fmt: skip


def _lab(row: dict[str, str]) -> dict[str, Any]:
    sex = (row.get("sex") or "A").upper()
    if sex not in {"A", "M", "F"}:
        raise ValueError("sex is A (any), M or F")
    low, high = _decimal(row.get("ref_low", "")), _decimal(row.get("ref_high", ""))
    if low is not None and high is not None and low > high:
        raise ValueError("ref_low is above ref_high")
    age_min = int(row.get("age_min_days") or 0)
    age_max = int(row.get("age_max_days") or 43800)
    if not 0 <= age_min < age_max:
        raise ValueError("age_min_days must be below age_max_days")
    return {
        "code": row["code"], "name": row["name"], "specimen": row.get("specimen", ""),
        "unit": row.get("unit", ""), "sex": sex, "age_min_days": age_min,
        "age_max_days": age_max, "ref_low": low, "ref_high": high,
        "reviewed_by": row.get("reviewed_by", ""),
    }  # fmt: skip


@dataclass(frozen=True)
class Spec:
    model: type
    required: tuple[str, ...]  # columns the file must have, and every row must fill
    key: tuple[str, ...]  # the natural key: rows with the same key are the same record
    parse: Callable[[dict[str, str]], dict[str, Any]]


SPECS: dict[str, Spec] = {
    "pincodes": Spec(PinCode, ("pin", "office", "district", "state"), ("pin", "office"), _pin),
    # Strength may be empty: Jan Aushadhi names carry it ("Paracetamol Tablets IP 500 mg").
    "drugs": Spec(
        GenericDrug, ("name", "form"), ("source", "code", "name", "form", "strength"), _drug
    ),
    "labtests": Spec(
        LabTest,
        ("code", "name"),
        ("code", "sex", "age_min_days", "age_max_days"),
        _lab,
    ),
}


def _rows(text: str, spec: Spec) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text))
    columns = {c.strip() for c in (reader.fieldnames or [])}
    missing = [c for c in spec.required if c not in columns]
    if missing:
        raise MastersError(f"The file is missing the column(s): {', '.join(missing)}.")
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def load_text(
    session: Session, dataset: str, text: str, *, source: str, licence: str, now: datetime
) -> LoadResult:
    """Load CSV ``text`` into ``dataset``. The caller commits."""
    spec = SPECS.get(dataset)
    if spec is None:
        raise MastersError(f"Unknown dataset {dataset!r}. Choose one of: {', '.join(SPECS)}.")
    if not source.strip() or not licence.strip():
        raise MastersError("Say where the data came from (--source) and its licence (--licence).")
    rows = _rows(text, spec)
    result = LoadResult()
    parsed: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for number, row in enumerate(rows, start=2):  # row 1 is the header
        blank = [c for c in spec.required if not row.get(c)]
        try:
            if blank:
                raise ValueError(f"{', '.join(blank)} is empty")
            values = spec.parse(row)
        except (ValueError, KeyError) as error:
            result.problems.append(f"line {number}: {error}")
            continue
        key = tuple(values[k] for k in spec.key)
        if key in seen:
            result.problems.append(f"line {number}: the same record appears twice")
            continue
        seen.add(key)
        parsed.append(values)
    if result.problems:
        shown = "; ".join(result.problems[:5])
        more = f" (and {len(result.problems) - 5} more)" if len(result.problems) > 5 else ""
        raise MastersError(f"Nothing was loaded. {len(result.problems)} bad row(s): {shown}{more}")

    existing: dict[tuple[Any, ...], Any] = {}
    record_row: Any
    for record_row in session.scalars(select(spec.model)).all():
        existing[tuple(getattr(record_row, k) for k in spec.key)] = record_row
    for values in parsed:
        current = existing.get(tuple(values[k] for k in spec.key))
        if current is None:
            session.add(spec.model(**values))
            result.inserted += 1
        elif any(getattr(current, k) != v for k, v in values.items()):
            for k, v in values.items():
                setattr(current, k, v)
            result.updated += 1
        else:
            result.unchanged += 1
    session.flush()

    total = session.scalar(select(func.count()).select_from(spec.model)) or 0
    record = session.get(Dataset, dataset) or Dataset(name=dataset)
    record.source, record.licence, record.loaded_at, record.row_count = source, licence, now, total
    session.add(record)
    audit.record(
        session, action="masters.loaded", now=now, entity_type="dataset", entity_id=dataset,
        detail={"inserted": result.inserted, "updated": result.updated,
                "unchanged": result.unchanged},
    )  # fmt: skip
    return result


def load_file(
    session: Session, dataset: str, path: Path, *, source: str, licence: str, now: datetime
) -> LoadResult:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise MastersError(f"Could not read {path}: {error}") from error
    return load_text(session, dataset, text, source=source, licence=licence, now=now)


# ---- lookups -----------------------------------------------------------------------------------


def lookup_pin(session: Session, pin: str) -> tuple[str, str] | None:
    """District and state for a PIN code, from the loaded directory (offline). When post offices
    of one PIN disagree, the most common answer wins. ``None`` if the PIN is not loaded."""
    rows = session.execute(
        select(PinCode.district, PinCode.state, func.count().label("n"))
        .where(PinCode.pin == pin.strip())
        .group_by(PinCode.district, PinCode.state)
        .order_by(func.count().desc(), PinCode.district)
    ).first()
    return (rows[0], rows[1]) if rows else None
