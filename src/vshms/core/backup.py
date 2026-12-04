"""Backup and restore of the SQLite database (PLAN.md section 8, task A5).

A snapshot is taken with SQLite's online backup API, so it is consistent while the app keeps
running in WAL mode. Each snapshot is a file ``vshms-YYYYMMDD-HHMMSS.db`` (UTC) beside a
manifest ``<file>.manifest.json`` holding its SHA-256, size and creation time. A snapshot is
trusted only when the manifest agrees with the file **and** SQLite's own ``integrity_check``
passes on it.

Restoring replaces the live database. It verifies the snapshot first, refuses while the app has
the database open, and keeps the old database (and its WAL files) aside rather than deleting it.

Nothing here encrypts yet: the database is plain SQLite until the SQLCipher spike (C2) decides
how backups are protected.
"""

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from vshms.core.clock import INDIA
from vshms.db import raw_connect, sqlite_driver

MANIFEST_SUFFIX = ".manifest.json"
PARTIAL_SUFFIX = ".partial"
_NAME = re.compile(r"vshms-(\d{8}-\d{6})(?:-\d+)?\.db")


class BackupError(Exception):
    """A backup or restore could not be done safely; the message says why in plain words."""


@dataclass(frozen=True)
class Snapshot:
    path: Path
    sha256: str
    size_bytes: int
    created_at: datetime


def sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise BackupError(
            "Only the SQLite database is backed up here. The cloud relay (PostgreSQL) is "
            "backed up with the PostgreSQL tools."
        )
    return Path(url.database)


def manifest_path(snapshot: Path) -> Path:
    return snapshot.with_name(snapshot.name + MANIFEST_SUFFIX)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _flush_to_disk(path: Path) -> None:
    with path.open("r+b") as handle:  # Windows refuses fsync on a read-only handle
        os.fsync(handle.fileno())


def _integrity_problem(path: Path, key: str = "") -> str:
    """An empty string when SQLite finds the file healthy, otherwise what it found."""
    try:
        connection = raw_connect(f"file:{path.as_posix()}?mode=ro&immutable=1", key, uri=True)
        try:
            rows = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        finally:
            connection.close()
    except sqlite_driver(key).DatabaseError as error:
        return f"it is not a readable database ({error})"
    return "" if rows == ["ok"] else "SQLite found damage: " + "; ".join(rows[:3])


def create_snapshot(db_path: Path, dest_dir: Path, *, now: datetime, key: str = "") -> Snapshot:
    """Copy the database into ``dest_dir`` with a manifest. Safe while the app is running."""
    if not db_path.exists():
        raise BackupError(f"There is no database at {db_path} to back up.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    for leftover in dest_dir.glob(f"*{PARTIAL_SUFFIX}"):  # from an interrupted earlier run
        leftover.unlink(missing_ok=True)
    stamp = now.astimezone(UTC).strftime("%Y%m%d-%H%M%S")
    final = dest_dir / f"vshms-{stamp}.db"
    extra = 1
    while final.exists():
        extra += 1
        final = dest_dir / f"vshms-{stamp}-{extra}.db"
    partial = final.with_name(final.name + PARTIAL_SUFFIX)

    source = raw_connect(str(db_path), key, timeout=30)
    target = raw_connect(str(partial), key)
    try:
        source.backup(target)
    except sqlite_driver(key).Error as error:
        raise BackupError(f"The backup could not be taken: {error}") from error
    finally:
        target.close()
        source.close()
    problem = _integrity_problem(partial, key)
    if problem:
        partial.unlink(missing_ok=True)
        raise BackupError(f"The copy was not healthy ({problem}), so it was discarded.")
    _flush_to_disk(partial)
    snapshot = Snapshot(final, _sha256(partial), partial.stat().st_size, now.astimezone(UTC))
    manifest = {
        "file": final.name,
        "sha256": snapshot.sha256,
        "size_bytes": snapshot.size_bytes,
        "created_at": snapshot.created_at.isoformat(),
    }
    manifest_tmp = manifest_path(final).with_name(manifest_path(final).name + PARTIAL_SUFFIX)
    manifest_tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    _flush_to_disk(manifest_tmp)
    os.replace(partial, final)
    os.replace(manifest_tmp, manifest_path(final))
    return snapshot


def verify_snapshot(path: Path, *, key: str = "") -> Snapshot:
    """Check a snapshot against its manifest and with SQLite's integrity check."""
    if not path.is_file():
        raise BackupError(f"There is no backup file at {path}.")
    manifest_file = manifest_path(path)
    if not manifest_file.is_file():
        raise BackupError("This backup has no manifest next to it, so it cannot be trusted.")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        expected, size = str(manifest["sha256"]), int(manifest["size_bytes"])
        created = datetime.fromisoformat(manifest["created_at"])
    except (ValueError, KeyError, TypeError) as error:
        raise BackupError("The backup's manifest is damaged, so it cannot be trusted.") from error
    if path.stat().st_size != size or _sha256(path) != expected:
        raise BackupError(
            "This backup file has changed since it was made (its checksum does not match). "
            "It may be damaged. Try another backup."
        )
    problem = _integrity_problem(path, key)
    if problem:
        raise BackupError(f"This backup is damaged: {problem}.")
    return Snapshot(path, expected, size, created)


def _taken_at(path: Path) -> datetime | None:
    match = _NAME.fullmatch(path.name)
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=UTC)


