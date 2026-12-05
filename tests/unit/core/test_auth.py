"""Sign-in rules without HTTP: hashing, PIN and password checks, lockout, audit, session key."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.helpers import BAD_PHRASE, GOOD_PHRASE, fast_hasher
from vshms import cli
from vshms.config import Settings
from vshms.core import accounts, audit, auth

T0 = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


@pytest.fixture
def hasher() -> PasswordHasher:
    return fast_hasher()


@pytest.fixture
def person(session: Session, hasher: PasswordHasher) -> accounts.User:
    accounts.seed_default_roles(session)
    user = accounts.create_user(
        session, username="priya", full_name="Priya Test", role_codes=["reception"]
    )
    auth.set_pin(session, hasher, user, "4821", now=T0)
    auth.set_password(session, hasher, user, GOOD_PHRASE, now=T0)
    session.commit()
    return user


def actions(session: Session) -> list[str]:
    events = session.scalars(select(audit.AuditEvent).order_by(audit.AuditEvent.seq))
    return [e.action for e in events]


def pin_of(session: Session, person: accounts.User) -> accounts.DevicePin:
    return accounts.device_pin(session, person.id)


def test_secrets_are_stored_only_as_argon2_hashes(session: Session, person: accounts.User) -> None:
    pin_hash = pin_of(session, person).pin_hash
    assert pin_hash.startswith("$argon2id$")
    assert person.password_hash.startswith("$argon2id$")
    assert "4821" not in pin_hash
    assert "correct horse" not in person.password_hash


@pytest.mark.parametrize("pin", ["123", "12345", "12a4", "", "١٢٣٤"])
def test_a_pin_is_exactly_four_ascii_digits(
    session: Session, hasher: PasswordHasher, person: accounts.User, pin: str
) -> None:
    with pytest.raises(auth.AuthError):
        auth.set_pin(session, hasher, person, pin, now=T0)


def test_a_short_password_is_refused(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    with pytest.raises(auth.AuthError, match="at least 8"):
        auth.set_password(session, hasher, person, "short", now=T0)


def test_the_right_pin_signs_in_and_is_audited(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    user = auth.sign_in_pin(session, hasher, user_id=person.id, pin="4821", now=T0)

    assert user.id == person.id
    assert actions(session)[-1] == "login.success"


def test_the_right_password_signs_in_with_any_case_of_the_username(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    user = auth.sign_in_password(session, hasher, username=" Priya ", password=GOOD_PHRASE, now=T0)

    assert user.id == person.id


def test_a_wrong_pin_counts_down_the_tries_left_and_is_audited(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    with pytest.raises(auth.SignInError) as error:
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)

    assert (error.value.reason, error.value.attempts_left) == ("wrong", 4)
    assert actions(session)[-1] == "login.failed"
    assert pin_of(session, person).failures == 1


def test_five_wrong_pins_lock_the_account_and_even_the_right_pin_is_then_refused(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    for _ in range(4):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)

    with pytest.raises(auth.SignInError) as fifth:
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)
    with pytest.raises(auth.SignInError) as right_pin:
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="4821", now=T0)

    assert fifth.value.reason == "locked"
    assert right_pin.value.reason == "locked"
    assert right_pin.value.locked_until == T0 + auth.LOCKOUT
    assert "login.locked" in actions(session)


def test_the_lock_lifts_after_the_lockout_time(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    for _ in range(5):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)

    later = T0 + auth.LOCKOUT + timedelta(seconds=1)
    user = auth.sign_in_pin(session, hasher, user_id=person.id, pin="4821", now=later)

    assert user.id == person.id
    assert pin_of(session, person).failures == 0 and pin_of(session, person).locked_until is None


def test_a_right_pin_resets_the_count_of_wrong_ones(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    for _ in range(4):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)
    auth.sign_in_pin(session, hasher, user_id=person.id, pin="4821", now=T0)

    with pytest.raises(auth.SignInError) as error:
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)

    assert error.value.attempts_left == 4


def test_wrong_passwords_use_the_same_lockout_budget_as_pins(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    for _ in range(3):
        with pytest.raises(auth.SignInError):
            auth.sign_in_password(session, hasher, username="priya", password=BAD_PHRASE, now=T0)
    for _ in range(2):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)

    assert pin_of(session, person).locked_until is not None


def test_an_unknown_or_inactive_user_is_refused_without_saying_which(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    person.active = False

    with pytest.raises(auth.SignInError) as inactive:
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="4821", now=T0)
    with pytest.raises(auth.SignInError) as unknown:
        auth.sign_in_password(session, hasher, username="nobody", password=BAD_PHRASE, now=T0)

    assert inactive.value.reason == unknown.value.reason == "unknown"


def test_a_user_with_no_pin_cannot_sign_in_with_an_empty_one(
    session: Session, hasher: PasswordHasher
) -> None:
    accounts.seed_default_roles(session)
    user = accounts.create_user(session, username="ravi", full_name="Ravi Test", role_codes=[])

    with pytest.raises(auth.SignInError):
        auth.sign_in_pin(session, hasher, user_id=user.id, pin="", now=T0)


def test_audit_events_never_hold_the_secret_or_the_typed_name(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    with pytest.raises(auth.SignInError):
        auth.sign_in_password(session, hasher, username="ghost", password=BAD_PHRASE, now=T0)
    with pytest.raises(auth.SignInError):
        auth.sign_in_pin(session, hasher, user_id=person.id, pin="9999", now=T0)

    dump = " ".join(
        f"{e.actor_id} {e.entity_id} {e.detail}" for e in session.scalars(select(audit.AuditEvent))
    )
    assert BAD_PHRASE not in dump and "ghost" not in dump and "9999" not in dump


def test_only_people_with_a_pin_are_offered_on_the_switch_screen(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    accounts.create_user(session, username="nopin", full_name="No Pin", role_codes=[])
    gone = accounts.create_user(session, username="gone", full_name="Gone Test", role_codes=[])
    auth.set_pin(session, hasher, gone, "7305", now=T0)
    gone.active = False
    session.commit()

    offered = auth.people_with_pin(session)

    assert [p.name for p in offered] == ["Priya Test"]
    assert offered[0].role_label == "Reception"


def test_the_session_key_is_made_once_kept_private_and_reused(tmp_path: Path) -> None:
    first = auth.load_session_secret(tmp_path / "data")
    second = auth.load_session_secret(tmp_path / "data")

    assert first == second and len(first) >= 32
    assert ((tmp_path / "data" / auth.SESSION_KEY_FILE).stat().st_mode & 0o077) == 0 or (
        __import__("os").name == "nt"
    )


def test_a_damaged_session_key_file_is_replaced(tmp_path: Path) -> None:
    (tmp_path).mkdir(exist_ok=True)
    (tmp_path / auth.SESSION_KEY_FILE).write_text("tiny")

    assert len(auth.load_session_secret(tmp_path)) >= 32


@given(st.text(min_size=0, max_size=12))
@settings(max_examples=25, deadline=None)
def test_only_the_exact_pin_ever_matches(guess: str) -> None:
    """Invariant: a PIN check passes for the stored PIN and for nothing else."""
    hasher = fast_hasher()
    stored = hasher.hash("4821")

    assert auth._matches(hasher, stored, guess) is (guess == "4821")


# ---- first-run setup from the console ---------------------------------------------------------


def test_create_admin_seeds_the_roles_and_makes_an_administrator(
    session: Session, hasher: PasswordHasher, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.create_admin(session, hasher, username="Owner", full_name="Owner Test", pin="4821")

    user = session.scalars(select(accounts.User)).one()
    assert code == 0 and user.username == "owner"
    assert accounts.role_codes_for(session, user.id) == ["admin"]
    assert "settings.modules" in accounts.permissions_for(session, user.id)
    assert "created" in capsys.readouterr().out


def test_create_admin_refuses_once_anyone_exists(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    code = cli.create_admin(session, hasher, username="second", full_name="Second Test", pin="4821")

    assert code == 1
    assert (
        session.scalars(select(accounts.User).where(accounts.User.username == "second")).first()
        is None
    )


@pytest.mark.parametrize("pin", ["12", "1234", "0000"])
def test_create_admin_refuses_a_bad_pin_and_leaves_nothing_behind(
    session: Session, hasher: PasswordHasher, pin: str
) -> None:
    code = cli.create_admin(session, hasher, username="owner", full_name="Owner", pin=pin)

    assert code == 1
    assert auth.has_users(session) is False


def test_set_pin_from_the_console_also_lifts_a_lockout(
    session: Session, hasher: PasswordHasher, person: accounts.User
) -> None:
    for _ in range(5):
        with pytest.raises(auth.SignInError):
            auth.sign_in_pin(session, hasher, user_id=person.id, pin="0000", now=T0)
    session.commit()

    code = cli.set_secret(session, hasher, username="priya", kind="pin", value="7305")

    assert code == 0
    assert auth.sign_in_pin(session, hasher, user_id=person.id, pin="7305", now=T0).id == person.id
    assert cli.set_secret(session, hasher, username="nobody", kind="pin", value="1111") == 1
    assert cli.set_secret(session, hasher, username="priya", kind="pin", value="12") == 1


def test_the_console_commands_run_end_to_end(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    from vshms.db import Base, make_engine

    engine = make_engine(settings)
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    answers = iter(["4821", "4821", "1234", "1234"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": next(answers))

    created = cli.main(["create-admin", "--username", "owner", "--name", "Owner Test"])
    pin_set = cli.main(["set-pin", "owner"])
    verified = cli.main(["audit", "verify"])

    assert (created, pin_set, verified) == (0, 1, 0)  # 1234 is refused as too easy to guess
    assert "created" in capsys.readouterr().out


def test_a_mismatched_confirmation_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["first entry here", "second entry here"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": next(answers))

    with pytest.raises(SystemExit, match="differ"):
        cli._ask("Choose: ")
