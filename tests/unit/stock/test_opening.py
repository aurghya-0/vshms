"""Opening stock from a CSV file (synthetic medicines and batches only)."""

import json
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.unit.stock.factories import NOW, USER, make_item
from vshms.core.audit import AuditEvent
from vshms.stock import opening, services
from vshms.stock.models import (
    Batch,
    DrugSchedule,
    Item,
    MovementKind,
    StockMovement,
    Store,
    StoreKind,
)
from vshms.stock.opening import OpeningStockError

IMPORTED = "stock.opening_imported"
HEADER = "name,composition,unit,pack_size,batch_no,expiry,quantity,mrp,purchase_rate\n"


@pytest.fixture
def pharmacy(session: Session) -> Store:
    return services.create_store(session, code="PH1", name="Pharmacy", kind=StoreKind.PHARMACY)


def load(session: Session, store: Store, text: str | bytes, name: str = "stock.csv"):  # type: ignore[no-untyped-def]
    data = text.encode("utf-8") if isinstance(text, str) else text
    return opening.load_opening_stock(
        session, store_id=store.id, data=data, file_name=name, actor_id=USER, now=NOW
    )


def on_hand(session: Session, store: Store) -> int:
    total = session.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity), 0)).where(
            StockMovement.store_id == store.id
        )
    )
    return int(total or 0)


def test_rows_add_new_medicines_and_their_batches_as_opening_stock(
    session: Session, pharmacy: Store
) -> None:
    result = load(session, pharmacy, HEADER
        + "Paracip 500,Paracetamol 500 mg,tablet,10,pc2611,31-03-2028,340,20.50,14.10\n"
        + "Paracip 500,Paracetamol 500 mg,tablet,10,PC2702,08/2028,100,21.00,\n"
        + "Cofex syrup,Dextromethorphan 10 mg/5 ml,ml,100,CF1190,06/2027,800,98,70\n")  # fmt: skip

    assert (len(result.imported), result.refused, result.new_items) == (3, [], 2)
    assert result.units == 1240
    paracip = session.scalars(select(Item).where(Item.name == "Paracip 500")).one()
    assert (paracip.generic_name, paracip.unit, paracip.pack_size) == (
        "Paracetamol 500 mg", "tablet", 10)  # fmt: skip
    batch = session.scalars(select(Batch).where(Batch.batch_no == "PC2611")).one()
    assert (batch.expiry, batch.mrp_paise, batch.purchase_rate_paise) == (
        date(2028, 3, 31), 2050, 1410)  # fmt: skip
    assert session.scalars(select(Batch).where(Batch.batch_no == "PC2702")).one().expiry == date(
        2028, 8, 31
    )
    moves = list(session.scalars(select(StockMovement)))
    assert {m.kind for m in moves} == {MovementKind.OPENING}
    assert {m.reference for m in moves} == {result.reference}
    assert moves[0].reason == "Opening stock from stock.csv"
    assert on_hand(session, pharmacy) == 1240


def test_the_import_is_recorded_in_the_audit_log(session: Session, pharmacy: Store) -> None:
    row = "Azee 500,Azithromycin 500 mg,tablet,3,AZ1,11/2027,27,71.30,\n"

    result = load(session, pharmacy, HEADER + row, name="C:\\Users\\store\\old system.csv")

    event = session.scalars(select(AuditEvent).where(AuditEvent.action == IMPORTED)).one()
    detail = json.loads(event.detail)
    assert event.entity_id == pharmacy.id
    assert detail["reference"] == result.reference
    assert (detail["file"], detail["rows"], detail["units"]) == ("old system.csv", 1, 27)