def list_snapshots(directory: Path) -> list[Path]:
    """Snapshot files in ``directory``, newest first (by the time in their name)."""
    found = [p for p in directory.glob("vshms-*.db") if _taken_at(p) is not None]
    return sorted(found, key=lambda p: p.name, reverse=True)


def latest_snapshot_time(directory: Path) -> datetime | None:
    """When the newest snapshot in ``directory`` was taken, or ``None`` if there is none."""
    newest = list_snapshots(directory)
    return _taken_at(newest[0]) if newest else None


def rotate(directory: Path, *, hourly: int = 24, daily: int = 30) -> list[Path]:
    """Keep the newest snapshot of each of the last ``hourly`` hours and ``daily`` days (hospital
    time) that have one, and delete the rest. Returns the files removed."""
    keep: set[Path] = set()
    for width, limit in (("%Y%m%d%H", hourly), ("%Y%m%d", daily)):
        seen: set[str] = set()
        for path in list_snapshots(directory):  # newest first
            taken = _taken_at(path)
            bucket = taken.astimezone(INDIA).strftime(width) if taken else ""
            if bucket and bucket not in seen and len(seen) < limit:
                seen.add(bucket)
                keep.add(path)
    removed = []
    for path in list_snapshots(directory):
        if path not in keep:
            path.unlink(missing_ok=True)
            manifest_path(path).unlink(missing_ok=True)
            removed.append(path)
    return removed


def _sidecars(db_path: Path) -> list[Path]:
    return [db_path.with_name(db_path.name + suffix) for suffix in ("-wal", "-shm")]


def restore(snapshot_path: Path, db_path: Path, *, now: datetime, key: str = "") -> Path | None:
    """Replace the live database with a verified snapshot. Returns where the old database was
    kept (``None`` if there was none). Nothing is replaced unless every check passes."""
    snapshot = verify_snapshot(snapshot_path, key=key)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        lock = raw_connect(str(db_path), key, timeout=0.2)
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite_driver(key).OperationalError as error:
            raise BackupError(
                "VSHMS is using the database right now. Close the app, then restore."
            ) from error
        finally:
            lock.close()

    incoming = db_path.with_name(db_path.name + ".restoring")
    shutil.copyfile(snapshot.path, incoming)
    _flush_to_disk(incoming)
    if _sha256(incoming) != snapshot.sha256:
        incoming.unlink(missing_ok=True)
        raise BackupError("The copy did not match the backup (the disk may be failing).")

    kept = db_path.with_name(f"{db_path.name}.before-restore-{now:%Y%m%d-%H%M%S}")
    aside: Path | None = None
    if db_path.exists():
        try:
            os.replace(db_path, kept)
        except OSError as error:
            incoming.unlink(missing_ok=True)
            raise BackupError(
                "The current database could not be moved aside. Close VSHMS and try again."
            ) from error
        aside = kept
    for sidecar in _sidecars(db_path):  # a stale WAL must never be applied to the new file
        if sidecar.exists():
            os.replace(sidecar, kept.with_name(kept.name + sidecar.name[len(db_path.name) :]))
    os.replace(incoming, db_path)
    problem = _integrity_problem(db_path, key)
    if problem:  # cannot happen after the checks above; undo rather than leave a bad database
        db_path.unlink(missing_ok=True)
        if aside is not None:
            os.replace(aside, db_path)
        raise BackupError(f"The restored database failed its final check ({problem}).")
    return aside
