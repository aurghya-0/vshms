"""Application settings, read from environment variables prefixed with ``VSHMS_``."""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from vshms.colors import contrast_with_white


class Mode(StrEnum):
    """How this install runs (see PLAN.md §5.1)."""

    SOLO = "solo"  # single device, no network
    HUB = "hub"  # serves other devices on the LAN
    RELAY = "relay"  # cloud relay on PostgreSQL


class Edition(StrEnum):
    """What a new install starts as (see ``Settings.edition``)."""

    HOSPITAL = "hospital"  # every module
    PHARMACY = "pharmacy"  # the pharmacy counter and stock only


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VSHMS_", env_file=".env", extra="ignore")

    mode: Mode = Mode.SOLO
    # "pharmacy" starts a new install with only the pharmacy counter and stock turned on. It is
    # applied once, to a database whose modules nobody has chosen yet; after that the
    # administrator changes them under Settings > Modules. A workflow choice, not a legal value.
    edition: Edition = Edition.HOSPITAL
    debug: bool = False
    data_dir: Path = Path.home() / ".vshms"
    # Leave empty to use an SQLite file inside data_dir.
    database_url: str = ""
    # Encrypts the SQLite file with SQLCipher when set: 64 hex characters (a 256-bit key).
    # Needs the "encrypted" extra (``uv sync --extra encrypted``). Where the key is kept on a
    # real install is still open: see docs/adr/0005-sqlcipher-spike.md.
    database_key: str = Field(default="", pattern=r"^([0-9a-fA-F]{64})?$")
    # Shown in the app header. Set VSHMS_HOSPITAL_NAME; a real settings screen arrives later.
    hospital_name: str = ""  # left off the paper when empty; the screens show "Your hospital"
    # Printed on bills, receipts and cards. Anything left empty is left off the paper.
    hospital_address: str = ""
    hospital_phone: str = ""
    hospital_emergency_phone: str = ""
    hospital_email: str = ""
    hospital_registration: str = ""  # Clinical Establishment registration number
    hospital_gstin: str = ""
    hospital_tax_note: str = ""  # GST wording, as confirmed by the hospital's CA
    # GST on inpatient room rent (docs/IPD.md). Healthcare services are exempt, except a room
    # (not ICU, CCU, ICCU or NICU) charged at more than this per patient per day, which is taxed
    # at the rate below without input tax credit. Source: CBIC Notification No. 04/2022-Central
    # Tax (Rate), 13-07-2022, amending entry 3 of Notification 12/2017. The rate is the total
    # (CGST + SGST) in basis points. TODO(compliance): verify both values and whether nursing
    # charges billed per day count as room rent, with the hospital's CA.
    ipd_room_gst_threshold_paise: int = Field(default=500_000, ge=0)
    ipd_room_gst_rate_bp: int = Field(default=500, ge=0, le=2800)
    # Hospital accent on printouts. Strictly a #RRGGBB colour: it goes into a stylesheet.
    hospital_accent: str = Field(default="#0b5d4b", pattern=r"^#[0-9a-fA-F]{6}$")
    # Names this hospital in synced data (up to 16 letters/digits); empty until sites are paired.
    site_code: str = Field(default="", pattern=r"^[A-Za-z0-9]{0,16}$")
    # This computer's code: letters and digits, up to 3. It is part of every bill and document
    # number, which GST caps at 16 characters (CGST Rules 2017, rule 46(b)): "H" + code +
    # "/26-27/" + 5 digits leaves room for 3. Set as VSHMS_DEVICE_CODE in .env.
    device_code: str = Field(default="1", pattern=r"^[A-Za-z0-9]{1,3}$")
    # Online sync (docs/SYNC.md). The relay's address switches an install to online mode (see
    # ``online``). Empty means a fully offline install that signs in with PINs only (ADR 0007).
    # HTTPS only, except the relay run on this computer for development (``npm run dev``).
    cloud_url: str = Field(
        default="",
        pattern=r"^(https://[^\s]+|http://(127\.0\.0\.1|localhost)(:[0-9]+)?(/[^\s]*)?)?$",
    )
    hospital_code: str = Field(default="", pattern=r"^[A-Za-z0-9]{0,16}$")
    # Minutes without a click before the screen locks and the PIN is asked for again. A workflow
    # default for a shared reception computer, not a legal value; hospitals may change it.
    idle_lock_minutes: int = Field(default=10, ge=1, le=480)
    # How many automatic snapshots to keep: the newest of each of the last N hours / N days
    # (docs/TASKS.md A5). Workflow defaults, not legal retention periods.
    backup_hourly_keep: int = Field(default=24, ge=1)
    backup_daily_keep: int = Field(default=30, ge=1)
    # Language of the screens before anyone has chosen their own ("en", "hi", "bn" or "mr").
    default_language: str = Field(default="en", pattern=r"^(en|hi|bn|mr)$")
    host: str = "127.0.0.1"
    port: int = 8710

    @field_validator("hospital_accent")
    @classmethod
    def accent_must_be_readable_on_white(cls, value: str) -> str:
        if contrast_with_white(value) < 4.5:
            raise ValueError(
                "hospital_accent is too light to read on paper (contrast with white is below "
                "4.5:1). Choose a darker colour, for example #0b5d4b."
            )
        return value

    @property
    def online(self) -> bool:
        """Syncs through the cloud relay. Offline installs behave exactly as before sync."""
        return bool(self.cloud_url)

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.data_dir / 'vshms.db'}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
