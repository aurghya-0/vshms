"""Hospital modules: which parts of VSHMS a hospital has turned on.

A pharmacy-only hospital turns off Reception and OPD and never sees those screens. The
registry below says what exists and what depends on what. A hospital's choices are stored in
``ModuleSetting`` (one row per module that has been changed; no row means the default, which
is on for every module that is built). Each change also adds a ``ModuleChange`` row so there is
a record of who switched what and when. Nothing here is a statutory value.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Mapped, Session, mapped_column

from vshms.core import audit
from vshms.core.append_only import append_only
from vshms.core.ids import fixed_id
from vshms.core.sync_base import SyncBase
from vshms.db import Base


class ModuleError(Exception):
    """A module change was refused. The message says why, in plain words."""


@dataclass(frozen=True)
class Module:
    code: str
    name: str
    summary: str
    landing: str  # where a user lands when this is the first module they have
    requires: tuple[str, ...] = ()
    available: bool = True  # False: reserved name, not built yet
    # Off until someone switches it on: a module that needs setting up first (IPD needs wards
    # and beds), so turning up in an existing install's menu would only confuse.
    on_by_default: bool = True


REGISTRY: tuple[Module, ...] = (
    Module(
        "opd", "Reception and OPD",
        "Patient registration, the OPD queue, OPD billing and their print layouts.", "/",
    ),
    Module(
        "pharmacy", "Pharmacy",
        "The pharmacy counter: sales, prescriptions for scheduled drugs, take-backs.",
        "/pharmacy", requires=("stock",),
    ),
    Module(
        "stock", "Stock and purchasing",
        "Stock overview, receiving goods, purchase orders and indents.", "/stock",
    ),
    Module(
        "ipd", "IPD and wards",
        "Admissions, the bed board, inpatient charges, deposits and bills. Set up the wards and "
        "beds first.", "/ipd", on_by_default=False,
    ),
    Module(
        "ipdbill", "IPD billing",
        "Inpatient bills from the tariff card: the room, the dates and the charges given, "
        "without wards or beds. Works with or without the OPD. Fill in Settings, Tariff card "
        "first.", "/ipd-bills/new", on_by_default=False,
    ),
    Module("lab", "Laboratory", "Test orders and results.", "/", available=False),
)  # fmt: skip
BY_CODE = {m.code: m for m in REGISTRY}
DEFAULT_ENABLED = frozenset(m.code for m in REGISTRY if m.available and m.on_by_default)


class ModuleSetting(SyncBase, Base):
    """The current choice for one module. Changed through ``set_enabled`` only."""

    __tablename__ = "core_module_setting"

    code: Mapped[str] = mapped_column(String(16), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    changed_by: Mapped[str] = mapped_column(String(36))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@append_only
class ModuleChange(SyncBase, Base):
    """One switch of a module on or off. Never edited or deleted."""

    __tablename__ = "core_module_change"

    code: Mapped[str] = mapped_column(String(16), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    actor_id: Mapped[str] = mapped_column(String(36))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def enabled_codes(session: Session) -> frozenset[str]:
    """Modules that are on. Before the tables exist (an unmigrated database) every built
    module counts as on, so an existing install behaves as it always did."""
    try:
        rows = session.execute(select(ModuleSetting.code, ModuleSetting.enabled)).all()
    except DBAPIError:
        session.rollback()
        return DEFAULT_ENABLED
    chosen = {code: enabled for code, enabled in rows}
    return frozenset(
        m.code for m in REGISTRY if m.available and chosen.get(m.code, m.on_by_default)
    )


@dataclass(frozen=True)
class Preset:
    """A whole set-up in one click (its words are on the Modules screen, for translation)."""

    code: str
    on: tuple[str, ...]
    off: tuple[str, ...] = ()  # anything not named is left as it is (IPD in "hospital")


PRESETS: tuple[Preset, ...] = (
    Preset("hospital", on=("opd", "pharmacy", "stock")),
    Preset("pharmacy", on=("pharmacy", "stock"), off=("opd", "ipd")),
)
PRESET_BY_CODE = {p.code: p for p in PRESETS}


def apply_preset(session: Session, *, code: str, actor_id: str, now: datetime) -> int:
    """Turn modules on and off to match a preset, in an order the dependencies allow (what is
    needed goes on first and off last). Returns how many modules changed."""
    preset = PRESET_BY_CODE.get(code)
    if preset is None:
        raise ModuleError("Unknown choice")
    turn_on = sorted(preset.on, key=lambda c: len(BY_CODE[c].requires))
    turn_off = sorted(preset.off, key=lambda c: sum(c in m.requires for m in REGISTRY))
    changed = 0
    for module in turn_on:
        changed += set_enabled(session, code=module, enabled=True, actor_id=actor_id, now=now)
    for module in turn_off:
        changed += set_enabled(session, code=module, enabled=False, actor_id=actor_id, now=now)
    return changed


def start_as(session: Session, *, edition: str, now: datetime) -> bool:
    """A new install's first choice of modules (``Settings.edition``). Applied only while nobody
    has chosen any module yet, so it never undoes the administrator's choices or another
    computer's (module choices sync). Returns True when it changed something."""
    if edition != "pharmacy":
        return False
    try:
        chosen = session.scalars(select(ModuleChange.id).limit(1)).first()
    except DBAPIError:
        session.rollback()
        return False  # no tables yet: the database is set up before the app starts
    if chosen is not None:
        return False
    return apply_preset(session, code="pharmacy", actor_id="system", now=now) > 0


def landing_path(enabled: frozenset[str]) -> str:
    for module in REGISTRY:
        if module.code in enabled:
            return module.landing
    return "/settings/modules"


def set_enabled(
    session: Session, *, code: str, enabled: bool, actor_id: str, now: datetime
) -> bool:
    """Turn a module on or off. Returns False when nothing changed."""
    module = BY_CODE.get(code)
    if module is None:
        raise ModuleError("Unknown module")
    if not module.available:
        raise ModuleError(f"{module.name} is not available yet")
    current = enabled_codes(session)
    if (code in current) == enabled:
        return False
    if enabled:
        missing = [BY_CODE[r].name for r in module.requires if r not in current]
        if missing:
            raise ModuleError(f"{module.name} needs {', '.join(missing)} turned on first")
    else:
        needing = [m.name for m in REGISTRY if code in m.requires and m.code in current]
        if needing:
            raise ModuleError(f"Turn off {', '.join(needing)} first: it needs {module.name}")
        if current == {code}:
            raise ModuleError("At least one module must stay on")
    setting = session.scalars(select(ModuleSetting).where(ModuleSetting.code == code)).first()
    if setting is None:
        same_everywhere = fixed_id(f"module_setting:{code}")
        session.add(ModuleSetting(id=same_everywhere, code=code, enabled=enabled,
                                  changed_by=actor_id, changed_at=now))  # fmt: skip
    else:
        setting.enabled, setting.changed_by, setting.changed_at = enabled, actor_id, now
    session.add(ModuleChange(code=code, enabled=enabled, actor_id=actor_id, occurred_at=now))
    audit.record(
        session, action="module.switched", now=now, actor_id=actor_id,
        entity_type="module", entity_id=code, detail={"enabled": enabled},
    )  # fmt: skip
    session.flush()
    return True
