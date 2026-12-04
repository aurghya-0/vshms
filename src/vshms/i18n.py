"""Translations (task B5).

Every user-visible string goes through ``_()`` in templates and ``t(request, ...)`` in Python.
The English text is the message id; Hindi, Bengali and Marathi live in
``locale/<code>/LC_MESSAGES/messages.po``. The ``.po`` files are read directly at start-up (no
compile step) into a plain dict kept on ``app.state.translations``. A string with no
translation shows in English, never blank.

Extract new strings and update the catalogues with the commands in ``babel.cfg``.
"""

from pathlib import Path

from babel.messages.pofile import read_po
from fastapi import Request

# Each language is named in its own script, so a person can find theirs.
LANGUAGES = {"en": "English", "hi": "हिन्दी", "bn": "বাংলা", "mr": "मराठी"}
DEFAULT_LANGUAGE = "en"
LOCALE_DIR = Path(__file__).resolve().parent / "locale"

Translations = dict[str, dict[str, str]]


def load_translations(locale_dir: Path = LOCALE_DIR) -> Translations:
    """Read each language's ``.po`` into ``{language: {english text: translated text}}``.
    Untranslated and "fuzzy" (machine-guessed, unreviewed) entries are left out."""
    tables: Translations = {code: {} for code in LANGUAGES}
    for code in LANGUAGES:
        po_file = locale_dir / code / "LC_MESSAGES" / "messages.po"
        if code == DEFAULT_LANGUAGE or not po_file.is_file():
            continue
        with po_file.open("rb") as handle:
            catalogue = read_po(handle, locale=code)
        tables[code] = {
            str(m.id): str(m.string)
            for m in catalogue
            if m.id and m.string and not m.fuzzy and isinstance(m.id, str)
        }
    return tables


def translate(tables: Translations, language: str, text: str) -> str:
    return tables.get(language, {}).get(text) or text


def request_language(request: Request) -> str:
    """The signed-in person's language, else the hospital default. Looked up once per request."""
    cached: str | None = getattr(request.state, "language", None)
    if cached is None:
        user = request.app.state.authenticate(request)
        cached = (
            user.language if user is not None else ""
        ) or request.app.state.settings.default_language
        if cached not in LANGUAGES:
            cached = DEFAULT_LANGUAGE
        request.state.language = cached
    return cached


def t(request: Request, text: str) -> str:
    """Translate ``text`` into this request's language (for messages built in Python)."""
    tables: Translations = getattr(request.app.state, "translations", {})
    return translate(tables, request_language(request), text)
