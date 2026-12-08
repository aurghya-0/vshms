"""Migration 011305b748fd adds the hospital's UPI ID, empty until set, and downgrades cleanly
(synthetic data only)."""

from alembic import command
from sqlalchemy import inspect, text

from vshms import dbupgrade
from vshms.config import Settings
from vshms.db import make_engine

BEFORE = "df916ce1bef9"
THIS = "011305b748fd"


def test_the_upi_id_starts_empty_and_downgrades_cleanly(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)

    command.upgrade(config, THIS)

    engine = make_engine(settings)
    with engine.connect() as db:
        rows = db.execute(text("SELECT count(*) FROM upi_payee")).scalar_one()
    engine.dispose()
    assert rows == 0
    command.downgrade(config, BEFORE)
    engine = make_engine(settings)
    assert "upi_payee" not in inspect(engine).get_table_names()
    engine.dispose()
