"""The computer's code is part of every bill and document number, which GST caps at 16
characters: letter + code + "/26-27/" + 5 digits leaves room for a code of 3 at most."""

from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from vshms.billing.models import Invoice
from vshms.config import Settings
from vshms.stock.numbers import MAX_LENGTH, document_number


def test_a_four_character_computer_code_is_refused_at_start() -> None:
    with pytest.raises(ValidationError, match="device_code"):
        Settings(device_code="MAIN")


@pytest.mark.parametrize("code", ["1", "M", "M12", "ABC"])
def test_every_allowed_computer_code_gives_numbers_within_the_limit(
    session: Session, code: str
) -> None:
    settings = Settings(device_code=code)

    number = document_number(session, Invoice.number, "H", settings.device_code, date(2027, 3, 31))

    assert len(number) <= MAX_LENGTH
    assert number == f"H{code}/26-27/00001"
