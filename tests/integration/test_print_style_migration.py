"""Migration df916ce1bef9 adds the hospital's print style, empty until chosen, and downgrades
cleanly (synthetic data only)."""

from alembic import command
from sqlalchemy import inspect, text

from vshms import dbupgrade
from vshms.config import Settings
from vshms.db import make_engine

BEFORE = "b8d41f6c2e09"
THIS = "df916ce1bef9"


def test_the_print_style_starts_empty_and_downgrades_cleanly(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)

    command.upgrade(config, THIS)

    engine = make_engine(settings)
    with engine.connect() as db:
        rows = db.execute(text("SELECT count(*) FROM print_style")).scalar_one()
    engine.dispose()
    assert rows == 0
    command.downgrade(config, BEFORE)
    engine = make_engine(settings)
    assert "print_style" not in inspect(engine).get_table_names()
    engine.dispose()
