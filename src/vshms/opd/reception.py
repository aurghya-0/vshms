"""What the reception and OPD billing screens read and write, over the real database.

``Reception`` is built once per request from a ``Session``, the settings and a clock. It turns
database rows into the small view objects the templates use (``Patient``, ``QueueRow``,
``Invoice``...) and calls the services (``patients``, ``opd``, ``billing``) for every change. It
never touches a request and never commits: the route does.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vshms.admin.models import Practitioner
from vshms.billing import services as billing_services
from vshms.billing.models import Invoice as InvoiceRow
from vshms.billing.models import ServiceRate
from vshms.config import Settings
from vshms.core.clock import INDIA, Clock
from vshms.nursing import vitals
from vshms.opd import consult, revisit
from vshms.opd import services as queue
from vshms.opd.models import QueueToken, Status, Triage
from vshms.patients import services as patient_services
from vshms.patients.models import CATEGORIES
from vshms.patients.models import Patient as PatientRow
from vshms.patients.services import NewPatient

__all__ = ["CATEGORIES", "FormErrors", "NewPatient", "Reception", "Status"]


@dataclass(frozen=True)
class Doctor:
    id: str
    name: str
    department: str
    prefix: str
    available: bool = True
    note: str = ""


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
    consent_needed: bool = False  # imported from the old list; consent is taken at this visit


def vitals_line(reading: Triage | None, unit: str) -> str:
    """The vitals taken at triage in one line for the queue, such as "BP 128/84 · P 88 · 99.1 °F
    · SpO2 97% · 62.5 kg". Only what was taken is shown."""
    if reading is None:
        return ""
    parts = []
    if reading.systolic is not None and reading.diastolic is not None:
        parts.append(f"BP {reading.systolic}/{reading.diastolic}")
    if reading.pulse is not None:
        parts.append(f"P {reading.pulse}")
    if reading.temp_c10 is not None:
        parts.append(f"{vitals.from_c10(reading.temp_c10, unit)} °{unit}")
    if reading.spo2 is not None:
        parts.append(f"SpO2 {reading.spo2}%")
    if reading.weight_g is not None:
        parts.append(f"{Decimal(reading.weight_g) / 1000:.1f} kg")
    if reading.height_mm is not None:
        parts.append(f"{Decimal(reading.height_mm) / 10:.0f} cm")
    return " · ".join(parts)


@dataclass(frozen=True)
class QueueRow:
    token: str
    patient: Patient
    doctor: str
    status: Status
    waiting_minutes: int
    invoice_sequence: str | None = None
    token_id: str = ""
    vitals: str = ""  # the newest triage set, in one line (vitals_line)
    asked_back_on: date | None = None  # the follow-up date of the last consultation, if one
    free_revisit: bool = False  # the consultation fee is not charged (vshms.opd.revisit)


@dataclass(frozen=True)
class BillLine:
    service_id: str
    name: str
    department: str
    qty: int
    rate: Decimal
    amount: Decimal
    free: bool = False  # charged at nothing: a free revisit's consultation


@dataclass(frozen=True)
class Invoice:
    sequence: str  # the invoice's id: what the bill's web address carries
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
    discount_reason: str = ""
    cancelled: bool = False
    cancel_reason: str = ""


@dataclass
class FormErrors:
    """Field name to message, for re-rendering a form with inline errors."""

    messages: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.messages)

    def get(self, name: str) -> str:
        return self.messages.get(name, "")