def test_medicines_already_in_vshms_are_matched_by_code_then_by_name(
    session: Session, pharmacy: Store
) -> None:
    by_code = make_item(session, "PARA500")
    by_name = make_item(session, "AMOX500")

    result = load(session, pharmacy,
        "code,name,batch_no,expiry,quantity,mrp\n"
        "para500,Anything at all,B1,12/2027,50,20\n"
        ",item amox500,B2,12/2027,30,90\n")  # fmt: skip

    assert result.refused == [] and result.new_items == 0
    assert [r.item_code for r in result.imported] == [by_code.code, by_name.code]
    assert session.scalar(select(func.count()).select_from(Item)) == 2


def test_importing_the_same_file_again_adds_nothing(session: Session, pharmacy: Store) -> None:
    rows = HEADER + "Paracip 500,Paracetamol 500 mg,tablet,10,PC1,03/2028,340,20.50,\n"
    load(session, pharmacy, rows)

    again = load(session, pharmacy, rows)

    assert again.imported == []
    assert "already in the store" in again.refused[0].problem
    assert on_hand(session, pharmacy) == 340
    assert session.scalar(select(func.count()).select_from(Item)) == 1
    audited = select(func.count()).select_from(AuditEvent).where(AuditEvent.action == IMPORTED)
    assert session.scalar(audited) == 1


def test_fixed_rows_go_in_when_the_whole_file_is_imported_again(
    session: Session, pharmacy: Store
) -> None:
    good = "Paracip 500,Paracetamol 500 mg,tablet,10,PC1,03/2028,340,20.50,\n"
    first = load(
        session,
        pharmacy,
        HEADER + good + "Azee 500,Azithromycin 500 mg,tablet,3,AZ1,13/2027,27,71.30,\n",
    )

    second = load(
        session,
        pharmacy,
        HEADER + good + "Azee 500,Azithromycin 500 mg,tablet,3,AZ1,11/2027,27,71.30,\n",
    )

    assert [r.line for r in first.refused] == [3]
    assert [r.line for r in second.imported] == [3] and [r.line for r in second.refused] == [2]
    assert on_hand(session, pharmacy) == 367


def test_the_same_batch_twice_in_one_file_is_taken_once(session: Session, pharmacy: Store) -> None:
    row = "Paracip 500,Paracetamol 500 mg,tablet,10,PC1,03/2028,340,20.50,\n"

    result = load(session, pharmacy, HEADER + row + row)

    assert [r.line for r in result.imported] == [2]
    assert [r.line for r in result.refused] == [3]
    assert on_hand(session, pharmacy) == 340


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ("Paracip,Paracetamol,tablet,10,B1,31-02-2028,10,20,", "not a real date"),
        ("Paracip,Paracetamol,tablet,10,B1,soon,10,20,", "expiry must be a date"),
        ("Paracip,Paracetamol,tablet,10,B1,03/2028,0,20,", "quantity must be a whole number"),
        ("Paracip,Paracetamol,tablet,10,B1,03/2028,2.5,20,", "quantity must be a whole number"),
        ("Paracip,Paracetamol,tablet,10,B1,03/2028,10,20.555,", "MRP must be an amount"),
        ("Paracip,Paracetamol,tablet,10,B1,03/2028,10,20,-4", "purchase rate must be an amount"),
        ("Paracip,,tablet,10,B1,03/2028,10,20,", "needs its generic composition"),
        ("Paracip,Paracetamol,tablet,0,B1,03/2028,10,20,", "pack size must be a whole number"),
        (",Paracetamol,tablet,10,B1,03/2028,10,20,", "the name is empty"),
        ("Paracip,Paracetamol,tablet,10,,03/2028,10,20,", "the batch number is empty"),
    ],
)
def test_a_row_that_cannot_be_used_is_refused_with_the_reason(
    session: Session, pharmacy: Store, row: str, why: str
) -> None:
    result = load(session, pharmacy, HEADER + row + "\n")

    assert result.imported == []
    assert why in result.refused[0].problem
    assert session.scalar(select(func.count()).select_from(Item)) == 0
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 0


