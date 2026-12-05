"""Migrations 4223e53fe789, 5e1c0a7b9d42 and 355ec647381c give existing roles the new IPD
permissions (synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.config import Settings, get_settings
from vshms.core import accounts
from vshms.db import make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "8dcf5965bc4b"


@pytest.fixture
def alembic_config(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    # migrations/env.py reads the cached get_settings(): clear it so this test's data folder is
    # used, not whichever folder an earlier test cached.
    monkeypatch.setenv("VSHMS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    yield config
    get_settings.cache_clear()


def granted(session: Session, role_code: str) -> set[str]:
    rows = session.scalars(
        select(accounts.RolePermission.permission)
        .join(accounts.Role, accounts.Role.id == accounts.RolePermission.role_id)
        .where(accounts.Role.code == role_code, accounts.RolePermission.deleted.is_(False))
    )
    return set(rows)


def test_existing_roles_get_the_ipd_permissions_without_reviving_removed_ones(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, BEFORE)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("nurse", "doctor", "manager", "lab"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        doctor = session.scalars(select(accounts.Role).where(accounts.Role.code == "doctor")).one()
        session.add(accounts.RolePermission(role_id=doctor.id, permission="ipd.discharge",
                                            deleted=True))  # removed by this hospital  # fmt: skip
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "4223e53fe789")  # later migrations grant more

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {code: granted(session, code) for code in ("nurse", "doctor", "manager", "lab")}
    engine.dispose()
    assert held["nurse"] == {"ipd.view", "ipd.admit", "ipd.transfer"}
    assert held["doctor"] == {"ipd.view"}
    assert held["manager"] == {"ipd.view", "ipd.enter_late"}
    assert held["lab"] == set()


def test_existing_roles_get_the_ipd_screen_permissions(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "38296d731c4b")
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("nurse", "reception", "billing", "pharmacist", "doctor"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        billing = session.scalars(
            select(accounts.Role).where(accounts.Role.code == "billing")
        ).one()
        session.add(accounts.RolePermission(role_id=billing.id, permission="ipd.bill",
                                            deleted=True))  # removed by this hospital  # fmt: skip
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "5e1c0a7b9d42")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {c: granted(session, c)
                for c in ("nurse", "reception", "billing", "pharmacist", "doctor")}  # fmt: skip
    engine.dispose()
    assert held["nurse"] == {"ipd.charge"}
    assert held["reception"] == {"ipd.deposit"}
    assert held["billing"] == {"ipd.charge", "ipd.deposit"}
    assert held["pharmacist"] == {"ipd.view"}
    assert held["doctor"] == set()


def test_ward_and_desk_roles_get_the_clearance_permission(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "5e1c0a7b9d42")
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("nurse", "reception", "billing", "doctor"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.flush()
        reception = session.scalars(
            select(accounts.Role).where(accounts.Role.code == "reception")
        ).one()
        session.add(accounts.RolePermission(role_id=reception.id, permission="ipd.clear",
                                            deleted=True))  # removed by this hospital  # fmt: skip
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "355ec647381c")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {c: granted(session, c) for c in ("nurse", "reception", "billing", "doctor")}
    engine.dispose()
    assert held == {"nurse": {"ipd.clear"}, "reception": set(), "billing": {"ipd.clear"},
                    "doctor": set()}  # fmt: skip


def test_nurses_get_the_charting_permission(alembic_config: Config, settings: Settings) -> None:
    command.upgrade(alembic_config, "355ec647381c")
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("nurse", "doctor"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "03ba8e4952be")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {c: granted(session, c) for c in ("nurse", "doctor")}
    engine.dispose()
    assert held == {"nurse": {"nursing.chart"}, "doctor": set()}


def test_an_existing_nursing_setting_gets_the_8_am_chart_day(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "03ba8e4952be")
    engine = make_engine(settings)
    with engine.begin() as connection:
        connection.execute(sa.text("INSERT INTO nursing_policy (id, temp_unit, created_at) "
                                   "VALUES ('p1', 'C', '2026-12-01')"))  # fmt: skip
    engine.dispose()

    command.upgrade(alembic_config, "107ad2a32db9")

    engine = make_engine(settings)
    with engine.connect() as connection:
        row = connection.execute(
            sa.text("SELECT temp_unit, day_start_hour FROM nursing_policy")
        ).one()
    engine.dispose()
    assert tuple(row) == ("C", 8)


def test_pharmacists_and_managers_keep_seeing_stock_numbers(
    alembic_config: Config, settings: Settings
) -> None:
    command.upgrade(alembic_config, "107ad2a32db9")
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        for code in ("pharmacist", "manager", "nurse"):
            session.add(accounts.Role(code=code, name=code.title()))
        session.commit()
    engine.dispose()

    command.upgrade(alembic_config, "d8d79d299d88")

    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        held = {c: "stock.quantities" in granted(session, c) for c in ("pharmacist", "manager",
                                                                       "nurse")}  # fmt: skip
    engine.dispose()
    assert held == {"pharmacist": True, "manager": True, "nurse": False}
