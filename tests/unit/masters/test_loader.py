from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms import cli
from vshms.core import audit
from vshms.masters import loader
from vshms.masters.models import Dataset, GenericDrug, LabTest, PinCode

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
PINS = (
    "pin,office,district,state\n"
    "743203,Office A,North 24 Parganas,West Bengal\n"
    "700001,Office B,Kolkata,West Bengal\n"
)


def load(session: Session, name: str, text: str) -> loader.LoadResult:
    return loader.load_text(session, name, text, source="synthetic", licence="test only", now=NOW)


def count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def test_loading_the_same_file_twice_adds_nothing_the_second_time(session: Session) -> None:
    first = load(session, "pincodes", PINS)
    second = load(session, "pincodes", PINS)

    assert (first.inserted, first.unchanged) == (2, 0)
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, 2)
    assert count(session, PinCode) == 2


def test_a_corrected_file_updates_the_row_in_place(session: Session) -> None:
    load(session, "pincodes", PINS)

    result = load(session, "pincodes", PINS.replace("Kolkata", "Kolkata District"))

    assert (result.updated, result.unchanged) == (1, 1)
    assert lookup(session, "700001") == ("Kolkata District", "West Bengal")


def lookup(session: Session, pin: str) -> tuple[str, str] | None:
    return loader.lookup_pin(session, pin)


def test_one_bad_row_refuses_the_whole_file(session: Session) -> None:
    text = PINS + "12345,Short,D,S\n043203,Zero,D,S\n"

    with pytest.raises(loader.MastersError, match="2 bad row"):
        load(session, "pincodes", text)

    assert count(session, PinCode) == 0
    assert count(session, Dataset) == 0


def test_a_duplicate_record_and_a_missing_column_are_refused(session: Session) -> None:
    with pytest.raises(loader.MastersError, match="twice"):
        load(session, "pincodes", PINS + "743203,Office A,X,Y\n")
    with pytest.raises(loader.MastersError, match="missing the column"):
        load(session, "pincodes", "pin,office\n743203,A\n")


def test_source_and_licence_are_required_and_recorded(session: Session) -> None:
    with pytest.raises(loader.MastersError, match="licence"):
        loader.load_text(session, "pincodes", PINS, source="x", licence=" ", now=NOW)
    with pytest.raises(loader.MastersError, match="Unknown dataset"):
        load(session, "nope", PINS)

    load(session, "pincodes", PINS)

    record = session.get(Dataset, "pincodes")
    assert record is not None
    assert (record.source, record.licence, record.row_count) == ("synthetic", "test only", 2)


def test_loading_is_audited(session: Session) -> None:
    load(session, "pincodes", PINS)
    session.commit()

    events = session.scalars(select(audit.AuditEvent)).all()
    assert [e.action for e in events] == ["masters.loaded"]
    assert audit.verify_chain(session).ok


def test_a_pin_lookup_works_offline_and_picks_the_most_common_district(session: Session) -> None:
    text = (
        "pin,office,district,state\n"
        "411001,A,Pune,Maharashtra\n411001,B,Pune,Maharashtra\n411001,C,Other,Maharashtra\n"
    )
    load(session, "pincodes", text)

    assert lookup(session, " 411001 ") == ("Pune", "Maharashtra")
    assert lookup(session, "999999") is None


def test_drugs_load_with_and_without_a_category(session: Session) -> None:
    result = load(session, "drugs", "name,form,strength\nParacetamol,Tablet,500 mg\n")

    assert result.inserted == 1
    drug = session.scalars(select(GenericDrug)).one()
    assert (drug.name, drug.category) == ("Paracetamol", "")


def test_lab_ranges_are_validated_and_unreviewed_by_default(session: Session) -> None:
    header = "code,name,unit,sex,age_min_days,age_max_days,ref_low,ref_high,reviewed_by\n"
    load(session, "labtests", header + "HB,Haemoglobin,g/dL,F,0,43800,12.0,15.5,\n")

    test = session.scalars(select(LabTest)).one()
    assert (test.ref_low, test.ref_high) == (Decimal("12.0"), Decimal("15.5"))
    assert test.reviewed_by == ""
    for bad in (
        "HB,Hb,g/dL,X,0,10,1,2,\n",
        "HB,Hb,g/dL,M,0,10,5,2,\n",
        "HB,Hb,g/dL,M,10,10,1,2,\n",
        "HB,Hb,g/dL,M,0,10,abc,2,\n",
    ):
        with pytest.raises(loader.MastersError):
            load(session, "labtests", header + bad)


def test_a_file_from_excel_with_a_byte_order_mark_loads(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "p.csv"
    path.write_text(PINS, encoding="utf-8-sig")

    result = loader.load_file(session, "pincodes", path, source="s", licence="l", now=NOW)

    assert result.inserted == 2
    with pytest.raises(loader.MastersError, match="Could not read"):
        loader.load_file(
            session, "pincodes", tmp_path / "none.csv", source="s", licence="l", now=NOW
        )


def test_the_cli_loads_the_bundled_sample_and_lists_it(
    session: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.masters_load(session, "sample-pincodes", file=None, source="", licence="") == 0
    assert cli.masters_list(session) == 0

    out = capsys.readouterr().out
    assert "4 added" in out and "pincodes: 4 rows" in out and "synthetic" in out
    assert lookup(session, "743203") == ("North 24 Parganas", "West Bengal")


def test_the_cli_reports_a_refusal(
    session: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("pin,office,district,state\n1,a,b,c\n")

    assert cli.masters_load(session, "pincodes", file=str(path), source="s", licence="l") == 1
    assert cli.masters_load(session, "pincodes", file=None, source="s", licence="l") == 1
    assert cli.masters_list(session) == 0

    captured = capsys.readouterr()
    assert "Not loaded" in captured.err and "No reference data" in captured.out
