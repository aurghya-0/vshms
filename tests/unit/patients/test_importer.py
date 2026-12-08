"""Importing a hospital's patient list from CSV or Excel (owner's decisions, 08-12-2026): each row
gets a new UHID and keeps its old number; the same mobile and name is a repeat and is skipped;
imported patients have no consent recorded until their next visit. Synthetic data only."""

import io
import json
from datetime import UTC, date, datetime

import pytest
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core.audit import AuditEvent
from vshms.patients import importer, services
from vshms.patients.models import Patient

NOW = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
TODAY = date(2026, 12, 8)
HEADER = "old_number,name,sex,age,dob,mobile,guardian,address,district,state,pin,category\n"


def load(session: Session, text: str, name: str = "patients.csv") -> importer.ImportResult:
    return importer.load_patients(session, data=text.encode("utf-8"), file_name=name,
                                  site_code="KM", device_code="1", actor_id="admin", now=NOW,
                                  today=TODAY)  # fmt: skip


def test_each_row_gets_a_new_uhid_and_keeps_its_old_number(session: Session) -> None:
    result = load(session, HEADER + "OPD/2019/114,Test Patient Roy,M,58,,98300 11111,,"
                  "12 Sample Road,Kolkata,West Bengal,700001,General\n")  # fmt: skip

    (patient,) = session.scalars(select(Patient)).all()
    assert [r.uhid for r in result.imported] == ["KM1-000001"] == [patient.uhid]
    assert (patient.old_number, patient.name, patient.sex, patient.mobile) == (
        "OPD/2019/114", "Test Patient Roy", "M", "9830011111")  # fmt: skip
    assert (patient.age_value, patient.age_recorded_on, patient.district) == (58, TODAY, "Kolkata")


def test_imported_patients_have_no_consent_until_their_next_visit(session: Session) -> None:
    load(session, HEADER + ",Test Patient Roy,M,58,,9830011111,,,,,,\n")

    patient = session.scalars(select(Patient)).one()

    assert patient.consent_at is None


def test_the_same_mobile_and_name_is_skipped_as_already_registered(session: Session) -> None:
    first = load(session, HEADER + ",Test Patient Roy,M,58,,9830011111,,,,,,\n")

    again = load(session, HEADER + ",test  patient ROY,M,58,,9830011111,,,,,,\n")

    assert len(first.imported) == 1 and again.imported == []
    assert "already registered" in again.refused[0].problem
    assert first.imported[0].uhid in again.refused[0].problem


def test_family_members_sharing_a_mobile_are_all_added(session: Session) -> None:
    result = load(session, HEADER + ",Test Patient Roy,M,58,,9830011111,,,,,,\n"
                  ",Test Patient Roy Jr,M,12,,9830011111,,,,,,\n"
                  ",Test Patient Roy,M,58,,9830011111,,,,,,\n")  # fmt: skip

    assert len(result.imported) == 2
    assert [r.line for r in result.refused] == [4]  # the repeat inside the file
    assert result.refused[0].problem == "Skipped: the same patient as line 2"


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        ("F,,15-08-1990", ("F", date(1990, 8, 15), None, "Y")),
        ("Female,,15/08/1990", ("F", date(1990, 8, 15), None, "Y")),
        ("male,,1990-08-15", ("M", date(1990, 8, 15), None, "Y")),
        ("O,7 M,", ("O", None, 7, "M")),
        ("M,10 days,", ("M", None, 10, "D")),
        ("F,34 yrs,", ("F", None, 34, "Y")),
    ],
)
def test_sex_age_and_date_of_birth_are_read_as_hospitals_write_them(
    session: Session, cells: str, expected: tuple[object, ...]
) -> None:
    load(session, "name,sex,age,dob,mobile\n" + f"Test Patient Das,{cells},9830022222\n")

    p = session.scalars(select(Patient)).one()

    assert (p.sex, p.dob, p.age_value, p.age_unit) == expected


@pytest.mark.parametrize("mobile", ["+91 98300 33333", "098300 33333", "919830033333"])
def test_a_country_code_or_leading_zero_on_the_mobile_is_dropped(
    session: Session, mobile: str
) -> None:
    load(session, f'name,sex,age,mobile\nTest Patient Sen,M,40,"{mobile}"\n')

    assert session.scalars(select(Patient.mobile)).one() == "9830033333"


