"""Migration b08a0187a297 adds the hospital's old patient number, empty for every patient already
there, and downgrades cleanly keeping the patients (synthetic data only)."""

from alembic import command
from sqlalchemy import inspect, text

from vshms import dbupgrade
from vshms.config import Settings
from vshms.db import make_engine

BEFORE = "011305b748fd"
THIS = "b08a0187a297"
INSERT = (
    "INSERT INTO patient (id, site_id, device_id, created_at, updated_hlc, deleted, uhid, name,"
    " sex, age_unit, mobile, alt_mobile, guardian_relation, guardian_name, address, pin,"
    " district, state, category, abha, allergy, language, registered_on)"
    " VALUES ('p-1', '', '', '2026-12-01 10:00:00', '', 0, 'KM1-000001', 'Test Patient Roy',"
    " 'M', 'Y', '9830011111', '', '', '', '', '', '', '', 'General', '', '', '', '2026-12-01')"
)


def test_existing_patients_get_an_empty_old_number_and_downgrade_keeps_them(
    settings: Settings,
) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(text(INSERT))
    engine.dispose()

    command.upgrade(config, THIS)

    engine = make_engine(settings)
    with engine.connect() as db:
        assert db.execute(text("SELECT old_number FROM patient")).scalar_one() == ""
    engine.dispose()
    command.downgrade(config, BEFORE)
    engine = make_engine(settings)
    assert "old_number" not in {c["name"] for c in inspect(engine).get_columns("patient")}
    with engine.connect() as db:
        assert db.execute(text("SELECT name FROM patient")).scalar_one() == "Test Patient Roy"
    engine.dispose()
