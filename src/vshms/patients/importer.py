"""Import a hospital's existing patient list from a CSV or Excel (.xlsx) file.

Owner's decisions (08-12-2026):

- every row is registered as a new patient with a normal VSHMS UHID; the number the hospital
  used before (``old_number``) is kept on the patient and found by search;
- a row with the same mobile and the same name (ignoring case and spaces) as a patient already
  in VSHMS, or as an earlier row of the file, is a repeat and is skipped. The same mobile with a
  different name is added: families share one phone. Importing the same file twice adds nothing;
- imported patients have no consent recorded (``consent_at`` empty). Reception records it at the
  next visit, from the patient's page.

Like the opening stock import, checking and importing are the same code: the screen imports and
rolls back to show the check. A refused row is skipped and the others go in.

No Aadhaar column is ever read: full Aadhaar numbers must not be stored (CLAUDE.md). Nothing about
a patient is logged; the audit entry holds counts only.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy.orm import Session

from vshms.core import audit
from vshms.patients import services
from vshms.patients.models import CATEGORIES, Patient

MAX_BYTES = 5_000_000
MAX_ROWS = 20_000

COLUMNS = (
    "old_number", "name", "sex", "age", "dob", "mobile", "alt_mobile", "guardian_relation",
    "guardian", "address", "district", "state", "pin", "category",
)  # fmt: skip
REQUIRED = ("name", "sex", "mobile")
# Other names hospitals' registers and software commonly use for the same columns.
ALIASES = {
    "old_no": "old_number", "reg_no": "old_number", "registration_no": "old_number",
    "registration_number": "old_number", "uhid": "old_number", "mrd_no": "old_number",
    "mr_no": "old_number", "patient_id": "old_number", "id": "old_number", "opd_no": "old_number",
    "patient_name": "name", "full_name": "name", "patient": "name",
    "gender": "sex",
    "date_of_birth": "dob", "birth_date": "dob",
    "mobile_no": "mobile", "mobile_number": "mobile", "phone": "mobile", "phone_no": "mobile",
    "contact": "mobile", "contact_no": "mobile",
    "alternate_mobile": "alt_mobile", "other_mobile": "alt_mobile", "mobile_2": "alt_mobile",
    "relation": "guardian_relation",
    "guardian_name": "guardian", "father_husband_name": "guardian", "father_name": "guardian",
    "husband_name": "guardian", "care_of": "guardian", "c_o": "guardian",
    "pin_code": "pin", "pincode": "pin",
}  # fmt: skip
SAMPLE = (
    "old_number,name,sex,age,dob,mobile,guardian_relation,guardian,address,district,state,pin,"
    "category\n"
    "OPD/2019/114,Sample Patient One,M,58,,9800000001,S/o,Sample Father,12 Station Road,"
    "Kolkata,West Bengal,700001,General\n"
    "OPD/2021/2077,Sample Patient Two,F,,15-08-1990,9800000002,W/o,Sample Husband,,,,,BPL\n"
    "R-77,Sample Patient Three,M,7 M,,9800000002,S/o,Sample Husband,,,,,General\n"
)
RELATIONS = ("S/o", "D/o", "W/o", "C/o")
SEX_WORDS = {"m": "M", "male": "M", "f": "F", "female": "F", "o": "O", "other": "O",
             "t": "O", "transgender": "O"}  # fmt: skip
AGE = re.compile(r"(\d{1,3})\s*(y|yr|yrs|year|years|m|mo|mon|month|months|d|day|days)?\.?")
LIMITS = {"Y": 120, "M": 60, "D": 365}  # the largest age that makes sense in each unit


class PatientImportError(Exception):
    """The file as a whole cannot be used; nothing was imported."""


@dataclass
class Row:
    line: int  # line in the file; the header is line 1
    values: dict[str, str]
    name: str = ""
    uhid: str = ""
    problem: str = ""


@dataclass
class ImportResult:
    rows: list[Row] = field(default_factory=list)
    ignored_columns: list[str] = field(default_factory=list)

    @property
    def imported(self) -> list[Row]:
        return [r for r in self.rows if not r.problem]

    @property
    def refused(self) -> list[Row]:
        return [r for r in self.rows if r.problem]


# ---------------------------------------------------------------- reading the file


def _column(header: str) -> str:
    key = "_".join(re.sub(r"[-./\\]", " ", header.strip().lower()).split())
    return ALIASES.get(key, key)


def _cell(value: object) -> str:
    """An Excel cell as the text a CSV file would hold."""
    if value is None:
        return ""
    if isinstance(value, datetime | date):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # 9830011111.0 is a mobile number, not a fraction
    return str(value)


def _excel_rows(data: bytes) -> list[list[str]]:
    from openpyxl import load_workbook  # only needed for Excel files

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as error:
        raise PatientImportError("The Excel file could not be read; save it again") from error
    try:
        sheet = book.worksheets[0]
        rows: list[list[str]] = []
        for cells in sheet.iter_rows(values_only=True):
            if len(rows) > MAX_ROWS + 1:
                raise PatientImportError(f"The file has more than {MAX_ROWS:,} rows; split it")
            rows.append([_cell(c) for c in cells])
        return rows
    finally:
        book.close()


def _csv_rows(data: bytes) -> list[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")  # Excel's older Windows encoding
    first = text.splitlines()[0] if text else ""
    delimiter = next((d for d in ",;\t" if d in first), ",")
    return list(csv.reader(io.StringIO(text), delimiter=delimiter))


def read_file(data: bytes, file_name: str) -> tuple[list[Row], list[str]]:
    """The file's rows and the columns that will be ignored."""
    if not data.strip():
        raise PatientImportError("The file is empty")
    if len(data) > MAX_BYTES:
        raise PatientImportError("The file is larger than 5 MB; split it into smaller files")
    excel = file_name.lower().endswith(".xlsx") or data[:4] == b"PK\x03\x04"
    table = _excel_rows(data) if excel else _csv_rows(data)
    header = table[0] if table else []
    columns = [_column(h) for h in header]
    missing = [c for c in REQUIRED if c not in columns]
    if missing:
        raise PatientImportError(
            "The first line must name the columns; missing: " + ", ".join(missing)
        )
    ignored = [h.strip() for h, c in zip(header, columns, strict=True)
               if c not in COLUMNS and h.strip()]  # fmt: skip
    rows: list[Row] = []
    for line, cells in enumerate(table[1:], start=2):
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) == MAX_ROWS:
            raise PatientImportError(f"The file has more than {MAX_ROWS:,} rows; split it")
        values = {
            c: " ".join(v.split()) for c, v in zip(columns, cells, strict=False) if c in COLUMNS
        }
        rows.append(Row(line=line, values=values))
    if not rows:
        raise PatientImportError("The file has a header line but no rows")
    return rows, ignored


