"""Brand medicines in the catalogue: loading, searching and the shipped brand file.

The brands in tests are made up (tests/fixtures/brands.csv.gz); one slow test reads the real
shipped file.
"""

import csv
import gzip
import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tests.conftest import SAMPLE_BRANDS
from vshms.masters import catalogue, drug_index, loader
from vshms.masters.models import GenericDrug

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
HEADER = "source,code,name,form,strength,unit,pack_size,pack,brand,maker\n"


def write_gz(path: Path, text: str) -> Path:
    path.write_bytes(gzip.compress(text.encode("utf-8")))
    return path


def brands(session: Session) -> list[str]:
    return list(session.scalars(select(GenericDrug.brand).where(GenericDrug.source == "BRAND")))


def test_brands_load_with_their_name_maker_and_full_composition(session: Session) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    syrup = catalogue.search(session, "testoril ls")[0]

    assert syrup.brand == "Testoril LS Syrup" and syrup.maker == "Other Labs Pvt Ltd"
    assert syrup.composition == (
        "Ambroxol (30mg/5ml) + Levosalbutamol (1mg/5ml) + Guaifenesin (50mg/5ml)"
    )
    assert (syrup.key, syrup.unit, syrup.pack_size, syrup.pack) == (
        "BRAND:4",
        "bottle",
        1,
        "100 ml",
    )


def test_a_brand_whose_own_name_has_every_word_comes_first(session: Session) -> None:
    """ "tpan 40": Tpan 40 Tablet, not the kit that only starts with "tpan" and has 40 mg of
    pantoprazole in it."""
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    found = [e.brand for e in catalogue.search(session, "tpan 40")]

    assert found == ["Tpan 40 Tablet", "Tpantop HP Kit"]


def test_words_match_the_start_of_a_word_not_its_middle(session: Session) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    assert [e.brand for e in catalogue.search(session, "ls")] == ["Testoril LS Syrup"]
    assert catalogue.search(session, "ablet") == []  # inside "Tablet"
    assert [e.brand for e in catalogue.search(session, "500MG azithro")] == ["Tazee 500 Tablet"]


def test_the_maker_can_be_typed_with_the_medicine(session: Session) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    found = [e.brand for e in catalogue.search(session, "other labs pantoprazole")]

    assert found == ["Tpantop HP Kit"]


def test_generics_and_brands_load_together_and_the_generic_comes_before_other_brands(
    session: Session, tmp_path: Path
) -> None:
    generics = tmp_path / "drugs.csv"
    generics.write_text(
        HEADER.replace(",brand,maker", "")
        + "PMBJP,7,Paracetamol Tablets IP 650 mg,Tablet,,tablet,10,10's\n",
        encoding="utf-8",
    )

    catalogue.ensure_loaded(session, NOW, (generics, SAMPLE_BRANDS))
    found = catalogue.search(session, "paracetamol 650")

    # The generic first, as the brand's own name does not say paracetamol.
    assert [(e.source, e.brand) for e in found] == [("PMBJP", ""), ("BRAND", "Testolo 650 Tablet")]


def test_a_new_brand_file_replaces_the_old_brands_but_keeps_a_list_loaded_by_hand(
    session: Session, tmp_path: Path
) -> None:
    """The brand list is a plain reference table, not a synced record: a new app version's
    file replaces the shipped rows. A hospital's own list, loaded under another source, stays."""
    loader.load_text(
        session, "drugs", HEADER + "LOCAL,1,Our Syrup,Syrup,,bottle,1,60 ml,Our Syrup,Us\n",
        source="hospital", licence="own", now=NOW,
    )  # fmt: skip
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)
    newer = write_gz(
        tmp_path / "brands.csv.gz",
        HEADER + "BRAND,9,Cetirizine (10mg),Tablet,,tablet,10,10's,Tcet Tablet,Sample Pharma\n",
    )

    reloaded = catalogue.ensure_loaded(session, NOW, newer)

    assert reloaded is True
    assert brands(session) == ["Tcet Tablet"]
    assert [e.brand for e in catalogue.search(session, "our syrup")] == ["Our Syrup"]


def test_a_brand_list_with_a_bad_row_loads_nothing(session: Session, tmp_path: Path) -> None:
    bad = write_gz(
        tmp_path / "brands.csv.gz",
        HEADER + "BRAND,1,,Tablet,,tablet,10,10's,No Composition Tablet,Somebody\n",
    )

    with pytest.raises(loader.MastersError, match="name is empty"):
        catalogue.ensure_loaded(session, NOW, bad)

    assert session.scalar(select(func.count()).select_from(GenericDrug)) == 0


def test_a_compressed_list_can_also_be_loaded_by_hand(session: Session) -> None:
    result = loader.load_file(
        session, "drugs", SAMPLE_BRANDS, source="test", licence="test", now=NOW
    )

    assert result.inserted == 5


