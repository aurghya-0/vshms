"""Staff rules without HTTP: several roles per person, PIN only, doctors linked to sign-ins, and
the hospital can never lose its last administrator (synthetic data only)."""

from datetime import UTC, datetime, timedelta

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.helpers import fast_hasher
from vshms.admin import staff
from vshms.admin.models import Practitioner
from vshms.core import accounts, audit, auth
from vshms.core.permissions import DEFAULT_ROLES

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
LETTER = "b"  # a doctor's token letter (a constant, so linters do not read it as a secret)


@pytest.fixture
def hasher() -> PasswordHasher:
    return fast_hasher()


@pytest.fixture
def owner(session: Session, hasher: PasswordHasher) -> accounts.User:
    accounts.seed_default_roles(session)
    user = staff.add_staff(
        session, hasher, full_name="Owner Test", pin="4821", role_codes=["admin"],
        actor_id="", now=NOW,
    )  # fmt: skip
    session.commit()
    return user


def add(session: Session, hasher: PasswordHasher, name: str, *roles: str, **kw):  # type: ignore[no-untyped-def]
    return staff.add_staff(
        session, hasher, full_name=name, pin="3816", role_codes=list(roles), actor_id="a",
        now=NOW, **kw,
    )  # fmt: skip


# ---- roles ------------------------------------------------------------------------------------


