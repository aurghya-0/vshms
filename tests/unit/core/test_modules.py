from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.core import modules
from vshms.core.append_only import AppendOnlyError

NOW = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
ALL_BUILT = frozenset({"opd", "pharmacy", "stock"})


def switch(session: Session, code: str, enabled: bool) -> bool:
    return modules.set_enabled(session, code=code, enabled=enabled, actor_id="admin-1", now=NOW)


def test_every_built_module_is_on_by_default(session: Session) -> None:
    assert modules.enabled_codes(session) == ALL_BUILT


def test_reserved_modules_cannot_be_turned_on(session: Session) -> None:
    with pytest.raises(modules.ModuleError, match="not available yet"):
        switch(session, "lab", True)


def test_ipd_starts_off_and_can_be_switched_on(session: Session) -> None:
    assert "ipd" not in modules.enabled_codes(session)

    switch(session, "ipd", True)

    assert "ipd" in modules.enabled_codes(session)


def test_unknown_module_is_refused(session: Session) -> None:
    with pytest.raises(modules.ModuleError, match="Unknown module"):
        switch(session, "nope", False)


def test_a_pharmacy_only_hospital_turns_off_opd(session: Session) -> None:
    changed = switch(session, "opd", False)

    assert changed is True
    assert modules.enabled_codes(session) == {"pharmacy", "stock"}


def test_switching_to_the_current_state_changes_nothing(session: Session) -> None:
    assert switch(session, "opd", True) is False
    assert session.scalars(select(modules.ModuleChange)).first() is None


def test_pharmacy_needs_stock_and_stock_cannot_go_while_pharmacy_is_on(session: Session) -> None:
    with pytest.raises(modules.ModuleError, match="Turn off Pharmacy first"):
        switch(session, "stock", False)

    switch(session, "pharmacy", False)
    switch(session, "stock", False)
    with pytest.raises(modules.ModuleError, match="needs Stock and purchasing"):
        switch(session, "pharmacy", True)


def test_the_last_module_cannot_be_turned_off(session: Session) -> None:
    switch(session, "pharmacy", False)
    switch(session, "stock", False)

    with pytest.raises(modules.ModuleError, match="At least one module"):
        switch(session, "opd", False)


def test_turning_back_on_updates_the_setting_and_keeps_the_history(session: Session) -> None:
    switch(session, "opd", False)
    switch(session, "opd", True)

    settings = session.scalars(select(modules.ModuleSetting)).all()
    history = session.scalars(
        select(modules.ModuleChange).order_by(modules.ModuleChange.created_at)
    )
    assert [(s.code, s.enabled) for s in settings] == [("opd", True)]
    assert [(c.enabled, c.actor_id) for c in history] == [(False, "admin-1"), (True, "admin-1")]


def test_module_changes_are_append_only(session: Session) -> None:
    switch(session, "opd", False)
    session.commit()
    change = session.scalars(select(modules.ModuleChange)).one()

    change.enabled = True
    with pytest.raises(AppendOnlyError):
        session.flush()


def test_landing_is_the_first_module_that_is_on() -> None:
    assert modules.landing_path(ALL_BUILT) == "/"
    assert modules.landing_path(frozenset({"pharmacy", "stock"})) == "/pharmacy"
    assert modules.landing_path(frozenset({"stock"})) == "/stock"


# --- quick choices and the pharmacy-only edition ------------------------------------------------


def test_the_pharmacy_choice_leaves_only_the_pharmacy_and_stock_on(session: Session) -> None:
    switch(session, "ipd", True)

    changed = modules.apply_preset(session, code="pharmacy", actor_id="admin-1", now=NOW)

    assert changed == 2
    assert modules.enabled_codes(session) == {"pharmacy", "stock"}
    assert modules.landing_path(modules.enabled_codes(session)) == "/pharmacy"


def test_the_whole_hospital_choice_turns_back_on_what_the_pharmacy_choice_turned_off(
    session: Session,
) -> None:
    modules.apply_preset(session, code="pharmacy", actor_id="admin-1", now=NOW)
    switch(session, "stock", True)  # already on: nothing changes

    modules.apply_preset(session, code="hospital", actor_id="admin-1", now=NOW)

    assert modules.enabled_codes(session) == ALL_BUILT  # IPD stays as it was: off


def test_a_quick_choice_works_whatever_was_switched_off_before(session: Session) -> None:
    """Pharmacy needs stock: with both off, the choice turns stock on before the pharmacy."""
    switch(session, "pharmacy", False)
    switch(session, "stock", False)

    modules.apply_preset(session, code="pharmacy", actor_id="admin-1", now=NOW)

    assert modules.enabled_codes(session) == {"pharmacy", "stock"}


def test_choosing_what_is_already_set_changes_nothing(session: Session) -> None:
    assert modules.apply_preset(session, code="hospital", actor_id="admin-1", now=NOW) == 0


def test_an_unknown_quick_choice_is_refused(session: Session) -> None:
    with pytest.raises(modules.ModuleError, match="Unknown choice"):
        modules.apply_preset(session, code="clinic", actor_id="admin-1", now=NOW)


def test_a_new_pharmacy_install_starts_with_only_the_pharmacy_and_stock(session: Session) -> None:
    changed = modules.start_as(session, edition="pharmacy", now=NOW)

    assert changed and modules.enabled_codes(session) == {"pharmacy", "stock"}
    records = session.scalars(select(modules.ModuleChange)).all()
    assert {r.actor_id for r in records} == {"system"}


def test_the_edition_never_undoes_a_choice_already_made(session: Session) -> None:
    """Applied only while no module has ever been switched, here or on another computer."""
    switch(session, "ipd", True)

    changed = modules.start_as(session, edition="pharmacy", now=NOW)

    assert not changed and "opd" in modules.enabled_codes(session)


def test_the_edition_is_applied_once_only(session: Session) -> None:
    modules.start_as(session, edition="pharmacy", now=NOW)
    switch(session, "opd", True)  # the administrator turns OPD back on

    again = modules.start_as(session, edition="pharmacy", now=NOW)

    assert not again and "opd" in modules.enabled_codes(session)


def test_a_hospital_install_is_left_as_it_is(session: Session) -> None:
    assert not modules.start_as(session, edition="hospital", now=NOW)
    assert modules.enabled_codes(session) == ALL_BUILT