def test_the_catalogue_is_searched_through_its_word_index(session: Session) -> None:
    """The index is built with the catalogue, and finds the same as matching the search column
    (which is what an SQLite without FTS5 uses)."""
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    assert drug_index.available(session)
    with_index = [e.key for e in catalogue.search(session, "tpan 40")]
    session.execute(text("DROP TABLE ref_drug_index"))
    without_index = [e.key for e in catalogue.search(session, "tpan 40")]

    assert with_index == without_index == ["BRAND:2", "BRAND:3"]


def test_a_list_loaded_by_hand_is_indexed_too(session: Session) -> None:
    loader.load_text(
        session, "drugs", HEADER + "LOCAL,1,Our Syrup,Syrup,,bottle,1,60 ml,Our Syrup,Us\n",
        source="hospital", licence="own", now=NOW,
    )  # fmt: skip

    assert drug_index.available(session)
    assert [e.brand for e in catalogue.search(session, "our")] == ["Our Syrup"]


def test_quotes_and_search_operators_typed_are_just_ignored(session: Session) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    assert [e.brand for e in catalogue.search(session, '"tazee" OR NEAR(*')][:1] == []
    assert [e.brand for e in catalogue.search(session, 'tazee"*')] == ["Tazee 500 Tablet"]


def test_medicines_already_added_can_be_left_out(session: Session) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    found = catalogue.search(session, "tpan", leave_out={"BRAND:2"})

    assert [e.key for e in found] == ["BRAND:3"]


def test_a_search_while_the_catalogue_loads_does_not_start_a_second_load(
    session: Session,
) -> None:
    """Each load holds rows in memory and needs the write lock: searches typed during the first
    load (some seconds) search what is there instead of loading again."""
    with catalogue._loading:
        loading = catalogue.loading()
        loaded = catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    assert (loading, loaded) == (True, False)
    assert brands(session) == []
    assert catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS) is True
    assert catalogue.loading() is False


def test_a_bad_row_after_some_good_chunks_keeps_the_catalogue_as_it_was(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows go in a few at a time; a bad row late in the file still loads nothing, and the old
    brands, already deleted in the same transaction, come back."""
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)
    monkeypatch.setattr(catalogue, "CHUNK", 2)
    good = "".join(
        f"BRAND,{n},Cetirizine (10mg),Tablet,,tablet,10,10's,Tcet {n} Tablet,Sample Pharma\n"
        for n in range(10, 16)
    )
    bad = write_gz(tmp_path / "brands.csv.gz", HEADER + good + "BRAND,99,,Tablet,,tablet,10,,X,Y\n")

    with pytest.raises(loader.MastersError, match="line 8: name is empty"):
        catalogue.ensure_loaded(session, NOW, bad)

    assert sorted(brands(session)) == [
        "Tazee 500 Tablet", "Testolo 650 Tablet", "Testoril LS Syrup", "Tpan 40 Tablet",
        "Tpantop HP Kit",
    ]  # fmt: skip
    assert catalogue.loading() is False


@pytest.mark.slow
def test_the_shipped_brand_file_loads_without_a_bad_or_repeated_row() -> None:
    """Every current brand of the owner's list (see data/SOURCE.md) has a brand name, maker,
    composition and a pack the counter can use, and appears once."""
    text = loader.read_csv(catalogue.BRANDS_FILE)
    shipped = list(csv.DictReader(io.StringIO(text)))

    parsed = loader.parse_text("drugs", text)

    assert len(parsed) == len(shipped) > 240_000
    assert {r["source"] for r in shipped} == {"BRAND"}
    assert all(r["brand"] and r["maker"] and r["name"] and r["form"] for r in shipped)
    assert all(int(r["pack_size"]) >= 1 and len(r["unit"]) <= 16 for r in shipped)
    seen = {(r["brand"].lower(), r["maker"].lower(), r["unit"], r["pack"]) for r in shipped}
    assert len(seen) == len(shipped)


def test_the_load_saves_a_batch_at_a_time_so_other_saves_never_wait_long(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The brand list takes seconds to load and SQLite has one writer: one long transaction
    made a bill or a consultation saved meanwhile fail ("database is locked") once its 5 s wait
    ran out. Committing each batch lets other saves in between."""
    from sqlalchemy import event

    monkeypatch.setattr(catalogue, "CHUNK", 2)
    monkeypatch.setattr(drug_index, "BATCH", 2)
    commits: list[int] = []
    event.listen(session, "after_commit", lambda s: commits.append(1))

    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)

    assert len(commits) >= 6  # several batches of rows, of the index, and the swap
    assert catalogue.search(session, "testolo")[0].brand == "Testolo 650 Tablet"


def test_rebuilding_the_index_in_steps_leaves_one_index_and_no_half_built_table(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalogue.ensure_loaded(session, NOW, SAMPLE_BRANDS)
    monkeypatch.setattr(drug_index, "BATCH", 2)

    assert drug_index.rebuild_in_steps(session) is True

    tables = set(session.scalars(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
    assert "ref_drug_index" in tables and "ref_drug_index_new" not in tables
    assert catalogue.search(session, "tazee")[0].brand == "Tazee 500 Tablet"