def rupees(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(Decimal("0.01"))


def aware(moment: datetime) -> datetime:
    """SQLite hands datetimes back without a zone; everything stored is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def format_mobile(number: str) -> str:
    return f"{number[:5]} {number[5:]}" if len(number) == 10 else number


class Reception:
    def __init__(self, session: Session, settings: Settings, clock: Clock) -> None:
        self.session = session
        self.settings = settings
        self.clock: Callable[[], datetime] = lambda: clock().astimezone(INDIA)  # for display
        self.utc: Callable[[], datetime] = lambda: clock().astimezone(UTC)  # for what is stored

    @property
    def today(self) -> date:
        return self.clock().date()

    # --- reading -----------------------------------------------------------------------

    def _patient(self, row: PatientRow) -> Patient:
        return Patient(
            uhid=row.uhid,
            name=row.name,
            age_label=patient_services.age_label(row, self.today),
            sex=row.sex,
            mobile=format_mobile(row.mobile),
            guardian=f"{row.guardian_relation} {row.guardian_name}".strip()
            if row.guardian_name
            else "",
            category=row.category,
            last_visit=self._last_visit(row),
            allergy=row.allergy,
            consent_needed=row.consent_at is None,
        )

    def _last_visit(self, row: PatientRow) -> date | None:
        token = self.session.scalar(
            select(func.max(QueueToken.queue_date)).where(QueueToken.patient_id == row.id)
        )
        billed = self.session.scalar(
            select(func.max(InvoiceRow.invoice_date)).where(InvoiceRow.patient_id == row.id)
        )
        seen = [d for d in (token, billed, row.registered_on) if d]
        return max(seen) if seen else None

    def _doctor(self, row: Practitioner) -> Doctor:
        return Doctor(
            id=row.id,
            name=row.full_name,
            department=row.department.name if row.department else "",
            prefix=queue.prefix_of(row),
            available=row.active,
            note=row.queue_note,
        )

    @property
    def doctors(self) -> list[Doctor]:
        return [self._doctor(d) for d in queue.doctors(self.session)]

    def doctor(self, name: str) -> Doctor | None:
        return next((d for d in self.doctors if d.name == name), None)

    def doctor_row(self, name: str) -> Practitioner | None:
        return next((d for d in queue.doctors(self.session) if d.full_name == name), None)

    def get(self, uhid: str) -> Patient | None:
        row = patient_services.get_by_uhid(self.session, uhid)
        return self._patient(row) if row else None

    def service(self, service_id: str) -> Service | None:
        row = billing_services.get_service(self.session, service_id)
        return self._service(row) if row else None

    @staticmethod
    def _service(row: ServiceRate) -> Service:
        return Service(row.code, row.name, row.department, rupees(row.rate_paise))

    def search(self, query: str, limit: int = 12) -> list[Patient]:
        return [self._patient(p) for p in patient_services.search(self.session, query, limit)]

    def same_mobile(self, mobile: str, exclude_uhid: str = "") -> list[Patient]:
        return [
            self._patient(p)
            for p in patient_services.same_mobile(self.session, mobile, exclude_uhid)
        ]

    def search_services(self, query: str, limit: int = 8) -> list[Service]:
        return [
            self._service(s) for s in billing_services.list_services(self.session, query, limit)
        ]

    def queue_rows(self, doctor: str | None = None) -> list[QueueRow]:
        now = self.clock()
        unit = vitals.temp_unit(self.session)
        rows: list[QueueRow] = []
        for token in queue.todays_tokens(self.session, self.today):
            patient_row = self.session.get(PatientRow, token.patient_id)
            practitioner = self.session.get(Practitioner, token.practitioner_id)
            if patient_row is None or practitioner is None:
                continue
            if doctor is not None and practitioner.full_name != doctor:
                continue
            status = Status(token.status)
            rows.append(
                QueueRow(
                    token=token.token,
                    patient=self._patient(patient_row),
                    doctor=practitioner.full_name,
                    status=status,
                    waiting_minutes=max(
                        0,
                        int((now - aware(token.issued_at).astimezone(INDIA)).total_seconds() // 60),
                    ),
                    invoice_sequence=self._invoice_id_for(patient_row.id)
                    if status == Status.DONE
                    else None,
                    token_id=token.id,
                    vitals=vitals_line(consult.latest_triage(self.session, token.id), unit),
                    asked_back_on=revisit.asked_back(self.session, patient_row.id, self.today),
                    free_revisit=revisit.free_revisit(self.session, token, self.today) is not None,
                )
            )
        order = {Status.WITH_DOCTOR: 0, Status.WAITING: 1, Status.TO_BILLING: 2, Status.DONE: 3}
        rows.sort(key=lambda r: (order[r.status], -r.waiting_minutes))
        return rows

    def _invoice_id_for(self, patient_id: str) -> str | None:
        return self.session.scalar(
            select(InvoiceRow.id)
            .where(InvoiceRow.patient_id == patient_id, InvoiceRow.invoice_date == self.today)
            .order_by(InvoiceRow.created.desc())
            .limit(1)
        )

    def todays_token(self, uhid: str, token: str) -> QueueToken | None:
        row = patient_services.get_by_uhid(self.session, uhid)
        if row is None or not token:
            return None
        return self.session.scalars(
            select(QueueToken).where(
                QueueToken.patient_id == row.id, QueueToken.token == token,
                QueueToken.queue_date == self.today,
            )
        ).first()  # fmt: skip

    def free_revisit(self, uhid: str, token: str) -> revisit.FreeRevisit | None:
        """Whether the consultation on this token is a free revisit (vshms.opd.revisit)."""
        row = self.todays_token(uhid, token)
        return revisit.free_revisit(self.session, row, self.today) if row else None

    def due_back(self) -> list[Patient]:
        """Patients the doctor asked to come back today who have no token yet."""
        return [self._patient(p) for p in revisit.due_back(self.session, self.today)]

    def active_token(self, uhid: str) -> str:
        row = patient_services.get_by_uhid(self.session, uhid)
        token = queue.active_token(self.session, row.id, self.today) if row else None
        return token.token if token else ""

    def counts(self) -> dict[str, int]:
        result = {s.value: 0 for s in Status}
        tokens = queue.todays_tokens(self.session, self.today)
        for token in tokens:
            result[token.status] += 1
        result["total"] = len(tokens)
        return result

    def waiting_for(self, doctor: str) -> int:
        return sum(1 for r in self.queue_rows(doctor) if r.status == Status.WAITING)

    def collected_today(self) -> Decimal:
        return rupees(billing_services.collected_on(self.session, self.today))

    def next_uhid(self) -> str:
        return patient_services.next_uhid(
            self.session, self.settings.site_code, self.settings.device_code
        )

    def next_invoice_number(self) -> str:
        from vshms.stock.numbers import document_number

        return document_number(
            self.session, InvoiceRow.number, "R", self.settings.device_code, self.today
        )

    def invoice(self, invoice_id: str) -> Invoice | None:
        row = self.session.get(InvoiceRow, invoice_id)
        return self._invoice(row) if row else None

    def invoice_patient(self, invoice_id: str) -> Patient | None:
        row = self.session.get(InvoiceRow, invoice_id)
        patient_row = self.session.get(PatientRow, row.patient_id) if row else None
        return self._patient(patient_row) if patient_row else None

    def _invoice(self, row: InvoiceRow) -> Invoice:
        patient_row = self.session.get(PatientRow, row.patient_id)
        token = self.session.get(QueueToken, row.token_id) if row.token_id else None
        lines = tuple(
            BillLine(
                service_id=line.service_code,
                name=line.name,
                department=line.department,
                qty=line.qty,
                rate=rupees(line.rate_paise),
                amount=rupees(line.amount_paise),
            )
            for line in billing_services.invoice_lines(self.session, row.id)
        )
        void = billing_services.void_of(self.session, row.id)
        pays = billing_services.payments(self.session, row.id)
        received = sum((p.amount_paise for p in pays), 0)
        return Invoice(
            sequence=row.id,
            number=row.number,
            uhid=patient_row.uhid if patient_row else "",
            lines=lines,
            subtotal=rupees(row.subtotal_paise),
            discount=rupees(row.discount_paise),
            discount_reason=row.discount_reason,
            net=rupees(row.net_paise),
            mode=pays[0].mode if pays else "",
            received=rupees(received),
            balance=rupees(row.net_paise - received),
            created_at=aware(row.created).astimezone(INDIA),
            token=token.token if token else "",
            doctor=row.doctor_name,
            billed_by=row.billed_by_name,
            cancelled=void is not None,
            cancel_reason=void.reason if void else "",
        )

    # --- changing ----------------------------------------------------------------------

    def register(self, data: NewPatient, actor_id: str = "") -> PatientRow:
        return patient_services.register(
            self.session,
            data,
            site_code=self.settings.site_code,
            device_code=self.settings.device_code,
            now=self.utc(),
            today=self.today,
            actor_id=actor_id,
        )

    def issue_token(self, uhid: str, doctor_name: str, actor_id: str = "") -> str:
        row = patient_services.get_by_uhid(self.session, uhid)
        doctor = self.doctor_row(doctor_name)
        if row is None or doctor is None:
            raise queue.QueueError(f"Unknown patient or doctor: {uhid} / {doctor_name}")
        return queue.issue_token(
            self.session,
            patient_id=row.id,
            doctor=doctor,
            now=self.utc(),
            today=self.today,
            actor_id=actor_id,
        ).token

    def add_invoice(
        self,
        uhid: str,
        items: list[tuple[str, int]],
        *,
        discount: Decimal,
        discount_reason: str = "",
        mode: str,
        received: Decimal,
        token: str = "",
        billed_by_id: str = "",
        billed_by_name: str = "",
    ) -> Invoice:
        patient_row = patient_services.get_by_uhid(self.session, uhid)
        if patient_row is None:
            raise billing_services.BillingError("That patient does not exist.")
        token_row = self.session.scalars(
            select(QueueToken).where(
                QueueToken.patient_id == patient_row.id,
                QueueToken.token == token,
                QueueToken.queue_date == self.today,
            )
        ).first()
        practitioner = (
            self.session.get(Practitioner, token_row.practitioner_id) if token_row else None
        )
        free = token_row is not None and revisit.free_revisit(
            self.session, token_row, self.today
        ) is not None  # fmt: skip
        row = billing_services.create_invoice(
            self.session,
            billing_services.BillRequest(
                patient_id=patient_row.id,
                items=items,
                discount_paise=billing_services.to_paise(discount),
                discount_reason=discount_reason,
                mode=mode,
                received_paise=billing_services.to_paise(received),
                token_id=token_row.id if token_row else None,
                doctor_name=practitioner.full_name if practitioner else "",
                billed_by_id=billed_by_id,
                billed_by_name=billed_by_name,
                free_codes=frozenset({revisit.CONSULT_CODE}) if free else frozenset(),
            ),
            device_code=self.settings.device_code,
            now=self.utc(),
            today=self.today,
        )
        return self._invoice(row)
