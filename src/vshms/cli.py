"""The ``vshms`` command: maintenance commands run from a terminal.

    uv run vshms audit verify     check the audit log's hash chain

Backup, restore and first-run setup commands are added by their own tasks.
"""

import argparse
import sys

from sqlalchemy.orm import Session

from vshms.config import get_settings
from vshms.core import audit
from vshms.db import make_engine, make_session_factory


def audit_verify(session: Session) -> int:
    result = audit.verify_chain(session)
    if result.ok:
        print(f"Audit log OK: {result.checked} events, chain intact.")
        return 0
    print(f"AUDIT LOG PROBLEM at event {result.bad_seq}: {result.reason}.", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vshms")
    commands = parser.add_subparsers(dest="command", required=True)
    audit_cmd = commands.add_parser("audit", help="audit log tools")
    audit_sub = audit_cmd.add_subparsers(dest="action", required=True)
    audit_sub.add_parser("verify", help="check the hash chain")
    args = parser.parse_args(argv)

    engine = make_engine(get_settings())
    try:
        with make_session_factory(engine)() as session:
            if (args.command, args.action) == ("audit", "verify"):
                return audit_verify(session)
    finally:
        engine.dispose()
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
