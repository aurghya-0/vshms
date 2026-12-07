"""How printouts look: the header colour and the report style (vshms.admin.print_style)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from vshms.admin import print_style
from vshms.admin.models import PrintStyle
from vshms.colors import contrast_with_white
from vshms.core import audit

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
FROM_SETTINGS = "#0b5d4b"


def test_until_chosen_the_settings_colour_and_classic_reports_are_used(session: Session) -> None:
    style = print_style.current(session)

    assert style.report_theme == "classic"
    assert style.accent(FROM_SETTINGS) == FROM_SETTINGS


def test_an_administrator_chooses_red_and_ledger_reports_and_it_is_audited(
    session: Session,
) -> None:
    print_style.choose(session, header_colour="red", report_theme="ledger", actor_id="admin",
                       now=NOW)  # fmt: skip

    style = print_style.current(session)

    assert (style.header_colour, style.report_theme) == ("red", "ledger")
    assert style.accent(FROM_SETTINGS) == print_style.COLOURS["red"]
    events = session.scalars(select(audit.AuditEvent.action)).all()
    assert "admin.print_style_changed" in events


def test_choosing_again_changes_the_one_setting(session: Session) -> None:
    print_style.choose(session, header_colour="red", report_theme="ledger", actor_id="a", now=NOW)

    print_style.choose(session, header_colour="black", report_theme="plain", actor_id="a", now=NOW)

    assert len(session.scalars(select(PrintStyle)).all()) == 1
    assert print_style.current(session) == print_style.Style("black", "plain")


@pytest.mark.parametrize(("colour", "theme"), [("pink", "classic"), ("red", "fancy"), ("", "")])
def test_a_choice_not_on_the_list_is_refused(session: Session, colour: str, theme: str) -> None:
    with pytest.raises(print_style.StyleError):
        print_style.choose(session, header_colour=colour, report_theme=theme, actor_id="a",
                           now=NOW)  # fmt: skip


@pytest.mark.parametrize("colour", sorted(print_style.COLOURS))
def test_every_header_colour_reads_on_white_paper(colour: str) -> None:
    """Invariant: each colour has a WCAG contrast of at least 4.5 against white."""
    assert contrast_with_white(print_style.COLOURS[colour]) >= 4.5
