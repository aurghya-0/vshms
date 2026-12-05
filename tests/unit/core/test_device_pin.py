"""A PIN belongs to one computer (docs/SYNC.md, part 2): it is kept in ``core_device_pin``,
which is not a synced table, so neither the PIN hash nor the wrong-try count ever reaches the
outbox, and so never the relay. Synthetic data only."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.helpers import fast_hasher
from vshms.config import Settings
from vshms.core import accounts, auth
from vshms.sync.outbox import Outbox, syncable_tables

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def outbox_tables(session: Session) -> list[str]:
    return list(session.scalars(select(Outbox.table_name).order_by(Outbox.seq)))


def test_the_pin_table_is_not_synced() -> None:
    names = {table.name for table in syncable_tables()}

    assert "core_device_pin" not in names and "core_user" in names


def test_setting_and_using_a_pin_writes_nothing_to_the_outbox(session: Session) -> None:
    hasher = fast_hasher()
    accounts.seed_default_roles(session)
    user = accounts.create_user(session, username="meena", full_name="Meena Test",
                                role_codes=["nurse"])  # fmt: skip
    session.commit()
    before = len(outbox_tables(session))

    auth.set_pin(session, hasher, user, "4821", now=T0)
    with pytest.raises(auth.SignInError):
        auth.sign_in_pin(session, hasher, user_id=user.id, pin="0000", now=T0)
    auth.sign_in_pin(session, hasher, user_id=user.id, pin="4821", now=T0)
    session.commit()

    added = outbox_tables(session)[before:]
    assert "core_device_pin" not in added and "core_user" not in added
    snapshots = session.scalars(select(Outbox.snapshot).where(Outbox.table_name == "core_user"))
    assert all("pin" not in snapshot for snapshot in snapshots)


def test_a_person_without_a_pin_on_this_computer_is_not_offered(session: Session) -> None:
    hasher = fast_hasher()
    accounts.seed_default_roles(session)
    with_pin = accounts.create_user(session, username="asha", full_name="Asha Test",
                                    role_codes=["nurse"])  # fmt: skip
    accounts.create_user(session, username="ravi", full_name="Ravi Test", role_codes=["nurse"])
    auth.set_pin(session, hasher, with_pin, "4821", now=T0)
    session.commit()

    offered = auth.people_with_pin(session)

    assert [p.user_id for p in offered] == [with_pin.id]


@pytest.mark.parametrize(("url", "online"), [("", False), ("https://relay.example.test", True)])
def test_the_cloud_address_switches_an_install_online(url: str, online: bool) -> None:
    assert Settings(cloud_url=url).online is online


@pytest.mark.parametrize(
    ("url", "allowed"),
    [("https://relay.example.test", True), ("http://127.0.0.1:8788", True),
     ("http://localhost:8788/", True), ("http://relay.example.test", False),
     ("http://127.0.0.1.example.test", False)],
)  # fmt: skip
def test_the_cloud_address_must_be_https_except_on_this_computer(url: str, allowed: bool) -> None:
    try:
        Settings(cloud_url=url)
    except ValueError:
        accepted = False
    else:
        accepted = True

    assert accepted is allowed
