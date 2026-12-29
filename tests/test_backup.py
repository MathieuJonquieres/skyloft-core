"""P04-04: backup engine — snapshot, verify, restore, restore test."""

from __future__ import annotations

import io
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from skyloft.core import backup
from skyloft.core.backup import BackupError
from skyloft.core.db import connect, migrate_core, migrate_module
from skyloft.core.secrets import INSTANCE, KEY_ENV, SecretStore


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)


@pytest.fixture
def instance(tmp_path: Path) -> Path:
    """A state dir with a core DB, a secret, a module DB with rows and a plain file."""
    state = tmp_path / "state"
    migrate_core(state)
    SecretStore.open(state).set(INSTANCE, "token", "s3cret")
    module_src = tmp_path / "modules" / "notes"
    (module_src / "backend" / "migrations").mkdir(parents=True)
    (module_src / "backend" / "migrations" / "0001_notes.sql").write_text(
        "CREATE TABLE notes (text TEXT);", encoding="utf-8"
    )
    db = state / "modules" / "notes" / "data.db"
    migrate_module("notes", module_src, db)
    conn = connect(db)
    conn.execute("INSERT INTO notes VALUES ('kept')")
    conn.close()
    (state / "modules" / "notes" / "cache.json").write_text('{"a": 1}', encoding="utf-8")
    return state


def notes(state: Path) -> list[str]:
    conn = sqlite3.connect(state / "modules" / "notes" / "data.db")
    try:
        return [r[0] for r in conn.execute("SELECT text FROM notes")]
    finally:
        conn.close()


def test_snapshot_manifest_and_contents(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups")
    assert snap.path.name.startswith("skyloft-") and snap.path.suffixes == [".tar", ".gz"]
    manifest = backup.read_manifest(snap.path)
    assert manifest["schemas"] == {"core": manifest["schemas"]["core"], "modules/notes": 1}
    assert manifest["schemas"]["core"] >= 5
    assert "secrets.key" not in manifest["files"] and not manifest["key_included"]
    assert "modules/notes/cache.json" in manifest["files"]
    with tarfile.open(snap.path) as tar:
        names = tar.getnames()
    assert not any(n.endswith(("-wal", "-shm")) for n in names)
    assert backup.last_snapshot(instance) == snap.created_at


def test_snapshot_is_consistent_while_writing(instance: Path, tmp_path: Path) -> None:
    writer = connect(instance / "modules" / "notes" / "data.db")
    writer.execute("BEGIN")
    writer.execute("INSERT INTO notes VALUES ('uncommitted')")
    snap = backup.snapshot(instance, tmp_path / "backups")
    writer.execute("ROLLBACK")
    writer.close()
    target = tmp_path / "restored"
    backup.restore(snap.path, target)
    assert notes(target) == ["kept"]


def test_restore_into_scratch_matches_hashes(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups")
    manifest = backup.verify(snap.path)
    target = tmp_path / "scratch" / "state"
    assert backup.restore(snap.path, target) is None
    for relative, digest in manifest["files"].items():
        assert backup._sha256(target / relative) == digest
    assert notes(target) == ["kept"]


def test_restore_replaces_state_and_keeps_the_previous_one(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups")
    conn = connect(instance / "modules" / "notes" / "data.db")
    conn.execute("DELETE FROM notes")
    conn.close()
    previous = backup.restore(snap.path, instance)
    assert previous is not None and previous.name.startswith("state.pre-restore-")
    assert notes(instance) == ["kept"]
    assert notes(previous) == []
    # The key was not in the archive: the current one is kept, secrets stay readable.
    assert SecretStore.open(instance).get(INSTANCE, "token") == "s3cret"


def test_key_only_when_asked(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups", include_key=True)
    assert "secrets.key" in backup.read_manifest(snap.path)["files"]
    target = tmp_path / "elsewhere" / "state"
    backup.restore(snap.path, target)
    assert SecretStore.open(target).get(INSTANCE, "token") == "s3cret"


def test_future_core_schema_is_refused(instance: Path, tmp_path: Path) -> None:
    conn = connect(instance / "core.db")
    conn.execute("INSERT INTO schema_migrations VALUES (999, 'future', 'x', '2099-01-01')")
    conn.close()
    snap = backup.snapshot(instance, tmp_path / "backups")
    with pytest.raises(BackupError, match="core schema is at version 0999") as err:
        backup.restore(snap.path, tmp_path / "target")
    assert "hint: upgrade Skyloft" in str(err.value)
    assert not (tmp_path / "target").exists()


def test_future_module_schema_is_refused_when_installed(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups")
    older = tmp_path / "older-modules" / "notes" / "backend" / "migrations"
    older.mkdir(parents=True)  # installed version knows no migration at all
    with pytest.raises(BackupError, match="modules/notes schema is at version 0001"):
        backup.restore(snap.path, tmp_path / "t", modules_root=tmp_path / "older-modules")


def test_corrupted_archive_is_detected(instance: Path, tmp_path: Path) -> None:
    snap = backup.snapshot(instance, tmp_path / "backups")
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(snap.path) as src, tarfile.open(bad, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member) if member.isfile() else None
            if member.name.endswith("cache.json"):
                content = b'{"a": 2}'
                member.size = len(content)
                data = io.BytesIO(content)
            dst.addfile(member, data)
    with pytest.raises(BackupError, match=r"cache\.json: checksum mismatch"):
        backup.verify(bad)
    with pytest.raises(BackupError, match="not a readable Skyloft snapshot"):
        backup.verify(tmp_path / "missing.tar.gz")


def test_restore_test_records_success_and_reminder(instance: Path, tmp_path: Path) -> None:
    assert not backup.restore_test_due(instance)  # a new instance is given the time
    assert backup.restore_test_due(instance, now=datetime.now(UTC) + timedelta(days=31))
    snap = backup.snapshot(instance, tmp_path / "backups")
    backup.restore_test(snap.path, instance)
    assert not backup.restore_test_due(instance)
    later = datetime.now(UTC) + timedelta(days=31)
    assert backup.restore_test_due(instance, now=later)
    assert notes(instance) == ["kept"]  # the drill never touches the live state


def test_retention_keeps_the_newest(instance: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    made = [backup.snapshot(instance, dest).path for _ in range(3)]
    assert backup.prune(dest, keep=2) == [made[0]]
    assert backup.list_snapshots(dest) == made[1:]
    with pytest.raises(BackupError, match="keep must be at least 1"):
        backup.prune(dest, keep=0)


def test_destination_inside_state_is_refused(instance: Path) -> None:
    with pytest.raises(BackupError, match="inside the state directory"):
        backup.snapshot(instance, instance / "backups")