# ---------------------------------------------------------------- reading one value


def parse_mobile(raw: str, what: str = "mobile") -> str:
    number = services.digits(raw)
    if len(number) == 12 and number.startswith("91"):
        number = number[2:]
    elif len(number) == 11 and number.startswith("0"):
        number = number[1:]
    if len(number) != 10:
        raise ValueError(f"The {what} number must have 10 digits")
    return number


def parse_dob(raw: str, today: date) -> date:
    for pattern in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            born = datetime.strptime(raw, pattern).date()
        except ValueError:
            continue
        if born > today or born.year < today.year - LIMITS["Y"]:
            raise ValueError("The date of birth is not possible")
        return born
    raise ValueError("Write the date of birth as day-month-year, such as 15-08-1990")


def parse_age(raw: str) -> tuple[int, str]:
    found = AGE.fullmatch(raw.lower())
    if found is None:
        raise ValueError("Write the age as a number of years, or such as 7 M or 10 days")
    value, word = int(found.group(1)), found.group(2) or "y"
    unit = "D" if word.startswith("d") else "M" if word.startswith("m") else "Y"
    if value > LIMITS[unit]:
        raise ValueError("The age is not possible")
    return value, unit


def _sex(raw: str) -> str:
    sex = SEX_WORDS.get(raw.lower())
    if sex is None:
        raise ValueError("Write the sex as M, F or O")
    return sex


