"""The process the sync durability test kills mid-pull or mid-push (docs/SYNC.md, part 7).

The fake relay's state lives in files so it outlives the process: ``relay.json`` holds the
enrolled computer and, for a pull, the hospital's changes; pushes are appended to
``pushed.jsonl`` and flushed to disk before the relay answers, as the real relay commits to D1
before answering. Synthetic data only.
"""

import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import httpx

from tests.fake_relay import FakeDevice, FakeRelay
from vshms.config import Settings
from vshms.core.hlc import HybridClock
from vshms.db import make_engine, make_session_factory
from vshms.sync import device, inbox, push
from vshms.sync.relay import RelayClient


class FileRelay(FakeRelay):
    """A fake relay whose stored pushes survive the process being killed."""

    log: Path | None = None

    def push(self, me: FakeDevice, body: dict[str, Any]) -> httpx.Response:
        answer = super().push(me, body)
        if self.log is not None:
            with self.log.open("a", encoding="utf-8") as out:
                for change in body["changes"]:
                    out.write(json.dumps({"device": me.id, **change}) + "\n")
                out.flush()
                os.fsync(out.fileno())
        return answer


def load_relay(folder: Path) -> FileRelay:
    state = json.loads((folder / "relay.json").read_text(encoding="utf-8"))
    relay = FileRelay()
    relay.devices = [FakeDevice(**d) for d in state["devices"]]
    relay.changes = state.get("changes", [])
    relay.page = state.get("page", 1000)
    log = folder / "pushed.jsonl"
    if log.exists():  # what earlier, killed runs already stored
        seen = {(c["device"], c["outbox_seq"]) for c in relay.changes}
        for line in log.read_text(encoding="utf-8").splitlines():
            change = json.loads(line)
            if (change["device"], change["outbox_seq"]) not in seen:
                seen.add((change["device"], change["outbox_seq"]))
                relay.changes.append({**change, "seq": len(relay.changes) + 1})
    relay.log = log
    return relay


def save_relay(folder: Path, relay: FakeRelay, page: int = 1000) -> None:
    state = {"devices": [asdict(d) for d in relay.devices], "changes": relay.changes, "page": page}
    (folder / "relay.json").write_text(json.dumps(state), encoding="utf-8")


def session_factory(folder: Path):  # type: ignore[no-untyped-def]
    engine = make_engine(Settings(data_dir=folder / "data"))
    with make_session_factory(engine)() as session:
        enrolment = device.current(session)
        assert enrolment is not None
        code, site, token = enrolment.device_code, enrolment.site_code, enrolment.token
    clock = HybridClock(code)
    return make_session_factory(engine, site_id=site, device_id=code, clock=clock), clock, token


def main(folder: Path, mode: str, report: Connection) -> None:
    relay = load_relay(folder)
    factory, clock, token = session_factory(folder)
    client = RelayClient(relay.url, token=token, transport=relay.transport())
    push.BATCH = 10  # many small requests: more moments to be killed in
    report.send("ready")
    with factory() as session:
        now = datetime.now(UTC)
        if mode == "pull":
            inbox.pull_pending(session, client, clock, now)
        else:
            push.push_pending(session, client, clock, now)
    report.send("done")
