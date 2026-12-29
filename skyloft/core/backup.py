"""Backup engine: consistent snapshots of the instance state, verify and restore.

A snapshot is one ``.tar.gz`` holding ``manifest.json`` and a copy of ``state/``:

- every SQLite database (core and modules) is copied with SQLite's online backup API, so
  the copy is consistent even while the core writes (WAL mode); ``-wal``/``-shm`` files
  are never archived;
- every other file of ``state/`` is copied as-is, except ``state/cache/`` (it can be rebuilt);
- the manifest records the schema version of each database and the sha256 of each file.

The master key (``state/secrets.key``) is **excluded by default**: an archive that holds
both the ciphertexts and their key gives away every secret to whoever reads it. Keep the
key apart (password manager), or pass ``include_key=True`` for a destination that is
itself encrypted. Without the key, a restored instance keeps its secrets unreadable.

Restore verifies the archive first, refuses a schema newer than this code knows, unpacks
next to the target and swaps directories, keeping the previous state as
``<state>.pre-restore-<time>``. Destinations (USB, restic, S3) are modules providing
``backup.target``; this engine only produces, verifies and restores archives.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from skyloft import __version__
from skyloft.core.db import CORE_MIGRATIONS, MODULE_DB, MODULE_MIGRATIONS, connect, load_migrations
from skyloft.core.errors import SkyloftError

FORMAT = 1
MANIFEST = "manifest.json"
PREFIX = "state"
KEY_FILE = "secrets.key"
CACHE_DIR = "cache"
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")
LAST_SNAPSHOT = "backup.last_snapshot"
LAST_RESTORE_TEST = "backup.last_restore_test"
RESTORE_TEST_PERIOD = timedelta(days=30)
AUTOMATIC = "automatic"  # the reason written in the daily snapshots; only these are pruned daily


class BackupError(SkyloftError):
    def __init__(self, path: str, message: str, hint: str | None = None) -> None:
        lines = [f"{path}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


@dataclass(frozen=True, slots=True)
class Snapshot:
    path: Path
    id: str
    created_at: str
    schemas: dict[str, int]
    files: int
    key_included: bool


def _now() -> datetime:
    return datetime.now(UTC)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_db(path: Path) -> bool:
    return path.name == "core.db" or path.name == MODULE_DB


def _schema_version(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0] or 0)
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def _schema_label(relative: Path) -> str:
    # state/core.db -> core ; state/modules/<id>/data.db -> modules/<id>
    return "core" if relative.name == "core.db" else str(relative.parent).replace(os.sep, "/")


# -- metadata in the core database -----------------------------------------


def meta_set(state_root: Path, key: str, value: str) -> None:
    conn = connect(state_root / "core.db")
    try:
        conn.execute(
            "INSERT INTO instance_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    finally:
        conn.close()


def meta_get(state_root: Path, key: str) -> str | None:
    conn = connect(state_root / "core.db")
    try:
        row = conn.execute("SELECT value FROM instance_meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None
    finally:
        conn.close()


def last_snapshot(state_root: Path) -> str | None:
    return meta_get(state_root, LAST_SNAPSHOT)


def last_restore_test(state_root: Path) -> str | None:
    return meta_get(state_root, LAST_RESTORE_TEST)


def restore_test_due(
    state_root: Path, period: timedelta = RESTORE_TEST_PERIOD, now: datetime | None = None
) -> bool:
    """True when the last restore test, or the instance if none was made, is older than ``period``."""
    last = last_restore_test(state_root) or _born(state_root)
    return datetime.fromisoformat(last) + period < (now or _now())


def _born(state_root: Path) -> str:
    conn = connect(state_root / "core.db")
    try:
        return conn.execute("SELECT MIN(applied_at) FROM schema_migrations").fetchone()[0]
    finally:
        conn.close()


# -- snapshot ---------------------------------------------------------------


def snapshot(
    state_root: Path, dest_dir: Path, *, include_key: bool = False, reason: str | None = None
) -> Snapshot:
    """Write a consistent archive of ``state_root`` into ``dest_dir``.

    ``reason`` is recorded in the archive manifest (e.g. ``pre-upgrade 0010→0011``).
    """
    if not state_root.is_dir():
        raise BackupError(str(state_root), "state directory does not exist", "start the core once")
    if dest_dir.resolve().is_relative_to(state_root.resolve()):
        raise BackupError(
            str(dest_dir),
            "destination is inside the state directory",
            "write snapshots outside state/, e.g. backups/",
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    created = _now()
    snap_id = created.strftime("%Y%m%dT%H%M%S%fZ")
    final = dest_dir / f"skyloft-{snap_id}.tar.gz"

    files: dict[str, str] = {}
    schemas: dict[str, int] = {}
    with tempfile.TemporaryDirectory(prefix="skyloft-snap-", dir=dest_dir) as tmp:
        staging = Path(tmp) / PREFIX
        for source in sorted(state_root.rglob("*")):
            relative = source.relative_to(state_root)
            if source.is_dir() or source.name.endswith(SKIP_SUFFIXES):
                continue
            if relative == Path(KEY_FILE) and not include_key:
                continue
            if relative.parts[0] == CACHE_DIR:
                continue
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if _is_db(source):
                src = sqlite3.connect(source)
                dst = sqlite3.connect(target)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                schemas[_schema_label(relative)] = _schema_version(target)
            else:
                try:
                    shutil.copy2(source, target)
                except FileNotFoundError:
                    continue  # the core is running: a finished upload has just moved
            files[relative.as_posix()] = _sha256(target)

        manifest = {
            "format": FORMAT,
            "id": snap_id,
            "created_at": created.isoformat(timespec="seconds"),
            "core_version": __version__,
            "schemas": schemas,
            "files": files,
            "key_included": include_key,
            "reason": reason,
        }
        partial = Path(tmp) / final.name  # gone with the directory if the disk is full
        with tarfile.open(partial, "w:gz") as tar:
            data = json.dumps(manifest, indent=2, sort_keys=True).encode()
            info = tarfile.TarInfo(MANIFEST)
            info.size = len(data)
            info.mtime = int(created.timestamp())
            tar.addfile(info, io.BytesIO(data))
            tar.add(staging, arcname=PREFIX)
        partial.replace(final)  # never leave a half-written archive under the final name

    meta_set(state_root, LAST_SNAPSHOT, manifest["created_at"])
    return Snapshot(final, snap_id, manifest["created_at"], schemas, len(files), include_key)


def list_snapshots(dest_dir: Path) -> list[Path]:
    return sorted(dest_dir.glob("skyloft-*.tar.gz")) if dest_dir.is_dir() else []


def _reason(archive: Path) -> str | None:
    try:
        return read_manifest(archive).get("reason")
    except BackupError:
        return None  # unreadable: not ours to delete


def prune(dest_dir: Path, keep: int, *, reason: str | None = None) -> list[Path]:
    """Retention: keep the ``keep`` newest snapshots, delete the others.

    With ``reason``, count and delete only the snapshots taken for that reason.
    """
    if keep < 1:
        raise BackupError(
            str(dest_dir), "keep must be at least 1", "a policy that keeps nothing is a deletion"
        )
    found = list_snapshots(dest_dir)
    if reason is not None:
        found = [path for path in found if _reason(path) == reason]
    doomed = found[:-keep]
    for path in doomed:
        path.unlink()
    return doomed


# -- verify and restore ----------------------------------------------------


def read_manifest(archive: Path) -> dict:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            member = tar.extractfile(MANIFEST)
            if member is None:
                raise KeyError(MANIFEST)
            manifest = json.loads(member.read())
    except (OSError, tarfile.TarError, KeyError, json.JSONDecodeError) as exc:
        raise BackupError(str(archive), f"not a readable Skyloft snapshot ({exc})") from None
    if manifest.get("format") != FORMAT:
        raise BackupError(
            str(archive),
            f"snapshot format {manifest.get('format')} is not supported (expected {FORMAT})",
            "restore it with the Skyloft version that created it",
        )
    return manifest


def _extract(archive: Path, into: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(into, filter="data")  # refuses absolute paths, '..', devices, links out


def _check_files(root: Path, manifest: dict, archive: Path) -> None:
    expected = manifest["files"]
    present = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    missing = sorted(set(expected) - present)
    extra = sorted(present - set(expected))
    if missing or extra:
        raise BackupError(
            str(archive), f"content differs from its manifest (missing {missing}, extra {extra})"
        )
    for relative, digest in expected.items():
        if _sha256(root / relative) != digest:
            raise BackupError(
                str(archive),
                f"{relative}: checksum mismatch",
                "the archive is corrupted; use another snapshot",
            )
    for relative in expected:
        path = root / relative
        if _is_db(path):
            conn = sqlite3.connect(path)
            try:
                result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                conn.close()
            if result != "ok":
                raise BackupError(str(archive), f"{relative}: integrity check failed ({result})")


def verify(archive: Path) -> dict:
    """Unpack into a scratch directory and check every hash and database. Returns the manifest."""
    manifest = read_manifest(archive)
    with tempfile.TemporaryDirectory(prefix="skyloft-verify-") as tmp:
        _extract(archive, Path(tmp))
        _check_files(Path(tmp) / PREFIX, manifest, archive)
    return manifest


def _check_schemas(manifest: dict, archive: Path, modules_root: Path | None) -> None:
    known_core = len(load_migrations(CORE_MIGRATIONS))
    for label, version in manifest["schemas"].items():
        if label == "core":
            known = known_core
        elif modules_root is not None and label.startswith("modules/"):
            module_dir = modules_root / label.split("/", 1)[1]
            if not module_dir.is_dir():
                continue  # module not installed here: its state is restored, checked on install
            known = len(load_migrations(module_dir / MODULE_MIGRATIONS))
        else:
            continue
        if version > known:
            raise BackupError(
                str(archive),
                f"{label} schema is at version {version:04d}, this code knows up to {known:04d}",
                "upgrade Skyloft (or the module) before restoring this snapshot",
            )


def restore(archive: Path, state_root: Path, *, modules_root: Path | None = None) -> Path | None:
    """Replace ``state_root`` with the snapshot. Returns where the previous state was kept.

    The core must be stopped: restoring under a running core would swap databases that are
    open. The secret key is kept from the current state when the archive has none.
    """
    manifest = read_manifest(archive)
    _check_schemas(manifest, archive, modules_root)
    parent = state_root.parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="skyloft-restore-", dir=parent) as tmp:
        _extract(archive, Path(tmp))
        incoming = Path(tmp) / PREFIX
        _check_files(incoming, manifest, archive)
        current_key = state_root / KEY_FILE
        if not manifest["key_included"] and current_key.exists():
            shutil.copy2(current_key, incoming / KEY_FILE)
        previous = None
        if state_root.exists():
            stamp = _now().strftime("%Y%m%dT%H%M%SZ")
            previous = parent / f"{state_root.name}.pre-restore-{stamp}"
            state_root.rename(previous)
        incoming.rename(state_root)
    return previous


def restore_test(archive: Path, state_root: Path, *, modules_root: Path | None = None) -> dict:
    """Restore into a scratch directory, compare hashes, and record the success.

    This is the drill v1 reminds about every month: a backup nobody ever restored is a hope,
    not a backup.
    """
    manifest = read_manifest(archive)
    _check_schemas(manifest, archive, modules_root)
    with tempfile.TemporaryDirectory(prefix="skyloft-drill-") as tmp:
        target = Path(tmp) / "state"
        restore(archive, target, modules_root=modules_root)
        for relative, digest in manifest["files"].items():
            if _sha256(target / relative) != digest:
                raise BackupError(str(archive), f"{relative}: restored file differs")
    meta_set(state_root, LAST_RESTORE_TEST, _now().isoformat(timespec="seconds"))
    return manifest