@pytest.mark.parametrize("mrp", ["", "0"])
def test_a_medicine_without_an_mrp_goes_in_unpriced(
    session: Session, pharmacy: Store, mrp: str
) -> None:
    """MRP is optional (owner's decision, 06-12-2026): the batch is stocked with no price and
    dispensed with no amount until an MRP is set on its stock card."""
    row = f"Paracip,Paracetamol,tablet,10,B1,03/2028,10,{mrp},\n"

    result = load(session, pharmacy, HEADER + row)

    assert [r.line for r in result.imported] == [2] and result.refused == []
    batch = session.scalars(select(Batch)).one()
    assert batch.mrp_paise == 0 and on_hand(session, pharmacy) == 10


def test_a_known_medicine_with_another_pack_size_is_refused(
    session: Session, pharmacy: Store
) -> None:
    make_item(session, "PARA500", pack_size=10)

    result = load(
        session,
        pharmacy,
        "code,name,pack_size,batch_no,expiry,quantity,mrp\nPARA500,x,15,B1,03/2028,10,20\n",
    )

    assert "pack size 15 differs from 10" in result.refused[0].problem


def test_a_known_batch_with_another_expiry_is_refused(session: Session, pharmacy: Store) -> None:
    other = services.create_store(
        session, code="PH2", name="Ward pharmacy", kind=StoreKind.PHARMACY
    )
    item = make_item(session, "PARA500")
    services.get_or_create_batch(session, item_id=item.id, batch_no="B1", expiry=date(2028, 3, 31),
                                 mrp_paise=2000, rate_paise=0)  # fmt: skip

    refused = load(
        session, pharmacy, "code,name,batch_no,expiry,quantity,mrp\nPARA500,x,B1,04/2028,10,20\n"
    )
    taken = load(
        session, other, "code,name,batch_no,expiry,quantity,mrp\nPARA500,x,B1,03/2028,10,20\n"
    )

    assert "another expiry or MRP" in refused.refused[0].problem
    assert taken.refused == [] and on_hand(session, other) == 10


def test_two_medicines_with_the_same_name_need_the_code(session: Session, pharmacy: Store) -> None:
    for code in ("A1", "A2"):
        services.create_item(session, code=code, name="Paracip 500", store_kind=StoreKind.PHARMACY,
                             generic_name="Paracetamol 500 mg")  # fmt: skip

    result = load(
        session, pharmacy, "name,batch_no,expiry,quantity,mrp\nparacip 500,B1,03/2028,10,20\n"
    )

    assert "2 items are named paracip 500; add the item code" in result.refused[0].problem


def test_an_item_from_the_other_kind_of_store_is_refused(session: Session, pharmacy: Store) -> None:
    make_item(session, "GLOVE", kind=StoreKind.HOSPITAL)

    result = load(
        session, pharmacy, "code,name,batch_no,expiry,quantity,mrp\nGLOVE,Gloves,B1,03/2028,10,20\n"
    )

    assert "not kept in a pharmacy store" in result.refused[0].problem


def test_a_general_store_needs_no_mrp_or_composition(session: Session) -> None:
    store = services.create_store(
        session, code="GS1", name="General store", kind=StoreKind.HOSPITAL
    )

    result = load(
        session, store, "name,unit,batch_no,expiry,quantity\nSurgical gloves,pair,G1,06/2029,200\n"
    )

    item = session.scalars(select(Item)).one()
    assert result.refused == [] and item.store_kind == StoreKind.HOSPITAL
    assert session.scalars(select(Batch)).one().mrp_paise == 0


