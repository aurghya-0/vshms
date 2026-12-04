"""Charges on an inpatient's account: daily lines worked out from the stay (both billing modes),
lines typed in by a person, and reversals. Synthetic data only."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.ipd.conftest import TODAY, make_patient
from vshms.billing.models import ServiceRate
from vshms.core import audit
from vshms.core.append_only import AppendOnlyError
from vshms.core.clock import INDIA
from vshms.ipd import admissions as adm
from vshms.ipd import beds, charges
from vshms.ipd.beddays import CountRule, Policy
from vshms.ipd.models import Admission, Bed, BillingMode, ChargeKind, DischargeKind, IpdCharge

# Late morning on 10 December, Indian time.
NOW = datetime(2026, 12, 10, 11, 0, tzinfo=INDIA)


def entry(now: datetime = NOW) -> adm.Entry:
    return adm.Entry("manager-1", now, may_enter_late=True, late_reason="From the ward register")


@pytest.fixture
def icu_bed(session: Session, ward_beds: list[Bed]) -> Bed:
    icu = beds.add_category(session, name="ICU", icu=True, rates=beds.Rates(500000, 100000),
                            actor_id="a", now=NOW)  # fmt: skip
    ward = beds.add_ward(session, name="ICU", actor_id="a", now=NOW)
    (bed,) = beds.add_beds(session, ward_id=ward.id, first_label="ICU-1", count=1, room="",
                           category_id=icu.id, actor_id="a", now=NOW)  # fmt: skip
    return bed


def admit(session: Session, bed: Bed, at: datetime, mode: BillingMode = BillingMode.AT_DISCHARGE,
          patient_no: int = 1) -> Admission:  # fmt: skip
    patient = make_patient(session, patient_no)
    return adm.admit(session, patient_id=patient.id, bed_id=bed.id, admitted_at=at,
                     billing_mode=mode, entry=entry(), device_code="1", today=TODAY)  # fmt: skip


def discharge(session: Session, admission: Admission, at: datetime) -> None:
    adm.discharge(session, admission_id=admission.id, discharged_at=at,
                  kind=DischargeKind.NORMAL, entry=entry())  # fmt: skip


def daily(session: Session, admission: Admission) -> list[tuple[int, str, int]]:
    """(day of month, kind, amount in rupees) for the standing automatic lines."""
    return sorted(
        (c.charge_date.day, c.kind, c.amount_paise // 100)
        for c in charges._standing(session, admission.id)
        if c.automatic
    )


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=INDIA)


# ---- the hospital's settings ------------------------------------------------------------------


def test_the_defaults_are_calendar_days_and_one_bill_at_discharge(session: Session) -> None:
    current = charges.settings(session)

    assert current.policy == Policy(CountRule.CALENDAR, 12, 6)
    assert current.billing_mode == BillingMode.AT_DISCHARGE


def test_settings_are_saved_audited_and_checked(session: Session) -> None:
    charges.change_settings(session, policy=Policy(CountRule.MIDNIGHT, 10, 4),
                            billing_mode=BillingMode.RUNNING, actor_id="a", now=NOW)  # fmt: skip
    charges.change_settings(session, policy=Policy(CountRule.BLOCK_24H, 10, 8),
                            billing_mode=BillingMode.RUNNING, actor_id="a", now=NOW)  # fmt: skip

    assert charges.settings(session).policy == Policy(CountRule.BLOCK_24H, 10, 8)
    assert [e.action for e in session.scalars(select(audit.AuditEvent))].count(
        "ipd.settings.changed") == 2  # fmt: skip
    with pytest.raises(charges.ChargeError, match="cut-off hour"):
        charges.change_settings(
            session,
            policy=Policy(CountRule.CALENDAR, 24, 6),
            billing_mode=BillingMode.RUNNING,
            actor_id="a",
            now=NOW,
        )
    with pytest.raises(charges.ChargeError, match="grace period"):
        charges.change_settings(
            session,
            policy=Policy(CountRule.CALENDAR, 12, -1),
            billing_mode=BillingMode.RUNNING,
            actor_id="a",
            now=NOW,
        )


# ---- daily lines: bill at discharge -----------------------------------------------------------


def test_a_stay_entered_on_the_discharge_day_gets_all_its_daily_lines_at_once(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(7, 21))  # entered late, on the 10th
    discharge(session, admission, at(10, 10))  # before noon: the 10th is not charged

    result = charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert result == charges.SyncResult(added=3, reversed=0)  # bed only: no nursing/visit rate
    assert daily(session, admission) == [(7, "bed", 800), (8, "bed", 800), (9, "bed", 800)]
    assert charges.total_paise(session, admission.id) == 240000


def test_syncing_again_changes_nothing(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(7, 21))
    discharge(session, admission, at(10, 10))
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    again = charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert again == charges.SyncResult(0, 0)
    assert len(charges.lines(session, admission.id)) == 3


def test_nursing_and_visit_lines_follow_their_category_rates(
    session: Session, ward_beds: list[Bed], icu_bed: Bed
) -> None:
    admission = admit(session, icu_bed, at(9, 9))
    discharge(session, admission, at(10, 9))

    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert daily(session, admission) == [(9, "bed", 5000), (9, "nursing", 1000)]


def test_moving_to_the_icu_charges_that_day_at_the_icu_rate(
    session: Session, ward_beds: list[Bed], icu_bed: Bed
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))
    adm.transfer(session, admission_id=admission.id, bed_id=icu_bed.id, moved_at=at(9, 16),
                 entry=entry())  # fmt: skip
    discharge(session, admission, at(10, 9))

    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert daily(session, admission) == [(8, "bed", 800), (9, "bed", 5000), (9, "nursing", 1000)]


# ---- daily lines: running bill ----------------------------------------------------------------


def test_a_running_bill_grows_a_day_at_a_time_and_keeps_each_days_rate(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10), BillingMode.RUNNING)
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry(at(9, 23)))
    category = session.get(beds.BedCategory, ward_beds[0].category_id)  # type: ignore[attr-defined]
    beds.change_rates(session, category_id=category.id, rates=beds.Rates(90000), actor_id="a",
                      now=NOW)  # fmt: skip

    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry(at(10, 9)))

    assert daily(session, admission) == [(9, "bed", 800), (10, "bed", 900)]


def test_an_earlier_discharge_entered_later_reverses_the_extra_days(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(7, 10), BillingMode.RUNNING)
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry(at(10, 11)))
    assert len(daily(session, admission)) == 4  # 7, 8, 9, 10
    discharge(session, admission, at(9, 8))  # the patient really left on the 9th, before noon

    result = charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert result == charges.SyncResult(added=0, reversed=2)
    assert daily(session, admission) == [(7, "bed", 800), (8, "bed", 800)]
    assert len(charges.lines(session, admission.id)) == 6  # 4 lines and 2 reversals, all kept


def test_a_cancelled_admission_has_every_daily_line_reversed(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10), BillingMode.RUNNING)
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())
    adm.cancel_admission(session, admission_id=admission.id, reason="Wrong patient",
                         entry=entry())  # fmt: skip

    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert charges.total_paise(session, admission.id) == 0
    assert daily(session, admission) == []


def test_undoing_a_transfer_recharges_the_day_at_the_old_bed(
    session: Session, ward_beds: list[Bed], icu_bed: Bed
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10), BillingMode.RUNNING)
    adm.transfer(session, admission_id=admission.id, bed_id=icu_bed.id, moved_at=at(10, 9),
                 entry=entry())  # fmt: skip
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())
    adm.undo_last_transfer(session, admission_id=admission.id, reason="Wrong bed", entry=entry())

    result = charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())

    assert result == charges.SyncResult(added=1, reversed=2)  # ICU bed and nursing on the 10th
    assert daily(session, admission) == [(9, "bed", 800), (10, "bed", 800)]


# ---- other lines ------------------------------------------------------------------------------


def test_a_service_from_the_rate_list_is_charged_at_its_rate(
    session: Session, ward_beds: list[Bed]
) -> None:
    session.add(ServiceRate(code="o2", name="Oxygen per hour", department="Ward",
                            rate_paise=15000))  # fmt: skip
    admission = admit(session, ward_beds[0], at(9, 10))

    line = charges.add_service(session, admission_id=admission.id, service_code="o2", qty=6,
                               charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip

    assert (line.description, line.qty, line.amount_paise, line.kind) == (
        "Oxygen per hour", 6, 90000, "service",
    )  # fmt: skip
    with pytest.raises(charges.ChargeError, match="No such service"):
        charges.add_service(session, admission_id=admission.id, service_code="nope", qty=1,
                            charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"kind": ChargeKind.BED}, "come from the stay"),
        ({"description": "  "}, "what the charge is for"),
        ({"description": "x" * 121}, "under 120"),
        ({"qty": 0}, "between 1"),
        ({"rate_paise": -1}, "rate looks wrong"),
        ({"charge_date": date(2026, 12, 8)}, "during the stay"),
        ({"charge_date": date(2026, 12, 11)}, "during the stay"),
        ({"admission_id": "missing"}, "No such admission"),
    ],
)
def test_a_typed_in_charge_is_checked(
    session: Session, ward_beds: list[Bed], changes: dict[str, object], message: str
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    values: dict[str, object] = {
        "admission_id": admission.id, "kind": ChargeKind.OTHER, "description": "Dressing set",
        "qty": 2, "rate_paise": 25000, "charge_date": date(2026, 12, 9), **changes,
    }  # fmt: skip

    with pytest.raises(charges.ChargeError, match=message):
        charges.add_charge(session, entry=entry(), **values)  # type: ignore[arg-type]


def test_a_charge_can_be_dated_on_the_discharge_day(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(7, 10))
    discharge(session, admission, at(9, 18))

    line = charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                              description="Discharge kit", qty=1, rate_paise=5000,
                              charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip

    assert line.amount_paise == 5000


def test_a_mistaken_charge_is_reversed_with_a_reason_and_the_original_kept(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    line = charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                              description="Nebulisation", qty=3, rate_paise=20000,
                              charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip

    with pytest.raises(charges.ChargeError, match="Say why"):
        charges.reverse_charge(session, charge_id=line.id, reason=" ", entry=entry())
    reversal = charges.reverse_charge(session, charge_id=line.id, reason="Given only once",
                                      entry=entry())  # fmt: skip

    assert (reversal.qty, reversal.amount_paise, reversal.reverses_id) == (-3, -60000, line.id)
    assert charges.total_paise(session, admission.id) == 0
    assert session.get(IpdCharge, line.id).amount_paise == 60000  # type: ignore[union-attr]
    with pytest.raises(charges.ChargeError, match="already been reversed"):
        charges.reverse_charge(session, charge_id=line.id, reason="again", entry=entry())
    with pytest.raises(charges.ChargeError, match="itself a reversal"):
        charges.reverse_charge(session, charge_id=reversal.id, reason="undo", entry=entry())
    with pytest.raises(charges.ChargeError, match="No such charge"):
        charges.reverse_charge(session, charge_id="missing", reason="x", entry=entry())


def test_a_daily_line_cannot_be_reversed_by_hand(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    charges.sync_daily_charges(session, admission_id=admission.id, entry=entry())
    bed_line = charges.lines(session, admission.id)[0]

    with pytest.raises(charges.ChargeError, match="correct the stay"):
        charges.reverse_charge(session, charge_id=bed_line.id, reason="Waive", entry=entry())


def test_charge_lines_cannot_be_edited(session: Session, ward_beds: list[Bed]) -> None:
    admission = admit(session, ward_beds[0], at(9, 10))
    line = charges.add_charge(session, admission_id=admission.id, kind=ChargeKind.OTHER,
                              description="Dressing", qty=1, rate_paise=100,
                              charge_date=date(2026, 12, 9), entry=entry())  # fmt: skip

    line.amount_paise = 1
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_expected_days_shows_the_count_before_charging(
    session: Session, ward_beds: list[Bed]
) -> None:
    admission = admit(session, ward_beds[0], at(8, 10))

    days = charges.expected_days(session, admission.id, as_of=NOW + timedelta(hours=1))

    assert [d.on.day for d in days] == [8, 9, 10]
