"""First-start questions that write the ``.env`` file (``uv run vshms setup-env``).

The run scripts call this when there is no ``.env`` yet; the app asks the same questions on its
first-start screen (``vshms.ui.first_start``) when it starts without one. Every answer is checked
with the same rules the app uses when it reads its settings, so a typo is caught here, not at
start-up. Pressing
Enter keeps the default (or leaves an optional line out). The file is written only once every
question is answered, and an existing ``.env`` is never overwritten.

Legal and tax values (GST thresholds, the tax note) are not asked: they stay at their reviewed
defaults until the hospital's CA confirms them (see config.py).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from vshms.config import Settings

Ask = Callable[[str], str]
Say = Callable[[str], None]


@dataclass(frozen=True)
class Question:
    key: str  # the Settings field; written as VSHMS_<KEY>
    prompt: str
    default: str = ""  # shown in brackets; Enter keeps it
    hint: str = ""
    rule: str = ""  # said when an answer is refused; the setting's own message if empty


HOSPITAL = [
    Question(
        "edition",
        "What VSHMS is used for here (hospital or pharmacy)",
        default="hospital",
        hint="hospital: every part. pharmacy: the pharmacy counter and stock only. The "
        "administrator can change this later under Modules.",
        rule="type hospital or pharmacy",
    ),
    Question("hospital_name", "Hospital name", hint="Printed on bills, receipts and cards."),
    Question("hospital_address", "Address"),
    Question("hospital_phone", "Phone"),
    Question("hospital_emergency_phone", "Emergency phone"),
    Question("hospital_email", "Email"),
    Question("hospital_registration", "Clinical Establishment registration number"),
    Question("hospital_gstin", "GSTIN", hint="Leave empty if the hospital is not registered."),
]
COMPUTER = [
    Question(
        "device_code",
        "Code for this computer",
        default="1",
        hint="1 to 3 letters or digits, different on every computer. It is part of every "
        "bill and UHID number made here, so do not change it later.",
        rule="use 1 to 3 letters or digits, with no spaces or dashes",
    ),
    Question(
        "default_language",
        "Screen language (en, hi, bn or mr)",
        default="en",
        hint="en English, hi हिन्दी, bn বাংলা, mr मराठी. Each person can change their own.",
        rule="type en, hi, bn or mr",
    ),
    Question(
        "idle_lock_minutes",
        "Minutes without a click before the screen locks",
        default="10",
        rule="type a whole number of minutes from 1 to 480",
    ),
]
CLOUD = [
    Question(
        "cloud_url",
        "Cloud relay address (https://...)",
        hint="Given by your VSHMS provider.",
        rule="the address must start with https:// and have no spaces",
    ),
    Question(
        "hospital_code",
        "Hospital code",
        hint="Given by your VSHMS provider.",
        rule="use up to 16 letters or digits, with no spaces",
    ),
]


def problem(key: str, value: str) -> str:
    """Why ``value`` is not acceptable for the setting ``key``, or "" if it is."""
    try:
        Settings.model_validate({key: value})
    except ValidationError as error:
        return str(error.errors()[0]["msg"]).removeprefix("Value error, ")
    return ""


def check_answers(
    values: Mapping[str, str], *, cloud: bool
) -> tuple[dict[str, str], dict[str, str]]:
    """Answers typed on the first-start screen, checked like the terminal questions.

    Only the questions' own settings are read, so a posted form can never set anything else
    (the database address, say). Spaces are tidied; an empty answer takes the question's default
    or is left out. The cloud answers count only when ``cloud`` is ticked. Returns the answers to
    write and, for any that are refused, the reason in plain words, keyed by setting."""
    wanted = [*HOSPITAL, *COMPUTER, *(CLOUD if cloud else [])]
    answers: dict[str, str] = {}
    problems: dict[str, str] = {}
    for question in wanted:
        answer = " ".join(str(values.get(question.key, "")).split()) or question.default
        why = problem(question.key, answer) if answer else ""
        if why:
            problems[question.key] = question.rule or why
        elif answer:
            answers[question.key] = answer
    return answers, problems


def _ask_one(question: Question, ask: Ask, say: Say) -> str:
    if question.hint:
        say(f"  {question.hint}")
    shown = f" [{question.default}]" if question.default else ""
    while True:
        answer = " ".join(ask(f"{question.prompt}{shown}: ").split()) or question.default
        why = problem(question.key, answer) if answer else ""
        if not why:
            return answer
        say(f"  Not accepted: {question.rule or why}. Try again.")


def _yes(answer: str) -> bool:
    return answer.strip().lower() in {"y", "yes"}


def interview(ask: Ask, say: Say) -> dict[str, str]:
    """Ask every question; returns the answers that were given (empty ones left out)."""
    answers: dict[str, str] = {}
    say("About the hospital (press Enter to leave a line empty):")
    for question in HOSPITAL:
        answers[question.key] = _ask_one(question, ask, say)
    say("")
    say("About this computer (press Enter to keep the value in brackets):")
    for question in COMPUTER:
        answers[question.key] = _ask_one(question, ask, say)
    say("")
    say("Online sync through the VSHMS cloud is not available yet. If your provider has given")
    say("you an address and a hospital code, they can be saved now for when it is.")
    if _yes(ask("Save cloud details? [y/N]: ")):
        for question in CLOUD:
            answers[question.key] = _ask_one(question, ask, say)
    return {key: value for key, value in answers.items() if value}


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(answers: dict[str, str]) -> str:
    lines = [
        "# VSHMS settings for this computer, from the first-start questions.",
        "# Edit with a text editor and restart the app. Every setting is described in",
        "# src/vshms/config.py. Never share this file or commit it to git.",
        "",
    ]
    lines += [f"VSHMS_{key.upper()}={_quoted(value)}" for key, value in answers.items()]
    return "\n".join(lines) + "\n"


def write_new(path: Path, text: str) -> None:
    """Create ``path`` with ``text``. Raises ``FileExistsError`` rather than replace a file."""
    with path.open("x", encoding="utf-8") as handle:
        handle.write(text)


def setup_env(path: Path, ask: Ask | None = None, say: Say | None = None) -> int:
    """The ``setup-env`` command. Returns the process exit code. ``ask`` and ``say`` default to
    ``input`` and ``print``, looked up when called."""
    ask = ask or input
    say = say or print
    if path.exists():
        say(f"{path} already exists; nothing changed. Edit it with a text editor instead.")
        return 0
    say("No settings file yet. A few questions to set up this computer.")
    say("")
    try:
        answers = interview(ask, say)
    except (EOFError, KeyboardInterrupt):
        say("")
        say("Stopped. No settings file was written; you will be asked again next time.")
        return 1
    try:
        write_new(path, render(answers))
    except FileExistsError:
        say(f"{path} appeared while the questions were being asked; it was left as it is.")
        return 1
    say("")
    say(f"Saved {path}. To change anything later, edit it and restart VSHMS.")
    return 0