def test_new_medicines_take_gst_hsn_and_schedule_when_the_file_has_them(
    session: Session, pharmacy: Store
) -> None:
    load(session, pharmacy,
         "name,composition,batch_no,expiry,quantity,mrp,gst_percent,hsn_code,schedule\n"
         "Azee 500,Azithromycin 500 mg,AZ1,11/2027,27,71.30,12%,30042019,Schedule H\n"
         "Paracip,Paracetamol 500 mg,P1,11/2027,27,20,,,\n")  # fmt: skip

    azee, paracip = session.scalars(select(Item).order_by(Item.name)).all()
    assert (azee.gst_rate_bp, azee.hsn_code, azee.schedule) == (1200, "30042019", DrugSchedule.H)
    assert (paracip.gst_rate_bp, paracip.hsn_code, paracip.schedule) == (
        None,
        "",
        DrugSchedule.NONE,
    )


def test_an_opening_line_is_corrected_by_voiding_it(session: Session, pharmacy: Store) -> None:
    load(
        session,
        pharmacy,
        HEADER + "Paracip 500,Paracetamol 500 mg,tablet,10,PC1,03/2028,340,20.50,\n",
    )
    original = session.scalars(select(StockMovement)).one()

    services.void_movement(
        session, movement_id=original.id, reason="Counted twice", actor_id=USER, now=NOW
    )

    assert on_hand(session, pharmacy) == 0
    session.refresh(original)
    assert (original.kind, original.quantity) == (MovementKind.OPENING, 340)


# ---------------------------------------------------------------- reading the file


def test_column_names_from_other_software_and_excel_files_are_understood(
    session: Session, pharmacy: Store
) -> None:
    """Semicolons, Excel's byte-order mark, other column names and a column VSHMS does not use."""
    text = "\ufeffItem Name;Generic;Batch;Exp;Qty;MRP;Shelf\nParacip;Para;P1;03-28;40;20.50;A3\n"

    result = load(session, pharmacy, text)

    assert result.refused == [] and result.ignored_columns == ["Shelf"]
    assert result.imported[0].expiry == date(2028, 3, 31)


def test_a_file_saved_in_the_older_windows_encoding_is_read(
    session: Session, pharmacy: Store
) -> None:
    name = "Cofex syrup \N{EN DASH} 100 ml"  # 0x96 in cp1252, not valid UTF-8
    data = f"name,composition,batch_no,expiry,quantity,mrp\n{name},Dextro,C1,06/2027,100,98\n"

    result = load(session, pharmacy, data.encode("cp1252"))

    assert result.imported[0].name == name


def test_regional_language_names_are_kept(session: Session, pharmacy: Store) -> None:
    header = "name,composition,batch_no,expiry,quantity,mrp\n"

    result = load(session, pharmacy, header + "প্যারাসিটামল,Paracetamol 500 mg,P1,03/2028,10,20\n")

    assert session.scalars(select(Item)).one().name == "প্যারাসিটামল"
    assert result.refused == []


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"", "The file is empty"),
        (b"name,batch_no,quantity\nParacip,B1,10\n", "missing: expiry"),
        (b"name,batch_no,expiry,quantity\n\n,,,\n", "no rows"),
    ],
)
def test_a_file_that_cannot_be_used_imports_nothing(
    session: Session, pharmacy: Store, data: bytes, why: str
) -> None:
    with pytest.raises(OpeningStockError, match=why):
        load(session, pharmacy, data)


def test_a_file_with_too_many_rows_is_refused(
    session: Session, pharmacy: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(opening, "MAX_ROWS", 2)

    with pytest.raises(OpeningStockError, match="more than 2 rows"):
        load(session, pharmacy, HEADER + "a,b,c,1,B1,03/2028,1,1,\n" * 3)


def test_a_file_larger_than_the_limit_is_refused(session: Session, pharmacy: Store) -> None:
    with pytest.raises(OpeningStockError, match="larger than 2 MB"):
        load(session, pharmacy, HEADER + "x" * opening.MAX_BYTES)


def test_an_unknown_store_is_refused(session: Session) -> None:
    with pytest.raises(OpeningStockError, match="Choose a store"):
        opening.load_opening_stock(session, store_id="nope", data=b"x", file_name="a.csv",
                                   actor_id=USER, now=NOW)  # fmt: skip


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("31-03-2028", date(2028, 3, 31)),
        ("31/03/2028", date(2028, 3, 31)),
        ("31.03.2028", date(2028, 3, 31)),
        ("2028-03-31", date(2028, 3, 31)),
        ("03/2028", date(2028, 3, 31)),
        ("02/28", date(2028, 2, 29)),  # a leap year
        ("02/2027", date(2027, 2, 28)),
        ("5-1-30", date(2030, 1, 5)),
    ],
)
def test_expiry_dates_are_read_as_printed(raw: str, expected: date) -> None:
    assert opening.parse_expiry(raw) == expected


