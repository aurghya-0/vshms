"""Migration 75af39361f26 adds the closing setting and marks closings made by the computer
itself; closings made before it were all made by a person (synthetic data only)."""

from alembic import command
from sqlalchemy import text

from vshms import dbupgrade
from vshms.config import Settings
from vshms.db import make_engine

BEFORE = "a3c9e1f05b27"
THIS = "75af39361f26"
CLOSING = text(
    "INSERT INTO billing_day_closing (id, site_id, device_id, created_at, updated_hlc, deleted,"
    " closing_date, cash_paise, upi_paise, card_paise, entries, cash_counted_paise,"
    " difference_paise, reason, supersedes_id, closed_at, closed_by_id) VALUES ('c-1', 'KM',"
    " '1', '2026-12-06 16:00:00', '', 0, '2026-12-06', 50000, 0, 0, 1, 50000, 0, '', NULL,"
    " '2026-12-06 16:00:00', 'cashier-1')"
)


def test_a_closing_made_before_the_update_is_kept_as_closed_by_a_person(
    settings: Settings,
) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(CLOSING)
    engine.dispose()

    command.upgrade(config, THIS)

    engine = make_engine(settings)
    with engine.connect() as db:
        row = db.execute(
            text("SELECT cash_counted_paise, automatic FROM billing_day_closing")
        ).one()
        policies = db.execute(text("SELECT count(*) FROM billing_closing_policy")).scalar_one()
    engine.dispose()
    assert tuple(row) == (50000, False) and policies == 0


def test_the_closing_setting_downgrades_with_closings_in_place(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    config = dbupgrade.alembic_config(settings)
    command.upgrade(config, BEFORE)
    engine = make_engine(settings)
    with engine.begin() as db:
        db.execute(CLOSING)
    engine.dispose()
    command.upgrade(config, THIS)

    command.downgrade(config, BEFORE)

    engine = make_engine(settings)
    with engine.connect() as db:
        count = db.execute(text("SELECT count(*) FROM billing_day_closing")).scalar_one()
    engine.dispose()
    assert count == 1