def test_a_person_with_two_roles_may_do_what_either_role_allows(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Rina Test", "nurse", "billing")

    held = accounts.permissions_for(session, user.id)

    assert {"pharmacy.dispense", "stock.view", "billing.refund"} <= held
    assert "stock.masters" not in held


def test_changing_roles_tombstones_the_dropped_role_rather_than_deleting_it(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Mita Test", "reception", "nurse")

    staff.update_staff(
        session, user_id=user.id, full_name="Mita Test", role_codes=["reception"],
        actor_id=owner.id, now=NOW,
    )  # fmt: skip

    assert accounts.role_codes_for(session, user.id) == ["reception"]
    rows = session.scalars(
        select(accounts.UserRole).where(accounts.UserRole.user_id == user.id)
    ).all()
    assert sorted(r.deleted for r in rows) == [False, True]


def test_an_unknown_role_or_no_role_is_refused(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    with pytest.raises(staff.StaffError, match="Unknown role"):
        add(session, hasher, "Ghost Test", "wizard")
    with pytest.raises(staff.StaffError, match="at least one role"):
        add(session, hasher, "Nobody Test")


@pytest.mark.parametrize("pin", ["0000", "1234", "4321", "9876", "12", "12a4"])
def test_a_guessable_or_malformed_pin_is_refused(
    session: Session, hasher: PasswordHasher, owner: accounts.User, pin: str
) -> None:
    with pytest.raises(staff.StaffError):
        staff.add_staff(
            session, hasher, full_name="Pin Test", pin=pin, role_codes=["nurse"], actor_id="a",
            now=NOW,
        )  # fmt: skip


@pytest.mark.parametrize(
    ("pin", "guessable"),
    [("1111", True), ("3456", True), ("6543", True), ("1357", False), ("4821", False),
     ("1123", False)],
)  # fmt: skip
def test_repeated_or_running_digits_are_guessable(pin: str, guessable: bool) -> None:
    assert auth.is_guessable_pin(pin) is guessable


def test_sign_in_names_are_made_from_the_name_and_never_clash(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    first = add(session, hasher, "Dr. Anita Sen", "nurse")
    second = add(session, hasher, "Anita Roy", "nurse")
    odd = add(session, hasher, "অনিতা", "nurse")

    assert (first.username, second.username, odd.username) == ("anita", "anita2", "staff")


# ---- the last administrator -------------------------------------------------------------------


def test_the_last_administrator_cannot_lose_the_admin_role(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    with pytest.raises(staff.StaffError, match="last administrator"):
        staff.update_staff(
            session, user_id=owner.id, full_name="Owner Test", role_codes=["doctor"],
            actor_id=owner.id, now=NOW,
        )  # fmt: skip

    assert accounts.role_codes_for(session, owner.id) == ["admin"]


def test_the_last_administrator_cannot_be_switched_off_by_anyone(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    helper = add(session, hasher, "Helper Test", "manager")

    with pytest.raises(staff.StaffError, match="last administrator"):
        staff.set_active(session, user_id=owner.id, active=False, actor_id=helper.id, now=NOW)


def test_with_a_second_administrator_the_first_may_step_down(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    second = add(session, hasher, "Second Test", "admin")

    staff.update_staff(
        session, user_id=owner.id, full_name="Owner Test", role_codes=["reception"],
        actor_id=second.id, now=NOW,
    )  # fmt: skip

    assert accounts.role_codes_for(session, owner.id) == ["reception"]


def test_a_switched_off_administrator_does_not_count(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    second = add(session, hasher, "Second Test", "admin")
    staff.set_active(session, user_id=second.id, active=False, actor_id=owner.id, now=NOW)

    with pytest.raises(staff.StaffError, match="last administrator"):
        staff.update_staff(
            session, user_id=owner.id, full_name="Owner Test", role_codes=["nurse"],
            actor_id=owner.id, now=NOW,
        )  # fmt: skip


# ---- switching off and PINs -------------------------------------------------------------------


def test_switching_someone_off_stops_their_sign_in_and_is_audited(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Leaving Test", "nurse")

    staff.set_active(session, user_id=user.id, active=False, actor_id=owner.id, now=NOW)

    with pytest.raises(auth.SignInError):
        auth.sign_in_pin(session, hasher, user_id=user.id, pin="3816", now=NOW)
    actions = [e.action for e in session.scalars(select(audit.AuditEvent))]
    assert "user.deactivated" in actions
    assert session.get(accounts.User, user.id) is not None  # nothing is deleted


def test_a_new_pin_lifts_a_lockout(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Forgetful Test", "nurse")
    for _ in range(5):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=user.id, pin="0000", now=NOW)

    staff.reset_pin(session, hasher, user_id=user.id, pin="5927", actor_id=owner.id, now=NOW)

    signed = auth.sign_in_pin(session, hasher, user_id=user.id, pin="5927", now=NOW)
    assert signed.id == user.id


def test_a_bad_new_pin_is_refused_and_an_unknown_person_is_an_error(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    with pytest.raises(staff.StaffError, match="too easy"):
        staff.reset_pin(session, hasher, user_id=owner.id, pin="2222", actor_id=owner.id, now=NOW)
    with pytest.raises(staff.StaffError, match="No such staff member"):
        staff.set_active(session, user_id="missing", active=False, actor_id=owner.id, now=NOW)


# ---- doctors ----------------------------------------------------------------------------------


def test_a_doctor_on_the_staff_is_linked_to_their_queue_entry(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Dr. Test Bose", "doctor", "admin",
               doctor=staff.DoctorDetails(qualification="MBBS", token_prefix=LETTER))  # fmt: skip

    doctor = staff.doctor_for(session, user.id)

    assert doctor is not None and doctor.token_prefix == LETTER.upper() and doctor.active is True


def test_renaming_a_doctor_renames_their_queue_entry_and_a_returning_doctor_is_available(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Dr. Test Kar", "doctor")
    staff.update_staff(session, user_id=user.id, full_name="Dr. Test Kar", role_codes=["nurse"],
                       actor_id=owner.id, now=NOW)  # fmt: skip
    assert staff.doctor_for(session, user.id).active is False  # type: ignore[union-attr]

    staff.update_staff(session, user_id=user.id, full_name="Dr. T. Kar", role_codes=["doctor"],
                       actor_id=owner.id, now=NOW)  # fmt: skip

    doctor = staff.doctor_for(session, user.id)
    assert doctor is not None and doctor.active is True and doctor.full_name == "Dr. T. Kar"
    assert len(session.scalars(select(Practitioner)).all()) == 1


def test_giving_an_existing_person_the_doctor_role_adds_them_to_the_queue(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    staff.update_staff(session, user_id=owner.id, full_name="Owner Test",
                       role_codes=["admin", "doctor"], actor_id=owner.id, now=NOW)  # fmt: skip

    assert staff.doctor_for(session, owner.id) is not None


def test_switching_off_a_doctor_stops_their_tokens(
    session: Session, hasher: PasswordHasher, owner: accounts.User
) -> None:
    user = add(session, hasher, "Dr. Test Das", "doctor")

    staff.set_active(session, user_id=user.id, active=False, actor_id=owner.id, now=NOW)

    assert staff.doctor_for(session, user.id).active is False  # type: ignore[union-attr]


def test_a_visiting_doctor_needs_a_name_and_marking_unavailable_is_audited_once(
    session: Session, owner: accounts.User
) -> None:
    with pytest.raises(staff.StaffError, match="needs a name"):
        staff.add_doctor(session, full_name=" ", details=staff.DoctorDetails(), actor_id="a",
                         now=NOW)  # fmt: skip
    doctor = staff.add_doctor(session, full_name="Dr. Visit", details=staff.DoctorDetails(),
                              actor_id=owner.id, now=NOW)  # fmt: skip

    for _ in range(2):
        staff.set_doctor_available(session, doctor_id=doctor.id, available=False,
                                   actor_id=owner.id, now=NOW + timedelta(minutes=1))  # fmt: skip

    actions = [e.action for e in session.scalars(select(audit.AuditEvent))]
    assert actions.count("practitioner.unavailable") == 1
    assert doctor.user_id is None
    with pytest.raises(staff.StaffError, match="No such doctor"):
        staff.set_doctor_available(session, doctor_id="missing", available=True, actor_id="a",
                                   now=NOW)  # fmt: skip


# ---- what each role may do by default ---------------------------------------------------------


def test_only_pharmacists_and_administrators_manage_medicines_and_stock() -> None:
    managing = {"stock.masters", "stock.receive", "stock.adjust"}

    may_manage = {code for code, (_n, perms) in DEFAULT_ROLES.items() if managing <= perms}

    assert may_manage == {"pharmacist", "admin"}


def test_nurses_and_reception_dispense_and_see_stock_but_not_scheduled_drugs() -> None:
    for code in ("nurse", "reception"):
        perms = DEFAULT_ROLES[code][1]
        assert {"pharmacy.dispense", "stock.view"} <= perms, code
        assert not perms & {"stock.masters", "stock.receive", "pharmacy.dispense_scheduled"}, code


def test_the_manager_approves_orders_and_indents_but_does_not_handle_stock() -> None:
    perms = DEFAULT_ROLES["manager"][1]

    assert {"purchasing.approve", "indent.approve", "billing.view", "stock.view"} <= perms
    assert not perms & {"stock.receive", "pharmacy.dispense", "admin.masters"}


def test_ipd_desk_staff_admit_doctors_discharge_and_only_managers_enter_late() -> None:
    roles = {code: perms for code, (_n, perms) in DEFAULT_ROLES.items()}

    for desk in ("nurse", "reception"):
        assert {"ipd.view", "ipd.admit", "ipd.transfer"} <= roles[desk], desk
        assert not roles[desk] & {"ipd.discharge", "ipd.enter_late"}, desk
    assert "ipd.discharge" in roles["doctor"] and "ipd.admit" not in roles["doctor"]
    late = {code for code, perms in roles.items() if "ipd.enter_late" in perms}
    assert late == {"manager", "admin"}
