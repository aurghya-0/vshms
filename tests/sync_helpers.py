"""Simulated computers of one hospital, each with its own SQLite database, syncing through the
fake relay (docs/SYNC.md, parts 6 and 7). Synthetic data only."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from tests.fake_relay import HOSPITAL_PHRASE, FakeRelay
from vshms.config import Settings
from vshms.core.hlc import HybridClock, system_wall_ms
from vshms.db import Base, make_engine, make_session_factory
from vshms.sync import device, inbox, push
from vshms.sync.relay import RelayClient

T0 = datetime(2026, 12, 5, 11, 0, tzinfo=UTC)


@dataclass
class Computer:
    name: str
    factory: sessionmaker[Session]
    clock: HybridClock
    client: RelayClient
    relay: FakeRelay
    engine: Engine

    def session(self) -> Session:
        return self.factory()

    def push(self, now: datetime = T0) -> push.Pushed:
        with self.session() as session:
            return push.push_pending(session, self.client, self.clock, now)

    def pull(self, now: datetime = T0) -> inbox.Pulled:
        with self.session() as session:
            return inbox.pull_pending(session, self.client, self.clock, now)

    def sync(self, now: datetime = T0) -> inbox.Pulled:
        self.push(now)
        return self.pull(now)


def computer(tmp_path: Path, relay: FakeRelay, name: str, site: str = "", *,
             wall: list[int] | None = None) -> Computer:  # fmt: skip
    """A connected computer. ``wall`` (milliseconds, a one-item list the test may change) is its
    own clock, so tests control time and skew."""
    engine = make_engine(Settings(data_dir=tmp_path / name, debug=True))
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as session:
        enrolment = device.connect(session, RelayClient(relay.url, transport=relay.transport()),
                                   hospital="TST", password=HOSPITAL_PHRASE, label=f"Test {name}",
                                   site=site, current_device_code="1", now=T0)  # fmt: skip
        assert isinstance(enrolment, device.Enrolment)
        session.commit()
        token, code, site_code = enrolment.token, enrolment.device_code, enrolment.site_code
    clock = HybridClock(code, (lambda: wall[0]) if wall is not None else system_wall_ms)
    factory = make_session_factory(engine, site_id=site_code, device_id=code, clock=clock)
    client = RelayClient(relay.url, token=token, transport=relay.transport())
    return Computer(name, factory, clock, client, relay, engine)
