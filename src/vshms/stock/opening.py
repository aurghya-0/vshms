"""Opening stock: load the stock a hospital already has on its shelves from a CSV file.

Owner's decisions (05-12-2026):

- a row naming a medicine not yet in VSHMS creates it, matched first by item code, then by the
  exact name (ignoring case);
- every row becomes one ``OPENING`` movement, its own kind, so it is never mistaken for goods
  received from a supplier or for a stock count correction;
- the quantity counts loose units (tablets, ml, pieces), the way stock is counted everywhere;
- a batch already in the store is refused, so importing the same file twice adds nothing.
  To correct a count later, use the stock count on the batch.

Checking and importing are the same code: the screen imports inside the transaction and rolls
back to show the check, so what the check shows is exactly what the import does. A refused row is
skipped and the rest go in; fixing the refused rows and importing the whole file again adds only
those, because the rows already in are then refused as repeats.
"""

import csv
import io
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.core.ids import uuid7
from vshms.stock import services
from vshms.stock.errors import StockError
from vshms.stock.models import (
    Batch,
    DrugSchedule,
    Item,
    MovementKind,
    StockMovement,
    Store,
)

MAX_BYTES = 2_000_000
MAX_ROWS = 5_000

# Every column the file may have, in the order the sample file lists them.
COLUMNS = (
    "code", "name", "composition", "unit", "pack_size", "batch_no", "expiry", "quantity", "mrp",
    "purchase_rate", "gst_percent", "hsn_code", "schedule",
)  # fmt: skip
REQUIRED = ("name", "batch_no", "expiry", "quantity")
# Other names hospitals' own software and spreadsheets commonly use for the same columns.
ALIASES = {
    "item_code": "code", "medicine_code": "code",
    "item": "name", "item_name": "name", "medicine": "name", "medicine_name": "name",
    "brand": "name", "brand_name": "name", "product": "name",
    "generic": "composition", "generic_name": "composition", "salt": "composition",
    "pack": "pack_size", "units_per_pack": "pack_size",
    "batch": "batch_no", "batch_number": "batch_no",
    "exp": "expiry", "expiry_date": "expiry", "exp_date": "expiry",
    "qty": "quantity", "stock": "quantity", "loose_units": "quantity", "closing_stock": "quantity",
    "rate": "purchase_rate", "purchase_price": "purchase_rate", "cost": "purchase_rate",
    "gst": "gst_percent", "gst_rate": "gst_percent",
    "hsn": "hsn_code",
}  # fmt: skip
SAMPLE = (
    "code,name,composition,unit,pack_size,batch_no,expiry,quantity,mrp,purchase_rate,"
    "gst_percent,hsn_code,schedule\n"
    ",Paracip 500,Paracetamol 500 mg,tablet,10,PC2611,31-03-2028,340,20.50,14.10,,,\n"
    ",Paracip 500,Paracetamol 500 mg,tablet,10,PC2702,08/2028,100,21.00,14.60,,,\n"
    ",Azee 500,Azithromycin 500 mg,tablet,3,AZ5521,30-11-2027,27,71.30,52.00,,,H\n"
    ",Cofex syrup,Dextromethorphan 10 mg/5 ml,ml,100,CF1190,06/2027,800,98.00,70.00,,,\n"
)


class OpeningStockError(StockError):
    """The file as a whole cannot be read; nothing was imported."""


@dataclass
class Row:
    line: int  # line in the file; the header is line 1
    values: dict[str, str]
    name: str = ""
    batch_no: str = ""
    expiry: date | None = None
    quantity: int = 0
    item_code: str = ""
    new_item: bool = False
    problem: str = ""


@dataclass
class OpeningResult:
    store: Store
    reference: str  # put on every movement, so the import can be found again
    rows: list[Row] = field(default_factory=list)
    ignored_columns: list[str] = field(default_factory=list)

    @property
    def imported(self) -> list[Row]:
        return [r for r in self.rows if not r.problem]

    @property
    def refused(self) -> list[Row]:
        return [r for r in self.rows if r.problem]

    @property
    def new_items(self) -> int:
        return len({r.item_code for r in self.imported if r.new_item})

    @property
    def units(self) -> int:
        return sum(r.quantity for r in self.imported)


# ---------------------------------------------------------------- reading the file


def _column(header: str) -> str:
    key = "_".join(header.strip().lower().replace("-", " ").replace(".", " ").split())
    return ALIASES.get(key, key)