def _category(raw: str) -> str:
    if not raw:
        return "General"
    found = next((c for c in CATEGORIES if c.lower() == raw.lower()), None)
    if found is None:
        raise ValueError("The category must be one of: " + ", ".join(CATEGORIES))
    return found


def _text(values: dict[str, str], key: str, longest: int, what: str) -> str:
    value = values.get(key, "")
    if len(value) > longest:
        raise ValueError(f"The {what} is longer than {longest} letters")
    return value


def _same_person(name: str) -> str:
    return " ".join(name.split()).casefold()


def _new_patient(row: Row, today: date) -> services.NewPatient:
    v = row.values
    name = _text(v, "name", 120, "name")
    if not name:
        raise ValueError("The name is missing")
    dob = parse_dob(v["dob"], today) if v.get("dob") else None
    age_value, age_unit = (None, "Y") if dob or not v.get("age") else parse_age(v["age"])
    if dob is None and age_value is None:
        raise ValueError("Give a date of birth or an age")
    guardian = _text(v, "guardian", 120, "guardian's name")
    relation = v.get("guardian_relation", "")
    relation = next((r for r in RELATIONS if r.lower() == relation.lower()), "C/o")
    pin = services.digits(v.get("pin", ""))
    if pin and len(pin) != 6:
        raise ValueError("The PIN code must have 6 digits")
    return services.NewPatient(
        name=name, sex=_sex(v.get("sex", "")), mobile=parse_mobile(v.get("mobile", "")),
        category=_category(v.get("category", "")), dob=dob, age_value=age_value,
        age_unit=age_unit,
        alt_mobile=parse_mobile(v["alt_mobile"], "other mobile") if v.get("alt_mobile") else "",
        guardian_relation=relation if guardian else "", guardian_name=guardian,
        address=_text(v, "address", 200, "address"), pin=pin,
        district=_text(v, "district", 80, "district"), state=_text(v, "state", 60, "state"),
    )  # fmt: skip


# ---------------------------------------------------------------- the whole file


def load_patients(
    session: Session, *, data: bytes, file_name: str, site_code: str, device_code: str,
    actor_id: str, now: datetime, today: date,
) -> ImportResult:  # fmt: skip
    """Register every acceptable row. The caller commits to keep them, or rolls back to show the
    check. Raises ``PatientImportError`` if the file as a whole cannot be used."""
    rows, ignored = read_file(data, file_name)
    result = ImportResult(ignored_columns=ignored)
    seen: dict[tuple[str, str], int] = {}  # (mobile, name) of each row imported: its line
    for row in rows:
        try:
            new = _new_patient(row, today)
            old_number = _text(row.values, "old_number", 40, "old number")
            key = (new.mobile, _same_person(new.name))
            if key in seen:
                raise ValueError(f"Skipped: the same patient as line {seen[key]}")
            already = next((p for p in services.same_mobile(session, new.mobile)
                            if _same_person(p.name) == _same_person(new.name)), None)  # fmt: skip
            if already is not None:
                raise ValueError(f"Skipped: already registered as {already.uhid}")
            patient: Patient = services.register(
                session, new, site_code=site_code, device_code=device_code, now=now,
                today=today, actor_id=actor_id, consented=False, old_number=old_number,
            )  # fmt: skip
            row.name, row.uhid = patient.name, patient.uhid
            seen[key] = row.line
        except (ValueError, services.PatientError) as error:
            row.problem = str(error)
        result.rows.append(row)
    if result.imported:
        name = file_name.replace("\\", "/").rsplit("/", 1)[-1][:120] or "file"
        audit.record(session, action="patient.list_imported", now=now, actor_id=actor_id,
                     entity_type="patient",
                     detail={"file": name, "rows": len(result.imported),
                             "refused": len(result.refused)})  # fmt: skip
    return result
