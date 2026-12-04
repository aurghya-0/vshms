"""The process the durability test kills: it inserts records forever, each with its outbox entry
and audit event, and tells the test over a pipe which batches were acknowledged as committed.

Synthetic data only.
"""

from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path

from vshms.config import Settings
from vshms.core import accounts, audit
from vshms.db import make_engine, make_session_factory

BATCH = 3  # users per transaction: all of them, or none, must survive a kill


def main(data_dir: Path, device: str, report: Connection) -> None:
    settings = Settings(data_dir=data_dir, device_code=device)
    engine = make_engine(settings)
    factory = make_session_factory(engine, device_id=device)
    report.send("ready")
    batch = 0
    while True:
        batch += 1
        with factory() as session:
            for i in range(BATCH):
                name = f"{device}-{batch}-{i}"
                user = accounts.User(username=name, full_name=f"Test {name}")
                session.add(user)
                session.flush()
                audit.record(
                    session, action="user.created", now=datetime.now(UTC), entity_type="user",
                    entity_id=user.id, detail={"name": name},
                )  # fmt: skip
            session.commit()
        report.send(f"{device}-{batch}")  # the commit above has returned: it must survive