def _decode(data: bytes) -> str:
    """UTF-8 (with or without Excel's mark); else Excel's older Windows encoding."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_file(data: bytes) -> tuple[list[Row], list[str]]:
    """The file's rows and the columns that will be ignored. Raises ``OpeningStockError`` if the
    file as a whole cannot be used."""
    if not data.strip():
        raise OpeningStockError("The file is empty")
    if len(data) > MAX_BYTES:
        raise OpeningStockError("The file is larger than 2 MB; split it into smaller files")
    text = _decode(data)
    # Commas, or the semicolons and tabs some regional Excel settings save with.
    first = text.splitlines()[0] if text else ""
    delimiter = next((d for d in ",;\t" if d in first), ",")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(reader, [])
    columns = [_column(h) for h in header]
    missing = [c for c in REQUIRED if c not in columns]
    if missing:
        raise OpeningStockError(
            "The first line must name the columns; missing: " + ", ".join(missing)
        )
    ignored = [h.strip() for h, c in zip(header, columns, strict=True) if c not in COLUMNS]
    rows: list[Row] = []
    for line, cells in enumerate(reader, start=2):
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) == MAX_ROWS:
            raise OpeningStockError(f"The file has more than {MAX_ROWS:,} rows; split it")
        values = {
            c: " ".join(v.split()) for c, v in zip(columns, cells, strict=False) if c in COLUMNS
        }
        rows.append(Row(line=line, values=values))
    if not rows:
        raise OpeningStockError("The file has a header line but no rows")
    return rows, ignored


# ---------------------------------------------------------------- reading one value


def parse_expiry(raw: str) -> date:
    """An expiry as printed on strips and in registers: DD-MM-YYYY, DD/MM/YYYY, YYYY-MM-DD, or
    a month alone (MM/YYYY, MM-YY), which means the last day of that month."""
    parts = [p for p in raw.replace("/", "-").replace(".", "-").split("-") if p]
    if not parts or not all(p.isdigit() for p in parts):
        raise ValueError("expiry must be a date like 31-03-2028 or a month like 03/2028")
    numbers = [int(p) for p in parts]
    try:
        if len(parts) == 3 and len(parts[0]) == 4:
            return date(numbers[0], numbers[1], numbers[2])
        if len(parts) == 3:
            return date(_year(parts[2]), numbers[1], numbers[0])
        if len(parts) == 2:
            year, month = _year(parts[1]), numbers[0]
            return date(year, month, monthrange(year, month)[1])
    except ValueError as error:
        raise ValueError(f"{raw} is not a real date") from error
    raise ValueError("expiry must be a date like 31-03-2028 or a month like 03/2028")


def _year(raw: str) -> int:
    if len(raw) == 2:
        return 2000 + int(raw)
    if len(raw) == 4:
        return int(raw)
    raise ValueError("write the year with 4 digits")


def parse_rupees(raw: str, what: str) -> int:
    """Rupees as typed ('20.50', '₹1,250') in paise."""
    cleaned = raw.replace("₹", "").replace("Rs.", "").replace("Rs", "").replace(",", "").strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValueError(f"{what} must be an amount in rupees, like 20.50") from error
    if not value.is_finite() or value < 0 or value != value.quantize(Decimal("0.01")):
        raise ValueError(f"{what} must be an amount in rupees, like 20.50")
    return int(value * 100)


def _whole(raw: str, what: str, *, least: int) -> int:
    cleaned = raw.replace(",", "")
    if not cleaned.isdigit() or int(cleaned) < least:
        raise ValueError(f"{what} must be a whole number of at least {least}")
    return int(cleaned)


def _gst(raw: str) -> int | None:
    if not raw:
        return None
    try:
        value = Decimal(raw.replace("%", "").strip())
    except InvalidOperation as error:
        raise ValueError("GST must be a percentage, like 12") from error
    if not value.is_finite() or not 0 <= value <= 100:
        raise ValueError("GST must be between 0 and 100")
    return int(value * 100)


def _schedule(raw: str) -> DrugSchedule:
    if not raw or raw.lower() in {"none", "-", "no"}:
        return DrugSchedule.NONE
    for schedule in DrugSchedule:
        if raw.upper().removeprefix("SCHEDULE ").strip() == schedule.value.upper():
            return schedule
    raise ValueError("schedule must be empty, H, H1, X or NDPS")


# ---------------------------------------------------------------- one row


def _find_item(session: Session, store: Store, code: str, name: str) -> Item | None:
    if code:
        item = session.scalar(select(Item).where(Item.code == code.upper()))
        if item is not None and item.store_kind != store.kind:
            raise ValueError(f"item {item.code} is not kept in a {store.kind} store")
        return item
    found = list(
        session.scalars(
            select(Item).where(
                func.lower(Item.name) == name.lower(),
                Item.store_kind == store.kind,
                Item.deleted.is_(False),
            )
        )
    )
    if len(found) > 1:
        raise ValueError(f"{len(found)} items are named {name}; add the item code to the row")
    return found[0] if found else None


def _new_item(session: Session, store: Store, row: Row, code: str) -> Item:
    v = row.values
    return services.create_item(
        session,
        code=code or _next_code(session),
        name=row.name,
        store_kind=store.kind,
        generic_name=v.get("composition", ""),
        catalogue_code=v.get("catalogue_code", ""),
        unit=(v.get("unit") or "piece").lower()[:16],
        pack_size=_whole(v.get("pack_size") or "1", "pack size", least=1),
        hsn_code=v.get("hsn_code", "")[:8],
        gst_rate_bp=_gst(v.get("gst_percent", "")),
        schedule=_schedule(v.get("schedule", "")),
    )


def _next_code(session: Session) -> str:
    number = session.scalar(select(func.count()).select_from(Item)) or 0
    while True:
        number += 1
        code = f"ITM-{number:05d}"
        if session.scalar(select(Item.id).where(Item.code == code)) is None:
            return code


def _post_row(
    session: Session, store: Store, row: Row, *, reference: str, reason: str, actor_id: str,
    now: datetime, chosen: Item | None = None,
) -> None:  # fmt: skip
    """Check one row and, if it is acceptable, write it. Raises ``ValueError`` or
    ``StockError`` before anything is written for a row that is refused. ``chosen`` is a
    medicine picked on screen, used instead of matching by code and name."""
    v = row.values
    row.name, row.batch_no = v.get("name", ""), v.get("batch_no", "").upper()
    code = v.get("code", "").upper()
    if not row.name:
        raise ValueError("the name is empty")
    if not row.batch_no:
        raise ValueError("the batch number is empty")
    if len(row.batch_no) > 40 or len(row.name) > 120 or len(code) > 24:
        raise ValueError("the name, code or batch number is too long")
    row.expiry = parse_expiry(v.get("expiry", ""))
    row.quantity = _whole(v.get("quantity", ""), "quantity", least=1)
    mrp_raw, rate_raw = v.get("mrp", ""), v.get("purchase_rate", "")
    # Both are optional: a batch without an MRP is dispensed with no amount until one is set
    # on its stock card (docs/STOCK.md, optional prices).
    mrp = parse_rupees(mrp_raw or "0", "MRP")
    rate = parse_rupees(rate_raw or "0", "purchase rate")

    if chosen is not None and chosen.store_kind != store.kind:
        raise ValueError(f"{chosen.name} is not kept in a {store.kind} store")
    item = chosen or _find_item(session, store, code, row.name)
    if item is not None:
        pack = v.get("pack_size", "")
        if pack and _whole(pack, "pack size", least=1) != item.pack_size:
            raise ValueError(
                f"pack size {pack} differs from {item.pack_size} for {item.name} in VSHMS"
            )
        batch = session.scalar(
            select(Batch).where(Batch.item_id == item.id, Batch.batch_no == row.batch_no)
        )
        if batch is not None:
            if session.scalar(
                select(StockMovement.id).where(
                    StockMovement.store_id == store.id, StockMovement.batch_id == batch.id
                )
            ):
                raise ValueError("this batch is already in the store; use a stock count instead")
            if batch.expiry != row.expiry or batch.mrp_paise != mrp:
                raise ValueError("this batch is already known with another expiry or MRP")
    else:
        item = _new_item(session, store, row, code)
        row.new_item = True
    row.item_code = item.code
    batch = services.get_or_create_batch(
        session, item_id=item.id, batch_no=row.batch_no, expiry=row.expiry, mrp_paise=mrp,
        rate_paise=rate,
    )  # fmt: skip
    services.record_movement(
        session, store_id=store.id, batch_id=batch.id, kind=MovementKind.OPENING,
        quantity=row.quantity, actor_id=actor_id, now=now, reason=reason, reference=reference,
    )  # fmt: skip


# ---------------------------------------------------------------- the whole file


def load_opening_stock(
    session: Session, *, store_id: str, data: bytes, file_name: str, actor_id: str,
    now: datetime,
) -> OpeningResult:  # fmt: skip
    """Import every acceptable row of ``data`` into the store. The caller commits to keep it,
    or rolls back to show it as a check. Raises ``OpeningStockError`` if the file as a whole
    cannot be used."""
    store = session.get(Store, store_id)
    if store is None or not store.active:
        raise OpeningStockError("Choose a store")
    rows, ignored = read_file(data)
    result = OpeningResult(store=store, reference=f"opening:{uuid7()}", ignored_columns=ignored)
    name = file_name.replace("\\", "/").rsplit("/", 1)[-1][:120] or "file"
    reason = f"Opening stock from {name}"
    for row in rows:
        try:
            _post_row(
                session, store, row, reference=result.reference, reason=reason,
                actor_id=actor_id, now=now,
            )  # fmt: skip
        except (ValueError, StockError) as error:
            row.problem = str(error)
            row.new_item = False
        result.rows.append(row)
    if result.imported:
        audit.record(
            session, action="stock.opening_imported", now=now, actor_id=actor_id,
            entity_type="stock_store", entity_id=store.id,
            detail={"reference": result.reference, "file": name, "rows": len(result.imported),
                    "refused": len(result.refused), "new_items": result.new_items,
                    "units": result.units},
        )  # fmt: skip
    return result


# ---------------------------------------------------------------- one medicine, typed on screen


def enter_line(
    session: Session, *, store_id: str, values: dict[str, str], item_id: str = "",
    actor_id: str, now: datetime,
) -> Row:  # fmt: skip
    """Opening stock of one batch, typed on the screen: a medicine already in VSHMS
    (``item_id``), or a new one described in ``values`` (often filled from the catalogue, whose
    key goes in ``catalogue_code``). Same columns and rules as a file row. Raises
    ``OpeningStockError`` for an unknown store or medicine, ``ValueError`` or ``StockError``
    (nothing written) for a refused entry; the caller commits."""
    store = session.get(Store, store_id)
    if store is None or not store.active:
        raise OpeningStockError("Choose a store")
    chosen = session.get(Item, item_id) if item_id else None
    if item_id and chosen is None:
        raise OpeningStockError("That medicine is no longer in VSHMS; search again")
    kept = {*COLUMNS, "catalogue_code"}
    row = Row(line=0, values={k: " ".join(v.split()) for k, v in values.items() if k in kept})
    if chosen is not None:
        row.values["name"] = chosen.name
        row.values.pop("pack_size", None)
    reference = f"opening:{uuid7()}"
    _post_row(
        session, store, row, reference=reference, reason="Opening stock entered by hand",
        actor_id=actor_id, now=now, chosen=chosen,
    )  # fmt: skip
    audit.record(
        session, action="stock.opening_entered", now=now, actor_id=actor_id,
        entity_type="stock_store", entity_id=store.id,
        detail={"reference": reference, "item": row.item_code, "batch": row.batch_no,
                "units": row.quantity, "new_item": row.new_item},
    )  # fmt: skip
    return row


def recent_lines(
    session: Session, store_id: str, limit: int = 30
) -> list[tuple[StockMovement, Batch, Item]]:
    """The latest opening stock lines in a store, newest first, for the entry screen."""
    query = (
        select(StockMovement, Batch, Item)
        .join(Batch, Batch.id == StockMovement.batch_id)
        .join(Item, Item.id == StockMovement.item_id)
        .where(StockMovement.store_id == store_id, StockMovement.kind == MovementKind.OPENING)
        .order_by(StockMovement.occurred_at.desc(), StockMovement.id.desc())
        .limit(limit)
    )
    return [(m, b, i) for m, b, i in session.execute(query)]


@dataclass(frozen=True)
class RegisterLine:
    """One batch's opening stock, as the opening stock register lists it."""

    movement: StockMovement
    batch: Batch
    item: Item
    value_paise: int  # at the batch's cost per pack, before GST; 0 if no cost was entered


def register(session: Session, store_id: str) -> list[RegisterLine]:
    """The opening stock of a store, by name then batch, without lines that were voided.

    The value is the loose quantity in packs at the batch's cost per pack, in whole paise
    (half a paisa rounds up), so the register's total is the opening stock at cost.
    """
    voided = select(StockMovement.amends_id).where(StockMovement.amends_id.is_not(None))
    query = (
        select(StockMovement, Batch, Item)
        .join(Batch, Batch.id == StockMovement.batch_id)
        .join(Item, Item.id == StockMovement.item_id)
        .where(
            StockMovement.store_id == store_id,
            StockMovement.kind == MovementKind.OPENING,
            StockMovement.id.not_in(voided),
        )
        .order_by(Item.name, Batch.batch_no)
    )
    lines = []
    for movement, batch, item in session.execute(query):
        pack = max(item.pack_size, 1)
        value = (2 * movement.quantity * batch.purchase_rate_paise + pack) // (2 * pack)
        lines.append(RegisterLine(movement, batch, item, value))
    return lines
