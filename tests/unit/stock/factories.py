"""Small factories and constants for stock and pharmacy tests (synthetic data only)."""

from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from vshms.stock import services
from vshms.stock.models import Batch, DrugSchedule, Item, Store, StoreKind, Supplier

TODAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
USER = "user-pharmacist-1"


def make_item(
    session: Session,
    code: str = "PARA500",
    *,
    kind: StoreKind = StoreKind.PHARMACY,
    schedule: DrugSchedule = DrugSchedule.NONE,
    pack_size: int = 10,
    gst_rate_bp: int | None = 1200,
    reorder_level: int = 0,
) -> Item:
    return services.create_item(
        session, code=code, name=f"Item {code}", store_kind=kind, unit="tablet",
        generic_name=f"Generic {code}" if kind == StoreKind.PHARMACY else "",
        pack_size=pack_size, gst_rate_bp=gst_rate_bp, schedule=schedule,
        reorder_level=reorder_level,
    )  # fmt: skip


def receive(
    session: Session,
    store: Store,
    supplier: Supplier,
    item: Item,
    *,
    quantity: int,
    batch_no: str = "B1",
    expiry: date = date(2027, 12, 31),
    mrp_paise: int = 3000,
    rate_paise: int = 2000,
    free: int = 0,
    today: date = TODAY,
) -> Batch:
    grn = services.receive_goods(
        session, store_id=store.id, supplier_id=supplier.id, supplier_invoice_no="INV-1",
        supplier_invoice_date=today,
        lines=[
            services.GrnLineInput(
                item.id, batch_no, expiry, quantity, mrp_paise, rate_paise, free_quantity=free
            )
        ],
        device_code="1", actor_id=USER, today=today,
        now=datetime(today.year, today.month, today.day, 9, 0, tzinfo=UTC),
    )  # fmt: skip
    line = grn.lines[0]
    batch = session.get(Batch, line.batch_id)
    assert batch is not None
    return batch
