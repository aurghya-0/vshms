"""How the hospital's printouts look: the header colour on every printout (the hospital name and
the rule under the header) and the style of printed reports. One choice for the whole hospital,
synced to every computer. Until an administrator chooses, the colour in the settings file
(``hospital_accent``) is used."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from vshms.admin.models import PRINT_STYLE_ID, PrintStyle
from vshms.core import audit

# Dark enough to read on white paper (WCAG contrast 4.5 or more; checked in the tests) and to
# print as a solid dark grey on a black-and-white printer.
COLOURS = {
    "green": "#0b5d4b",
    "red": "#9b1c1c",
    "blue": "#1d4e89",
    "black": "#111111",
}
THEMES = ("classic", "ledger", "plain")


class StyleError(Exception):
    """A choice that is not on the list; the message says so in plain words."""


@dataclass(frozen=True)
class Style:
    header_colour: str  # a key of COLOURS, or "" for the settings file's colour
    report_theme: str

    def accent(self, fallback: str) -> str:
        """The #RRGGBB colour to print, ``fallback`` when none was chosen."""
        return COLOURS.get(self.header_colour, fallback)


def current(session: Session) -> Style:
    row = session.get(PrintStyle, PRINT_STYLE_ID)
    if row is None or row.deleted:
        return Style("", THEMES[0])
    theme = row.report_theme if row.report_theme in THEMES else THEMES[0]
    return Style(row.header_colour if row.header_colour in COLOURS else "", theme)


def choose(
    session: Session, *, header_colour: str, report_theme: str, actor_id: str, now: datetime
) -> Style:
    if header_colour not in COLOURS:
        raise StyleError("Choose green, red, blue or black for the header.")
    if report_theme not in THEMES:
        raise StyleError("Choose a style for printed reports.")
    row = session.get(PrintStyle, PRINT_STYLE_ID)
    if row is None:
        row = PrintStyle(id=PRINT_STYLE_ID)
        session.add(row)
    row.header_colour, row.report_theme, row.deleted = header_colour, report_theme, False
    session.flush()
    audit.record(
        session, action="admin.print_style_changed", now=now, actor_id=actor_id,
        entity_type="print_style", entity_id=row.id,
        detail={"header_colour": header_colour, "report_theme": report_theme},
    )  # fmt: skip
    return Style(header_colour, report_theme)
