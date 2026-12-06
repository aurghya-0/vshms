"""First-start questions that write .env (synthetic hospital details only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from vshms import cli, envfile
from vshms.config import Settings

HOSPITAL = ["", 'Asha "Seva" Nursing Home', "12 Station Road, #3, Barasat", "033 0000 0000", "", "",
            "CE/0000/2026", ""]  # fmt: skip  # first: what it is used for (the default, hospital)
COMPUTER = ["", "", ""]  # keep the defaults: device 1, English, 10 minutes


def scripted(*answers: str) -> tuple[envfile.Ask, list[str]]:
    """An ``input`` that gives these answers in order, and the lines printed meanwhile."""
    queue: Iterator[str] = iter(answers)
    said: list[str] = []

    def ask(prompt: str) -> str:
        said.append(prompt)
        return next(queue)

    return ask, said


def load(path: Path) -> Settings:
    return Settings(_env_file=path)  # type: ignore[call-arg]


def test_the_answers_are_written_and_read_back_by_the_app(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    ask, said = scripted(*HOSPITAL, *COMPUTER, "n")

    code = envfile.setup_env(path, ask, said.append)

    settings = load(path)
    assert code == 0
    assert settings.hospital_name == 'Asha "Seva" Nursing Home'  # quotes survive
    assert settings.hospital_address == "12 Station Road, #3, Barasat"  # so does a #
    assert settings.hospital_registration == "CE/0000/2026"
    assert settings.device_code == "1" and settings.default_language == "en"
    assert settings.cloud_url == ""


def test_empty_answers_are_left_out_so_defaults_apply(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    ask, said = scripted(*[""] * 8, *COMPUTER, "")

    envfile.setup_env(path, ask, said.append)

    text = path.read_text(encoding="utf-8")
    assert "VSHMS_HOSPITAL_NAME" not in text and "VSHMS_HOSPITAL_GSTIN" not in text
    assert 'VSHMS_DEVICE_CODE="1"' in text


def test_a_bad_answer_is_explained_and_asked_again(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    ask, said = scripted(*HOSPITAL, "RECEPTION", "R2", "ta", "hi", "0", "15", "n")

    envfile.setup_env(path, ask, said.append)

    settings = load(path)
    assert (settings.device_code, settings.default_language, settings.idle_lock_minutes) == (
        "R2", "hi", 15)  # fmt: skip
    assert sum("Not accepted" in line for line in said) == 3
    assert any("1 to 4 letters or digits" in line for line in said)  # plain words, no pattern
    assert not any("pattern" in line for line in said)


def test_cloud_details_are_saved_only_when_asked_for(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    ask, said = scripted(*HOSPITAL, *COMPUTER, "y", "http://relay.example", "https://relay.example",
                         "KMH")  # fmt: skip

    envfile.setup_env(path, ask, said.append)

    settings = load(path)
    assert (settings.cloud_url, settings.hospital_code) == ("https://relay.example", "KMH")
    assert any("Not accepted" in line for line in said)  # plain http is refused


def test_a_setting_without_its_own_rule_explains_with_the_settings_message() -> None:
    assert "too light" in envfile.problem("hospital_accent", "#ffffff")
    assert envfile.problem("hospital_accent", "#0b5d4b") == ""


def test_an_existing_file_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text('VSHMS_HOSPITAL_NAME="Kept"\n', encoding="utf-8")
    ask, said = scripted()

    code = envfile.setup_env(path, ask, said.append)

    assert code == 0 and load(path).hospital_name == "Kept"
    assert not any(line.endswith(": ") for line in said)  # no question was asked


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_stopping_halfway_writes_nothing(tmp_path: Path, stop: type[BaseException]) -> None:
    path = tmp_path / ".env"
    answers = iter(["Asha Nursing Home"])

    def ask(_prompt: str) -> str:
        try:
            return next(answers)
        except StopIteration:
            raise stop from None

    code = envfile.setup_env(path, ask, lambda _line: None)

    assert code == 1 and not path.exists()


def test_the_command_writes_where_it_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.env"
    answers = iter([*HOSPITAL, *COMPUTER, "n"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = cli.main(["setup-env", "--path", str(path)])

    assert code == 0 and load(path).hospital_name == 'Asha "Seva" Nursing Home'


def test_screen_answers_are_tidied_checked_and_given_their_defaults() -> None:
    answers, problems = envfile.check_answers(
        {"hospital_name": "  Asha   Nursing Home ", "device_code": "", "idle_lock_minutes": ""},
        cloud=False,
    )

    assert problems == {}
    assert answers == {"edition": "hospital", "hospital_name": "Asha Nursing Home",
                       "device_code": "1", "default_language": "en",
                       "idle_lock_minutes": "10"}  # fmt: skip


def test_screen_answers_that_break_a_rule_say_why_in_plain_words() -> None:
    _, problems = envfile.check_answers(
        {"device_code": "KM-01", "idle_lock_minutes": "0", "default_language": "fr"}, cloud=False
    )

    assert set(problems) == {"device_code", "idle_lock_minutes", "default_language"}
    assert "1 to 4 letters or digits" in problems["device_code"]


def test_cloud_answers_count_only_when_cloud_is_chosen() -> None:
    posted = {"cloud_url": "http://not-https.example", "hospital_code": "KMH"}

    ignored, none = envfile.check_answers(posted, cloud=False)
    _, refused = envfile.check_answers(posted, cloud=True)

    assert none == {} and "cloud_url" not in ignored and "hospital_code" not in ignored
    assert set(refused) == {"cloud_url"}


def test_a_posted_form_cannot_set_anything_but_the_questions() -> None:
    answers, _ = envfile.check_answers(
        {"database_url": "postgresql://elsewhere", "data_dir": "C:/", "debug": "true"}, cloud=True
    )

    assert not {"database_url", "data_dir", "debug"} & set(answers)


def test_a_pharmacy_only_install_can_be_chosen_at_the_first_questions(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    ask, said = scripted("shop", "pharmacy", *HOSPITAL[1:], *COMPUTER, "n")

    envfile.setup_env(path, ask, said.append)

    assert load(path).edition == "pharmacy"
    assert any("type hospital or pharmacy" in line for line in said)
