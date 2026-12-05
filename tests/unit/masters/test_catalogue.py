import csv
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.masters import catalogue, loader
from vshms.masters.models import Dataset, GenericDrug

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
HEADER = "source,code,name,form,strength,unit,pack_size,pack\n"
SMALL = (
    HEADER + "PMBJP,23,Amoxycillin and Potassium Clavulanate Tablets IP 500 mg + 125 mg,Tablet,,"
    "tablet,10,10's\n"
    "PMBJP,24,Amoxycillin Capsules IP 500 mg,Capsule,,capsule,10,10's\n"
    "NLEM 2022,2.1.5,Paracetamol,Oral liquid,125 mg/5 mL,bottle,1,\n"
)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "drugs.csv"
    path.write_text(text, encoding="utf-8")
    return path


def rows(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(GenericDrug)) or 0


def test_the_catalogue_loads_once_and_records_its_checksum(
    session: Session, tmp_path: Path
) -> None:
    path = write(tmp_path, SMALL)

    first = catalogue.ensure_loaded(session, NOW, path)
    second = catalogue.ensure_loaded(session, NOW, path)

    assert (first, second) == (True, False)
    assert rows(session) == 3
    dataset = session.get(Dataset, "drugs")
    assert dataset is not None and dataset.checksum == catalogue.file_checksum(path)
    assert "Janaushadhi" in dataset.source and "attribution" in dataset.licence


def test_a_changed_file_is_loaded_again_and_adds_its_new_rows(
    session: Session, tmp_path: Path
) -> None:
    catalogue.ensure_loaded(session, NOW, write(tmp_path, SMALL))

    newer = SMALL + "PMBJP,25,Cetirizine Tablets IP 10 mg,Tablet,,tablet,10,10's\n"
    reloaded = catalogue.ensure_loaded(session, NOW, write(tmp_path, newer))

    assert reloaded is True
    assert rows(session) == 4


def test_a_missing_file_loads_nothing(session: Session, tmp_path: Path) -> None:
    loaded = catalogue.ensure_loaded(session, NOW, tmp_path / "absent.csv")

    assert loaded is False and rows(session) == 0


def test_search_matches_every_word_in_any_order_and_puts_the_plainest_first(
    session: Session, tmp_path: Path
) -> None:
    catalogue.ensure_loaded(session, NOW, write(tmp_path, SMALL))

    found = catalogue.search(session, "500 AMOXY")

    assert [e.key for e in found] == ["PMBJP:24", "PMBJP:23"]
    assert catalogue.search(session, "amoxy clav")[0].key == "PMBJP:23"
    assert catalogue.search(session, "   ") == []
    assert catalogue.search(session, "insulin") == []


def test_a_search_with_like_wildcards_matches_them_literally(
    session: Session, tmp_path: Path
) -> None:
    catalogue.ensure_loaded(session, NOW, write(tmp_path, SMALL))

    assert catalogue.search(session, "%") == []
    assert catalogue.search(session, "_") == []


def test_an_entry_gives_composition_unit_and_pack_but_never_prices_or_tax(
    session: Session, tmp_path: Path
) -> None:
    catalogue.ensure_loaded(session, NOW, write(tmp_path, SMALL))
    jan_aushadhi = catalogue.search(session, "amoxycillin capsules")[0]
    nlem = catalogue.search(session, "paracetamol")[0]

    picked = catalogue.get(session, jan_aushadhi.id)

    assert picked == jan_aushadhi
    assert picked.composition == "Amoxycillin Capsules IP 500 mg"
    assert (picked.unit, picked.pack_size, picked.pack) == ("capsule", 10, "10's")
    assert nlem.composition == "Paracetamol Oral liquid 125 mg/5 mL"
    assert nlem.key == "NLEM 2022:2.1.5"
    assert not {"mrp", "gst", "hsn", "schedule"} & set(vars(picked))
    assert catalogue.get(session, 999_999) is None


def test_the_shipped_catalogue_file_loads_without_a_bad_row(session: Session) -> None:
    """Every row of the file shipped in the app passes the loader's checks, and the file has
    the columns and sources SOURCE.md describes."""
    with catalogue.DATA_FILE.open(encoding="utf-8") as handle:
        shipped = list(csv.DictReader(handle))

    result = loader.load_file(
        session, "drugs", catalogue.DATA_FILE, source="test", licence="test", now=NOW
    )

    assert result.problems == [] and result.inserted == len(shipped) > 2500
    assert {r["source"] for r in shipped} == {"PMBJP", "NLEM 2022"}
    assert all(r["name"].strip() and int(r["pack_size"]) >= 1 for r in shipped)
    assert (catalogue.DATA_FILE.parent / "SOURCE.md").exists()


def test_the_shipped_catalogue_has_no_cut_off_or_repeated_entries() -> None:
    """No strength is cut off mid-way (ending in "+" or with an open bracket) or carries a stray
    NLEM level of care or section number, and no medicine, form, strength and pack appears twice
    (Jan Aushadhi sells some medicines in two pack sizes, under two codes)."""
    with catalogue.DATA_FILE.open(encoding="utf-8") as handle:
        shipped = list(csv.DictReader(handle))

    cut = [
        r for r in shipped
        if re.search(r"[+(/,-]\s*$|S,\s*T$|\d+\.\d+\.\d+", r["strength"])
        or r["strength"].count("(") != r["strength"].count(")")
    ]  # fmt: skip
    seen = [
        (r["name"].lower(), r["form"].lower(), r["strength"].lower(), r["pack"].lower())
        for r in shipped
    ]

    assert cut == []
    assert len(seen) == len(set(seen))