@pytest.mark.parametrize(
    ("row", "why"),
    [
        (",M,40,9830044444", "name"),
        ("Test Patient Nag,X,40,9830044444", "sex"),
        ("Test Patient Nag,M,,9830044444", "date of birth or an age"),
        ("Test Patient Nag,M,40,12345", "mobile"),
        ("Test Patient Nag,M,140,9830044444", "age"),
    ],
)
def test_a_row_that_cannot_be_right_is_refused_and_the_rest_go_in(
    session: Session, row: str, why: str
) -> None:
    result = load(session, f"name,sex,age,mobile\n{row}\nTest Patient Pal,F,30,9830055555\n")

    assert [r.line for r in result.refused] == [2] and why in result.refused[0].problem
    assert [r.name for r in result.imported] == ["Test Patient Pal"]


def test_an_aadhaar_column_is_never_read(session: Session) -> None:
    """Full Aadhaar numbers must never be stored (CLAUDE.md)."""
    result = load(session, "name,sex,age,mobile,aadhaar\nTest Patient Bose,M,40,9830066666,"
                  "1234 5678 9012\n")  # fmt: skip

    assert result.ignored_columns == ["aadhaar"]
    assert "1234" not in repr(session.scalars(select(Patient)).one().__dict__)


def test_common_column_names_are_understood(session: Session) -> None:
    load(session, "Reg No,Patient Name,Gender,Age,Mobile No,Father/Husband Name,Address\n"
         "R-77,Test Patient Kar,F,29,9830077777,Test Guardian Kar,3 Sample Lane\n")  # fmt: skip

    p = session.scalars(select(Patient)).one()

    assert (p.old_number, p.name, p.guardian_relation, p.guardian_name, p.address) == (
        "R-77", "Test Patient Kar", "C/o", "Test Guardian Kar", "3 Sample Lane")  # fmt: skip


def test_an_excel_file_is_read_like_a_csv(session: Session) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Reg No", "Name", "Sex", "DOB", "Mobile"])
    sheet.append([1042, "Test Patient Ghosh", "M", datetime(1971, 3, 2), 9830088888])
    data = io.BytesIO()
    book.save(data)

    result = importer.load_patients(session, data=data.getvalue(), file_name="old.xlsx",
                                    site_code="KM", device_code="1", actor_id="admin", now=NOW,
                                    today=TODAY)  # fmt: skip

    p = session.scalars(select(Patient)).one()
    assert len(result.imported) == 1
    assert (p.old_number, p.dob, p.mobile) == ("1042", date(1971, 3, 2), "9830088888")


@pytest.mark.parametrize(
    ("text", "why"),
    [("", "empty"), ("name,sex,mobile\n", "no rows"), ("sex,age\nM,40\n", "missing: name")],
)
def test_a_file_that_cannot_be_used_imports_nothing(session: Session, text: str, why: str) -> None:
    with pytest.raises(importer.PatientImportError, match=why):
        load(session, text)


def test_the_import_is_audited_without_names(session: Session) -> None:
    load(session, HEADER + ",Test Patient Roy,M,58,,9830011111,,,,,,\n")

    events = session.scalars(select(AuditEvent).where(
        AuditEvent.action == "patient.list_imported")).all()  # fmt: skip

    assert len(events) == 1
    detail = json.loads(events[0].detail)
    assert detail == {"file": "patients.csv", "rows": 1, "refused": 0}
    assert "Roy" not in events[0].detail


def test_consent_given_later_is_recorded_and_audited(session: Session) -> None:
    load(session, HEADER + ",Test Patient Roy,M,58,,9830011111,,,,,,\n")
    patient = session.scalars(select(Patient)).one()

    services.record_consent(session, patient, actor_id="desk-1", now=NOW)

    assert patient.consent_at is not None
    assert session.scalars(select(AuditEvent.action).where(
        AuditEvent.entity_id == patient.id)).all()[-1] == "patient.consent_recorded"  # fmt: skip


def test_the_old_number_finds_the_patient(session: Session) -> None:
    load(session, HEADER + "OPD/2019/114,Test Patient Roy,M,58,,9830011111,,,,,,\n")

    assert [p.name for p in services.search(session, "opd/2019/114")] == ["Test Patient Roy"]