@pytest.mark.parametrize("raw", ["13/2028", "31-02-2028", "2028", "03/202", "", "Mar 2028"])
def test_expiry_dates_that_are_not_real_are_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        opening.parse_expiry(raw)


@pytest.mark.parametrize(
    ("raw", "paise"),
    [("20.50", 2050), ("₹1,250", 125000), ("Rs. 98", 9800), ("0", 0), ("1,00,000.5", 10000050)],
)
def test_rupee_amounts_are_read_in_paise_without_rounding(raw: str, paise: int) -> None:
    assert opening.parse_rupees(raw, "MRP") == paise


def test_the_sample_file_imports_cleanly(session: Session, pharmacy: Store) -> None:
    result = load(session, pharmacy, opening.SAMPLE)

    assert result.refused == [] and len(result.imported) == 4 and result.new_items == 3


# ---------------------------------------------------------------- one batch typed on screen

BATCH = {"batch_no": "pc9", "expiry": "03/2028", "quantity": "120", "mrp": "20.50"}


def test_a_batch_of_a_medicine_already_in_vshms_is_entered(
    session: Session, pharmacy: Store
) -> None:
    item = make_item(session, "PARA500")

    row = opening.enter_line(session, store_id=pharmacy.id, values=BATCH, item_id=item.id,
                             actor_id=USER, now=NOW)  # fmt: skip

    move = session.scalars(select(StockMovement)).one()
    assert (row.item_code, row.batch_no, row.new_item) == ("PARA500", "PC9", False)
    assert (move.kind, move.quantity, move.reason) == (
        MovementKind.OPENING, 120, "Opening stock entered by hand")  # fmt: skip
    event = session.scalars(
        select(AuditEvent).where(AuditEvent.action == "stock.opening_entered")
    ).one()
    assert json.loads(event.detail)["reference"] == move.reference


def test_a_catalogue_medicine_is_added_with_its_stock_in_one_step(
    session: Session, pharmacy: Store
) -> None:
    values = {"name": "Paracip 500", "composition": "Paracetamol 500 mg", "unit": "tablet",
              "pack_size": "10", "catalogue_code": "PMBJP:23", "schedule": "", **BATCH}  # fmt: skip

    row = opening.enter_line(session, store_id=pharmacy.id, values=values, actor_id=USER, now=NOW)

    item = session.scalars(select(Item)).one()
    assert row.new_item and item.catalogue_code == "PMBJP:23"
    assert (item.name, item.generic_name, item.pack_size) == (
        "Paracip 500",
        "Paracetamol 500 mg",
        10,
    )
    assert on_hand(session, pharmacy) == 120


def test_a_batch_already_entered_is_refused_and_nothing_is_added(
    session: Session, pharmacy: Store
) -> None:
    item = make_item(session, "PARA500")
    opening.enter_line(session, store_id=pharmacy.id, values=BATCH, item_id=item.id,
                       actor_id=USER, now=NOW)  # fmt: skip

    with pytest.raises(ValueError, match="already in the store"):
        opening.enter_line(session, store_id=pharmacy.id, values=BATCH, item_id=item.id,
                           actor_id=USER, now=NOW)  # fmt: skip

    assert on_hand(session, pharmacy) == 120


