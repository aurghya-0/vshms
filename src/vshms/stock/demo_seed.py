"""Synthetic stock for trying the screens: ``uv run python -m vshms.stock.demo_seed``.

Creates one pharmacy, one general store, two suppliers and about thirty items with batches that
show every alert (low stock, near expiry, expired). Everything is invented; the prices are
illustrative, not a price list. Safe to run twice: it does nothing when stores already exist.
Run ``uv run alembic upgrade head`` first.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.config import get_settings
from vshms.core.clock import INDIA
from vshms.db import make_engine, make_session_factory
from vshms.stock import services
from vshms.stock.models import DrugSchedule, Store, StoreKind
from vshms.stock.services import GrnLineInput

SEED_USER = "seed-script"


@dataclass(frozen=True)
class Seed:
    code: str
    name: str
    kind: StoreKind
    unit: str
    pack: int
    mrp: int  # paise per pack
    rate: int  # purchase paise per pack
    gst_bp: int
    qty: int  # packs received in the first batch
    expires_in_days: int
    reorder: int = 0  # base units
    schedule: DrugSchedule = DrugSchedule.NONE
    second_batch: tuple[int, int] | None = None  # (packs, expires in days)


P, H = StoreKind.PHARMACY, StoreKind.HOSPITAL
CATALOGUE = [
    Seed("PARA500", "Paracetamol 500 mg tablet", P, "tablet", 10, 2500, 1500, 1200, 80, 540, 200),
    Seed("PARA650", "Paracetamol 650 mg tablet", P, "tablet", 15, 3200, 2000, 1200, 40, 420, 100),
    Seed("AMOX500", "Amoxicillin 500 mg capsule", P, "capsule", 10, 8900, 5600, 1200, 30, 300, 150,
         DrugSchedule.H, (20, 60)),
    Seed("AZIT500", "Azithromycin 500 mg tablet", P, "tablet", 5, 11800, 7200, 1200, 24, 250, 60,
         DrugSchedule.H),
    Seed("CETZ10", "Cetirizine 10 mg tablet", P, "tablet", 10, 3000, 1700, 1200, 50, 380, 100),
    Seed("PANT40", "Pantoprazole 40 mg tablet", P, "tablet", 15, 14500, 8800, 1200, 8, 200, 150,
         DrugSchedule.H),
    Seed("METF500", "Metformin 500 mg tablet", P, "tablet", 20, 2800, 1600, 1200, 60, 500, 200),
    Seed("AMLO5", "Amlodipine 5 mg tablet", P, "tablet", 15, 3400, 1900, 1200, 45, 480, 150),
    Seed("ORS", "ORS powder sachet", P, "sachet", 1, 2100, 1400, 500, 120, 700, 50),
    Seed("COUGH100", "Cough syrup 100 ml", P, "bottle", 1, 9500, 6200, 1200, 3, 45, 10,
         DrugSchedule.NONE, (12, 400)),
    Seed("IBU400", "Ibuprofen 400 mg tablet", P, "tablet", 15, 3900, 2200, 1200, 20, -20, 60),
    Seed("ALPR025", "Alprazolam 0.25 mg tablet (demo H1)", P, "tablet", 10, 4800, 3000, 1200, 12,
         200, 30, DrugSchedule.H1),
    Seed("TRAM50", "Tramadol 50 mg capsule (demo H1)", P, "capsule", 10, 6200, 3900, 1200, 6, 150,
         30, DrugSchedule.H1),
    Seed("MORPH10", "Morphine 10 mg injection (demo NDPS)", P, "ampoule", 1, 4200, 2600, 1200, 20,
         320, 10, DrugSchedule.NDPS),
    Seed("NS500", "Normal saline 500 ml", P, "bottle", 1, 5800, 3600, 500, 40, 360, 20),
    Seed("GLOVE-M", "Examination gloves, medium", H, "pair", 100, 38000, 27000, 1200, 6, 500, 200),
    Seed("MASK3", "Surgical mask 3-ply", H, "piece", 50, 15000, 9000, 1200, 10, 600, 300),
    Seed("SYR5", "Syringe 5 ml with needle", H, "piece", 100, 52000, 36000, 1200, 8, 540, 300),
    Seed("COTTON", "Absorbent cotton 500 g", H, "roll", 1, 21000, 14000, 500, 12, 800, 6),
    Seed("BANDAGE", "Crepe bandage 6 inch", H, "roll", 1, 7500, 4600, 1200, 5, 700, 10),
    Seed("IVSET", "IV infusion set", H, "piece", 1, 2800, 1700, 1200, 100, 400, 60),
    Seed("SPIRIT", "Surgical spirit 500 ml", H, "bottle", 1, 11000, 7000, 1800, 2, 90, 6),
]  # fmt: skip


def seed(session: Session, today: date, now: datetime, device_code: str) -> bool:
    """Create the demo stock. Returns False (and writes nothing) if stores already exist."""
    if session.scalar(select(Store.id).limit(1)) is not None:
        return False
    pharmacy = services.create_store(session, code="PH1", name="Pharmacy", kind=P)
    general = services.create_store(session, code="HS1", name="General store", kind=H)
    suppliers = [
        services.create_supplier(session, name="Demo Medico Distributors", gstin="",
                                 drug_licence_no="DEMO-DL-001"),
        services.create_supplier(session, name="Demo Surgical Supplies"),
    ]  # fmt: skip
    for seed_item in CATALOGUE:
        item = services.create_item(
            session, code=seed_item.code, name=seed_item.name, store_kind=seed_item.kind,
            unit=seed_item.unit, pack_size=seed_item.pack, gst_rate_bp=seed_item.gst_bp,
            schedule=seed_item.schedule, reorder_level=seed_item.reorder,
            generic_name=seed_item.name if seed_item.kind is P else "",
        )  # fmt: skip
        store = pharmacy if seed_item.kind is P else general
        supplier = suppliers[0] if seed_item.kind is P else suppliers[1]
        batches = [(seed_item.qty, seed_item.expires_in_days, "A1")]
        if seed_item.second_batch:
            batches.append((*seed_item.second_batch, "B2"))
        for packs, days, batch_no in batches:
            # An expired batch cannot be received, so it arrives the day before it expires.
            received_on = min(today, today + timedelta(days=days - 1))
            services.receive_goods(
                session, store_id=store.id, supplier_id=supplier.id,
                supplier_invoice_no=f"DEMO-{seed_item.code}-{batch_no}",
                supplier_invoice_date=received_on,
                lines=[GrnLineInput(item.id, f"{seed_item.code[:4]}{batch_no}",
                                    today + timedelta(days=days), packs * seed_item.pack,
                                    seed_item.mrp, seed_item.rate)],
                device_code=device_code, actor_id=SEED_USER, today=received_on, now=now,
            )  # fmt: skip
    session.commit()
    return True


def main() -> None:
    settings = get_settings()
    engine = make_engine(settings)
    now = datetime.now(UTC)
    with make_session_factory(engine)() as session:
        created = seed(session, now.astimezone(INDIA).date(), now, settings.device_code)
    engine.dispose()
    print("Demo stock created." if created else "Stores already exist; nothing changed.")


if __name__ == "__main__":
    main()
