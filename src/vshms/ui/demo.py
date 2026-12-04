"""Synthetic demo data and an in-memory store behind the first screens.

EVERYTHING HERE IS INVENTED: names, mobile numbers, rates and counts. No real patient or
hospital data. It exists so the screens can be built and tested before the real models land
(tasks B6 patients, C6 billing, B2/B3 users). Delete this module as those arrive.

The store lives on ``app.state`` (CLAUDE.md rule 10), so each test and each app gets its own.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from vshms.ui.filters import invoice_number

SITE_CODE = "KM1"
INVOICE_PREFIX = "R1"


class Status(StrEnum):
    WAITING = "waiting"
    WITH_DOCTOR = "with_doctor"
    TO_BILLING = "to_billing"
    DONE = "done"


@dataclass(frozen=True)
class Doctor:
    name: str
    department: str
    prefix: str
    available: bool = True
    note: str = ""


@dataclass(frozen=True)
class User:
    user_id: str
    name: str
    role: str

    @property
    def initials(self) -> str:
        parts = [p for p in self.name.replace(".", " ").split() if p not in {"Dr", "Sr"}]
        return "".join(p[0] for p in parts[:2]).upper()


@dataclass(frozen=True)
class Service:
    service_id: str
    name: str
    department: str
    rate: Decimal


@dataclass(frozen=True)
class Patient:
    uhid: str
    name: str
    age_label: str
    sex: str
    mobile: str
    guardian: str = ""
    category: str = "General"
    last_visit: date | None = None
    allergy: str = ""


@dataclass
class QueueEntry:
    token: str
    uhid: str
    doctor: str
    status: Status
    joined_at: datetime


@dataclass(frozen=True)
class QueueRow:
    token: str
    patient: Patient
    doctor: str
    status: Status
    waiting_minutes: int
    invoice_sequence: int | None = None


@dataclass(frozen=True)
class BillLine:
    service_id: str
    name: str
    department: str
    qty: int
    rate: Decimal
    amount: Decimal


@dataclass(frozen=True)
class Invoice:
    sequence: int
    number: str
    uhid: str
    lines: tuple[BillLine, ...]
    subtotal: Decimal
    discount: Decimal
    net: Decimal
    mode: str
    received: Decimal
    balance: Decimal
    created_at: datetime
    token: str = ""
    doctor: str = ""
    billed_by: str = ""


@dataclass(frozen=True)
class NewPatient:
    name: str
    sex: str
    age_label: str
    mobile: str
    guardian: str
    category: str


DOCTORS: tuple[Doctor, ...] = (
    Doctor("Dr. A. Rao", "Medicine", "A"),
    Doctor("Dr. S. Khan", "Paediatrics", "B"),
    Doctor("Dr. P. Bose", "Surgery", "C", available=False, note="From 5 pm"),
)

USERS: tuple[User, ...] = (
    User("priya", "Priya S.", "Reception"),
    User("rao", "Dr. A. Rao", "Doctor"),
    User("meena", "Sr. Meena T.", "Nurse"),
    User("ravi", "Ravi K.", "Pharmacy"),
)

SERVICES: tuple[Service, ...] = (
    Service("consult", "OPD consultation", "Consultation", Decimal("500.00")),
    Service("followup", "Follow-up consultation", "Consultation", Decimal("250.00")),
    Service("cbc", "Complete blood count (CBC)", "Laboratory", Decimal("300.00")),
    Service("crp", "C-reactive protein (CRP)", "Laboratory", Decimal("450.00")),
    Service("rbs", "Random blood sugar", "Laboratory", Decimal("80.00")),
    Service("urine", "Urine routine", "Laboratory", Decimal("120.00")),
    Service("ecg", "ECG", "Cardiology", Decimal("250.00")),
    Service("xray", "X-ray chest PA", "Radiology", Decimal("400.00")),
    Service("dressing", "Dressing, small", "Procedures", Decimal("150.00")),
    Service("injection", "Injection charge", "Procedures", Decimal("50.00")),
    Service("nebulise", "Nebulisation", "Procedures", Decimal("150.00")),
)

# PIN code to (district, state). Sample entries only; the full directory is task C5.
PIN_DIRECTORY: dict[str, tuple[str, str]] = {
    "743203": ("North 24 Parganas", "West Bengal"),
    "700001": ("Kolkata", "West Bengal"),
    "411001": ("Pune", "Maharashtra"),
    "110001": ("Central Delhi", "Delhi"),
}

CATEGORIES: tuple[str, ...] = ("General", "BPL", "Staff", "PM-JAY", "TPA / insurance")


def _patients(today: date) -> list[Patient]:
    def ago(days: int) -> date:
        return today - timedelta(days=days)

    return [
        Patient(
            "KM1-000812", "Anil Das", "52 Y", "M", "98000 12345", "Late B. Das", last_visit=ago(40)
        ),
        Patient(
            "KM1-000813", "Rina Das", "47 Y", "F", "98000 12345", "Anil Das", last_visit=ago(40)
        ),
        Patient(
            "KM1-002140", "Tuhin Das", "9 Y", "M", "98000 12345", "Anil Das", last_visit=ago(12)
        ),
        Patient(
            "KM1-003876",
            "Meera Ghosh",
            "34 Y",
            "F",
            "98000 20418",
            "Rahul Ghosh",
            last_visit=ago(1),
            allergy="Penicillin",
        ),
        Patient(
            "KM1-002871", "Rafiq Ali", "61 Y", "M", "98000 31877", "Late S. Ali", last_visit=ago(1)
        ),
        Patient(
            "KM1-004102", "Bikash Roy", "28 Y", "M", "98000 45091", "Sujit Roy", last_visit=ago(1)
        ),
        Patient(
            "KM1-001987", "Sunita Paul", "45 Y", "F", "98000 52230", "Amal Paul", last_visit=ago(9)
        ),
        Patient(
            "KM1-004390",
            "Baby of Lata Sen",
            "3 mo",
            "F",
            "98000 60731",
            "Lata Sen",
            last_visit=ago(1),
        ),
        Patient(
            "KM1-004391", "Joy Saha", "22 Y", "M", "98000 71245", "Biplab Saha", last_visit=ago(20)
        ),
        Patient(
            "KM1-000390",
            "Sujit Mondal",
            "61 Y",
            "M",
            "98000 83319",
            "Late K. Mondal",
            last_visit=ago(300),
        ),
        Patient(
            "KM1-000391",
            "Kalyani Mondal",
            "57 Y",
            "F",
            "98000 83319",
            "Sujit Mondal",
            last_visit=ago(300),
        ),
    ]


class DemoStore:
    """In-memory patients, queue and invoices. Not persistent: restarting resets it."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.clock = clock
        now = clock()
        self.doctors = DOCTORS
        self.users = USERS
        self.services = SERVICES
        self.patients: list[Patient] = _patients(now.date())
        self.invoices: list[Invoice] = []
        # Sample device status for the rail until real backup and sync status exist.
        self.device = {
            "mode": "Solo · works offline",
            "short": "Works offline",
            "short_backup": "Backup 2 h ago",
            "backup": "Last backup 2 hours ago",
        }
        self._next_uhid = 4513
        self._next_invoice = 124
        self.queue: list[QueueEntry] = [
            QueueEntry(
                "A-07", "KM1-003876", "Dr. A. Rao", Status.WITH_DOCTOR, now - timedelta(minutes=34)
            ),
            QueueEntry(
                "A-08", "KM1-002871", "Dr. A. Rao", Status.WAITING, now - timedelta(minutes=12)
            ),
            QueueEntry(
                "B-03", "KM1-001987", "Dr. S. Khan", Status.WAITING, now - timedelta(minutes=5)
            ),
            QueueEntry(
                "A-06", "KM1-004102", "Dr. A. Rao", Status.TO_BILLING, now - timedelta(minutes=48)
            ),
            QueueEntry(
                "B-02", "KM1-004390", "Dr. S. Khan", Status.DONE, now - timedelta(minutes=70)
            ),
        ]

    # --- lookups -------------------------------------------------------------------------

    def get(self, uhid: str) -> Patient | None:
        return next((p for p in self.patients if p.uhid == uhid), None)

    def doctor(self, name: str) -> Doctor | None:
        return next((d for d in self.doctors if d.name == name), None)

    def service(self, service_id: str) -> Service | None:
        return next((s for s in self.services if s.service_id == service_id), None)

    def search(self, query: str, limit: int = 12) -> list[Patient]:
        """Match UHID, name (any part) or mobile digits (3 or more), newest visit first."""
        needle = query.strip().lower()
        if not needle:
            return []
        digits = "".join(c for c in needle if c.isdigit())
        found = [
            p
            for p in self.patients
            if needle in p.name.lower()
            or needle in p.uhid.lower()
            or (len(digits) >= 3 and digits in p.mobile.replace(" ", ""))
        ]
        found.sort(key=lambda p: p.last_visit or date.min, reverse=True)
        return found[:limit]

    def same_mobile(self, mobile: str, exclude_uhid: str = "") -> list[Patient]:
        digits = "".join(c for c in mobile if c.isdigit())
        if len(digits) < 10:
            return []
        return [
            p
            for p in self.patients
            if p.mobile.replace(" ", "") == digits and p.uhid != exclude_uhid
        ]

    def search_services(self, query: str, limit: int = 8) -> list[Service]:
        needle = query.strip().lower()
        if not needle:
            return list(self.services[:limit])
        return [
            s for s in self.services if needle in s.name.lower() or needle in s.department.lower()
        ][:limit]

    def queue_rows(self, doctor: str | None = None) -> list[QueueRow]:
        now = self.clock()
        rows = [
            QueueRow(
                entry.token,
                patient,
                entry.doctor,
                entry.status,
                max(0, int((now - entry.joined_at).total_seconds() // 60)),
                self.invoice_sequence_for(entry.uhid) if entry.status == Status.DONE else None,
            )
            for entry in self.queue
            if (doctor is None or entry.doctor == doctor)
            and (patient := self.get(entry.uhid)) is not None
        ]
        order = {Status.WITH_DOCTOR: 0, Status.WAITING: 1, Status.TO_BILLING: 2, Status.DONE: 3}
        rows.sort(key=lambda r: (order[r.status], -r.waiting_minutes))
        return rows

    def active_token(self, uhid: str) -> str:
        """The token a patient is already queued under today (not yet done), or ''."""
        entry = next((e for e in self.queue if e.uhid == uhid and e.status != Status.DONE), None)
        return entry.token if entry else ""

    def invoice_sequence_for(self, uhid: str) -> int | None:
        """Sequence of the patient's most recent saved bill, if any."""
        bills = [i.sequence for i in self.invoices if i.uhid == uhid]
        return max(bills) if bills else None

    def counts(self) -> dict[str, int]:
        result = {s.value: 0 for s in Status}
        for entry in self.queue:
            result[entry.status.value] += 1
        result["total"] = len(self.queue)
        return result

    def waiting_for(self, doctor: str) -> int:
        return sum(1 for e in self.queue if e.doctor == doctor and e.status == Status.WAITING)

    def collected_today(self) -> Decimal:
        base = Decimal("102450.00")  # sample figure for the day before the first new bill
        return base + sum((i.received for i in self.invoices), Decimal(0))

    # --- changes -------------------------------------------------------------------------

    def next_uhid(self) -> str:
        return f"{SITE_CODE}-{self._next_uhid:06d}"

    def next_invoice_number(self) -> str:
        return invoice_number(INVOICE_PREFIX, self.clock(), self._next_invoice)

    def register(self, data: NewPatient) -> Patient:
        patient = Patient(
            uhid=self.next_uhid(),
            name=data.name,
            age_label=data.age_label,
            sex=data.sex,
            mobile=data.mobile,
            guardian=data.guardian,
            category=data.category,
            last_visit=self.clock().date(),
        )
        self._next_uhid += 1
        self.patients.append(patient)
        return patient

    def issue_token(self, uhid: str, doctor_name: str) -> str:
        doctor = self.doctor(doctor_name)
        if doctor is None:
            raise ValueError(f"Unknown doctor: {doctor_name}")
        issued = [
            int(e.token.split("-")[1]) for e in self.queue if e.token.startswith(doctor.prefix)
        ]
        token = f"{doctor.prefix}-{max(issued, default=0) + 1:02d}"
        self.queue.append(QueueEntry(token, uhid, doctor.name, Status.WAITING, self.clock()))
        return token

    def add_invoice(
        self,
        uhid: str,
        lines: tuple[BillLine, ...],
        subtotal: Decimal,
        discount: Decimal,
        net: Decimal,
        mode: str,
        received: Decimal,
        token: str = "",
        billed_by: str = "",
    ) -> Invoice:
        invoice = Invoice(
            sequence=self._next_invoice,
            number=self.next_invoice_number(),
            uhid=uhid,
            lines=lines,
            subtotal=subtotal,
            discount=discount,
            net=net,
            mode=mode,
            received=received,
            balance=net - received,
            created_at=self.clock(),
            token=token,
            doctor=next((e.doctor for e in self.queue if e.token == token and e.uhid == uhid), ""),
            billed_by=billed_by,
        )
        self._next_invoice += 1
        self.invoices.append(invoice)
        for entry in self.queue:
            if entry.uhid == uhid and entry.status == Status.TO_BILLING:
                entry.status = Status.DONE
        return invoice

    def invoice(self, sequence: int) -> Invoice | None:
        return next((i for i in self.invoices if i.sequence == sequence), None)


@dataclass
class FormErrors:
    """Field name to message, for re-rendering a form with inline errors."""

    messages: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.messages)

    def get(self, name: str) -> str:
        return self.messages.get(name, "")