def test_the_chosen_medicine_wins_over_a_typed_name_and_pack_size(
    session: Session, pharmacy: Store
) -> None:
    item = make_item(session, "PARA500", pack_size=10)
    values = {**BATCH, "name": "Something else", "pack_size": "15"}

    row = opening.enter_line(session, store_id=pharmacy.id, values=values, item_id=item.id,
                             actor_id=USER, now=NOW)  # fmt: skip

    assert (
        row.item_code == "PARA500" and session.scalar(select(func.count()).select_from(Item)) == 1
    )


def test_a_medicine_from_the_other_kind_of_store_cannot_be_entered(
    session: Session, pharmacy: Store
) -> None:
    gloves = make_item(session, "GLOVE", kind=StoreKind.HOSPITAL)

    with pytest.raises(ValueError, match="not kept in a pharmacy store"):
        opening.enter_line(session, store_id=pharmacy.id, values=BATCH, item_id=gloves.id,
                           actor_id=USER, now=NOW)  # fmt: skip


@pytest.mark.parametrize(("store_id", "item_id"), [("nope", ""), (None, "nope")])
def test_an_unknown_store_or_medicine_is_refused(
    session: Session, pharmacy: Store, store_id: str | None, item_id: str
) -> None:
    with pytest.raises(OpeningStockError):
        opening.enter_line(session, store_id=store_id or pharmacy.id, values=BATCH,
                           item_id=item_id, actor_id=USER, now=NOW)  # fmt: skip


def test_recent_lines_list_this_stores_opening_stock_newest_first(
    session: Session, pharmacy: Store
) -> None:
    item = make_item(session, "PARA500")
    for batch in ("A1", "A2"):
        opening.enter_line(session, store_id=pharmacy.id, values={**BATCH, "batch_no": batch},
                           item_id=item.id, actor_id=USER, now=NOW)  # fmt: skip
    other = services.create_store(session, code="PH2", name="Ward", kind=StoreKind.PHARMACY)

    lines = opening.recent_lines(session, pharmacy.id)

    assert [b.batch_no for _, b, _ in lines] == ["A2", "A1"]
    assert opening.recent_lines(session, other.id) == []


def test_the_register_lists_opening_stock_by_name_with_its_value_at_cost(
    session: Session, pharmacy: Store
) -> None:
    para = make_item(session, "PARA500")
    amox = make_item(session, "AMOX500", pack_size=7)
    for item, batch, rate in ((para, "B2", "25.00"), (para, "B1", ""), (amox, "X1", "3.33")):
        opening.enter_line(session, store_id=pharmacy.id,
                           values={**BATCH, "batch_no": batch, "purchase_rate": rate},
                           item_id=item.id, actor_id=USER, now=NOW)  # fmt: skip

    lines = opening.register(session, pharmacy.id)

    assert [(line.item.code, line.batch.batch_no) for line in lines] == [
        ("AMOX500", "X1"), ("PARA500", "B1"), ("PARA500", "B2"),
    ]  # fmt: skip
    assert lines[0].value_paise == 5709  # 120 / 7 packs at ₹3.33 is ₹57.0857…, to the paisa
    assert lines[1].value_paise == 0  # no cost entered
    assert lines[2].value_paise == 30_000  # 12 packs at ₹25


def test_a_voided_opening_line_leaves_the_register(session: Session, pharmacy: Store) -> None:
    item = make_item(session, "PARA500")
    row = opening.enter_line(session, store_id=pharmacy.id, values=BATCH, item_id=item.id,
                             actor_id=USER, now=NOW)  # fmt: skip
    original = session.scalars(select(StockMovement)).one()

    services.void_movement(
        session, movement_id=original.id, reason="Counted twice", actor_id=USER, now=NOW
    )

    assert row.batch_no == "PC9" and opening.register(session, pharmacy.id) == []
