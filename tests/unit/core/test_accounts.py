import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import accounts
from vshms.core.permissions import ADMIN_ONLY, CATALOGUE, DEFAULT_ROLES


@pytest.fixture
def seeded(session: Session) -> Session:
    accounts.seed_default_roles(session)
    return session


def test_every_default_permission_is_in_the_catalogue() -> None:
    for code, (_name, permissions) in DEFAULT_ROLES.items():
        assert permissions <= set(CATALOGUE), code


def test_the_eight_default_roles_exist(seeded: Session) -> None:
    codes = set(seeded.scalars(select(accounts.Role.code)))

    assert codes == {
        "reception", "doctor", "nurse", "pharmacist", "lab", "billing", "manager", "admin",
    }  # fmt: skip


def test_seeding_twice_creates_nothing_and_keeps_edits(seeded: Session) -> None:
    accounts.set_role_permission(
        seeded, role_code="reception", permission="billing.refund", granted=True
    )

    assert accounts.seed_default_roles(seeded) == []
    user = accounts.create_user(
        seeded, username="r1", full_name="Test Receptionist", role_codes=["reception"]
    )
    assert "billing.refund" in accounts.permissions_for(seeded, user.id)


def test_a_user_gets_the_union_of_their_roles(seeded: Session) -> None:
    user = accounts.create_user(
        seeded, username="p1", full_name="Test Person", role_codes=["reception", "pharmacist"]
    )

    held = accounts.permissions_for(seeded, user.id)

    assert {"patient.register", "pharmacy.dispense"} <= held
    assert accounts.role_codes_for(seeded, user.id) == ["pharmacist", "reception"]


def test_only_the_administrator_holds_the_admin_only_permissions(seeded: Session) -> None:
    for code, (_name, permissions) in DEFAULT_ROLES.items():
        if code != "admin":
            assert not permissions & ADMIN_ONLY, code
    assert DEFAULT_ROLES["admin"][1] >= ADMIN_ONLY


def test_removing_a_role_tombstones_it_and_the_permissions_go(seeded: Session) -> None:
    user = accounts.create_user(
        seeded, username="p2", full_name="Test Person", role_codes=["pharmacist"]
    )

    accounts.remove_role(seeded, user_id=user.id, role_code="pharmacist")

    assert accounts.permissions_for(seeded, user.id) == frozenset()
    row = seeded.scalars(select(accounts.UserRole)).one()
    assert row.deleted is True  # kept as a tombstone, not hard-deleted


def test_a_role_can_be_given_back(seeded: Session) -> None:
    user = accounts.create_user(seeded, username="p3", full_name="Test Person", role_codes=["lab"])
    accounts.remove_role(seeded, user_id=user.id, role_code="lab")

    accounts.assign_role(seeded, user_id=user.id, role_code="lab")

    assert accounts.permissions_for(seeded, user.id) == {"patient.view"}
    assert len(seeded.scalars(select(accounts.UserRole)).all()) == 1


def test_revoking_a_permission_from_a_role_takes_effect(seeded: Session) -> None:
    user = accounts.create_user(seeded, username="n1", full_name="Test Nurse", role_codes=["nurse"])

    accounts.set_role_permission(
        seeded, role_code="nurse", permission="indent.request", granted=False
    )

    assert "indent.request" not in accounts.permissions_for(seeded, user.id)
    assert "stock.view" in accounts.permissions_for(seeded, user.id)


def test_an_inactive_user_may_do_nothing(seeded: Session) -> None:
    user = accounts.create_user(seeded, username="a1", full_name="Test Admin", role_codes=["admin"])
    user.active = False
    seeded.flush()

    assert accounts.permissions_for(seeded, user.id) == frozenset()
    assert accounts.principal_for(seeded, user.id) is None


def test_usernames_are_unique_and_case_insensitive(seeded: Session) -> None:
    accounts.create_user(seeded, username="Asha", full_name="Test Asha", role_codes=[])

    with pytest.raises(accounts.AccountError, match="taken"):
        accounts.create_user(seeded, username="asha", full_name="Other", role_codes=[])


def test_unknown_role_and_permission_are_refused(seeded: Session) -> None:
    with pytest.raises(accounts.AccountError, match="Unknown role"):
        accounts.create_user(seeded, username="x", full_name="X Y", role_codes=["wizard"])
    with pytest.raises(accounts.AccountError, match="Unknown permission"):
        accounts.set_role_permission(seeded, role_code="lab", permission="x.y", granted=True)
    with pytest.raises(accounts.AccountError, match="username and a full name"):
        accounts.create_user(seeded, username=" ", full_name="", role_codes=[])
