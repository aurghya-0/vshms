"""This computer's place in the hospital's cloud sync (docs/SYNC.md, part 3).

An online install (``VSHMS_CLOUD_URL`` set) is *enrolled* once: an administrator types the
hospital code and hospital password, the relay checks them, and gives this computer a device
token, its branch (site) code and a device code unique in the hospital. They are kept in
``sync_enrolment``, a local table that never syncs. From then on the relay's codes, not the
``.env`` ones, go into new UHIDs, document numbers and synced rows.

The token is as safe as the database file; protecting it with Windows DPAPI is a later step.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core import audit
from vshms.core.accounts import User
from vshms.db import Base
from vshms.sync.outbox import Outbox, syncable_tables
from vshms.sync.relay import RelayClient, RelayError

ROW_ID = 1  # one enrolment per computer
SITE_CODE = re.compile(r"^[A-Z0-9]{1,4}$")
DEVICE_CODE = re.compile(r"^[1-9][0-9]{0,2}$")


class Enrolment(Base):
    """The one row saying which hospital and branch this computer syncs with. Not synced."""

    __tablename__ = "sync_enrolment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    relay_url: Mapped[str] = mapped_column(String(300))
    hospital_code: Mapped[str] = mapped_column(String(16))
    hospital_name: Mapped[str] = mapped_column(String(200))
    site_code: Mapped[str] = mapped_column(String(4))
    site_name: Mapped[str] = mapped_column(String(200))
    device_code: Mapped[str] = mapped_column(String(4))
    device_id: Mapped[str] = mapped_column(String(36))
    label: Mapped[str] = mapped_column(String(60))
    token: Mapped[str] = mapped_column(String(100))
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pulled_seq: Mapped[int] = mapped_column(Integer, default=0)  # the relay's sequence seen
    # Set once every row already here was given an outbox entry (vshms.sync.push.backfill).
    backfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Since when sync has been failing, and why (the relay's code, or "offline"); for the status.
    offline_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(40), default="")
    # When a pull last reached the end of the hospital's changes: this computer is up to date.
    pulled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Put in this computer's OPD tokens after the doctor's letter: "" for the first computer of
    # its branch (A-07), its device code for the others (A2-07), so tokens never clash offline.
    opd_mark: Mapped[str] = mapped_column(String(4), default="")


def _restamp_site(session: Session, old: str, new: str) -> None:
    """Give this install's rows (and their unsent outbox copies) the branch code it joined.

    Rows keep the branch they were made at in ``site_id``; branch-only rows and branch screens
    go by it. Safe only here: an install may join with records only as the first computer of its
    branch and has never pushed, so no other computer holds a copy with the old code. Core
    statements on the connection: a maintenance relabel, not a change to sync, and the audit
    chain's hashes don't cover ``site_id``.
    """
    connection = session.connection()
    for table in syncable_tables():
        connection.execute(update(table).where(table.c.site_id == old).values(site_id=new))
    for entry in session.scalars(select(Outbox).where(Outbox.pushed_at.is_(None))):
        data = json.loads(entry.snapshot)
        if data.get("site_id") == old:
            data["site_id"] = new
            entry.snapshot = json.dumps(data, sort_keys=True, ensure_ascii=False,
                                        separators=(",", ":"))  # fmt: skip


def opd_mark(session: Session) -> str:
    """What this computer adds to its OPD tokens ("" on a solo install)."""
    found = current(session)
    return found.opd_mark if found is not None else ""


class ConnectError(Exception):
    """Enrolment was refused; ``code`` is the relay's reason or a local one."""

    def __init__(self, code: str, until: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.until = until


@dataclass(frozen=True)
class Site:
    code: str
    name: str


@dataclass(frozen=True)
class ChooseSite:
    """The password was right, and the hospital has several branches: ask which one."""

    sites: list[Site]


def current(session: Session) -> Enrolment | None:
    return session.get(Enrolment, ROW_ID)


def has_records(session: Session) -> bool:
    """This install has been used already (it has staff), so it joins with its own records."""
    return session.scalars(select(User.id).limit(1)).first() is not None


def connect(
    session: Session, client: RelayClient, *, hospital: str, password: str, label: str,
    site: str, current_device_code: str, now: datetime, current_site_code: str = "",
) -> Enrolment | ChooseSite:  # fmt: skip
    """Enrol this computer. Does not commit. An install joining with records of its own takes
    the branch code it joined (see ``_restamp_site``)."""
    if current(session) is not None:
        raise ConnectError("already_connected")
    if not hospital.strip() or not password or not label.strip():
        raise ConnectError("bad_request")
    has_data = has_records(session)
    try:
        answer = client.enrol(
            hospital=hospital.strip(), password=password, label=label.strip(), site=site.strip(),
            has_data=has_data, device_code=current_device_code if has_data else "",
        )  # fmt: skip
    except RelayError as error:
        raise ConnectError(error.code, str(error.detail.get("until", ""))) from error
    if "choose_site" in answer:
        return ChooseSite([Site(str(s["code"]), str(s["name"])) for s in answer["choose_site"]])
    site_code = str(answer["site"]["code"])
    device_code = str(answer["device_code"])
    if not SITE_CODE.match(site_code) or not DEVICE_CODE.match(device_code):
        raise ConnectError("relay_error")
    enrolment = Enrolment(
        id=ROW_ID, relay_url=client.base_url, hospital_code=str(answer["hospital"]["code"]),
        hospital_name=str(answer["hospital"]["name"]), site_code=site_code,
        site_name=str(answer["site"]["name"]), device_code=device_code,
        device_id=str(answer["device_id"]), label=label.strip(), token=str(answer["token"]),
        enrolled_at=now, last_contact_at=now, pulled_seq=0,
        opd_mark="" if answer.get("first_at_site") is True else device_code,
    )  # fmt: skip
    session.add(enrolment)
    audit.record(
        session, action="sync.enrolled", now=now, entity_type="device",
        entity_id=enrolment.device_id,
        detail={"hospital": enrolment.hospital_code, "site": site_code, "device": device_code,
                "had_records": has_data},
    )  # fmt: skip
    if has_data and current_site_code and current_site_code != site_code:
        session.flush()
        _restamp_site(session, current_site_code, site_code)
    return enrolment
