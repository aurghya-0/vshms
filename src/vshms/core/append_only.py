"""Guard for append-only tables (CLAUDE.md rule 2): a flush that updates or deletes one fails.

Clinical and financial records are corrected by adding an amending row, never by editing. The
guard is installed on the ``Session`` class once, for the models registered with
``append_only``; it covers ORM changes, which is the only way services write.
"""

from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

_protected: set[type[Any]] = set()


class AppendOnlyError(Exception):
    """Raised when code tries to change or delete a row that may only ever be added."""


def append_only[T](model: type[T]) -> type[T]:
    """Class decorator: rows of ``model`` can be inserted but never updated or deleted."""
    _protected.add(model)
    return model


def is_append_only(obj: object) -> bool:
    return type(obj) in _protected


def is_append_only_model(model: type[Any]) -> bool:
    return model in _protected


@event.listens_for(Session, "before_flush")
def _reject_changes(session: Session, _context: Any, _instances: Any) -> None:
    for obj in session.dirty:
        if type(obj) in _protected and session.is_modified(obj):
            raise AppendOnlyError(f"{type(obj).__name__} rows are append-only: add a correction")
    for obj in session.deleted:
        if type(obj) in _protected:
            raise AppendOnlyError(f"{type(obj).__name__} rows are append-only: add a correction")
