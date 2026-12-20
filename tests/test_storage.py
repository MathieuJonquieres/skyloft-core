"""P04-05: quota accounting and garbage collection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.db import connect, core_db_path, migrate_core
from skyloft.core.storage import QuotaExceeded, Storage
from tests.helpers import modules_root, write_module

LATER = datetime.now(UTC) + timedelta(hours=2)


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    migrate_core(tmp_path / "state")
    return Storage(core_db_path(tmp_path / "state"))


def test_blob_released_only_when_refcount_reaches_zero(storage: Storage) -> None:
    deleted: list[str] = []
    storage.on_release("drive", deleted.append)
    assert storage.ref("drive", "sha-1", size=100) == 1
    assert storage.ref("drive", "sha-1", size=100) == 2  # second node, same content
    assert storage.usage("drive")[0].bytes == 100  # counted once

    assert storage.unref("drive", "sha-1") == 1  # first node deleted
    assert storage.gc(now=LATER).blobs_deleted == 0
    assert deleted == []

    assert storage.unref("drive", "sha-1") == 0  # last node deleted
    report = storage.gc(now=LATER)
    assert deleted == ["sha-1"]
    assert report.blobs_deleted == 1 and report.bytes_released == 100
    assert storage.refcount("drive", "sha-1") is None
    assert storage.usage("drive")[0].bytes == 0


def test_orphan_grace_and_resurrection(storage: Storage) -> None:
    deleted: list[str] = []
    storage.on_release("drive", deleted.append)
    storage.ref("drive", "b", size=10)
    storage.unref("drive", "b")
    assert storage.gc().blobs_deleted == 0  # still within the grace period
    storage.ref("drive", "b", size=10)  # referenced again before collection
    assert storage.gc(now=LATER).blobs_deleted == 0
    assert deleted == []


def test_failing_or_missing_deleter_keeps_the_blob(storage: Storage) -> None:
    storage.ref("drive", "x", size=5)
    storage.unref("drive", "x")
    report = storage.gc(now=LATER)
    assert report.blobs_kept == ["drive/x: module not loaded"]

    def broken(blob: str) -> None:
        raise OSError("backend offline")

    storage.on_release("drive", broken)
    report = storage.gc(now=LATER)
    assert report.blobs_kept == ["drive/x: backend offline"]
    assert storage.refcount("drive", "x") == 0


def test_unref_without_reference_is_an_error(storage: Storage) -> None:
    with pytest.raises(Exception, match="no reference to drop"):
        storage.unref("drive", "ghost")


def test_quota_limit_and_near_limit(storage: Storage) -> None:
    storage.set_limit("drive", "max", 1000)
    storage.ref("drive", "a", size=850, space="max")
    usage = storage.usage("drive", "max")[0]
    assert usage.bytes == 850 and not usage.near_limit
    storage.add("drive", "max", 60)
    assert storage.usage("drive", "max")[0].near_limit
    storage.check("drive", "max", 90)
    with pytest.raises(QuotaExceeded, match="hint: free space"):
        storage.check("drive", "max", 91)
    storage.check("drive", "other", 10**12)  # no limit set for that space


def test_expired_jobs_are_collected(storage: Storage) -> None:
    conn = connect(storage.db_path)
    for job_id, state, finished in [
        ("old-done", "done", "2000-01-01T00:00:00+00:00"),
        ("old-queued", "queued", None),
        ("fresh", "failed", datetime.now(UTC).isoformat()),
    ]:
        conn.execute(
            "INSERT INTO jobs (id, module, kind, state, max_attempts, timeout_s, run_after, "
            "created_at, updated_at, finished_at) VALUES (?, 'm', 'k', ?, 1, 1, "
            "'2000-01-01', '2000-01-01', '2000-01-01', ?)",
            (job_id, state, finished),
        )
    conn.close()
    assert storage.gc(dry_run=True).jobs_deleted == 1
    assert storage.gc().jobs_deleted == 1
    conn = connect(storage.db_path)
    left = sorted(r[0] for r in conn.execute("SELECT id FROM jobs"))
    conn.close()
    assert left == ["fresh", "old-queued"]


MODULE = """
[module]
id = "blobby"
name = "Blobby"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with blobs."

[entry]
runtime = "python"
backend = "backend.main:register"
"""

BACKEND = """
from pathlib import Path

from skyloft.sdk import APIRouter


def register(ctx):
    blobs = ctx.state_dir / "blobs"
    blobs.mkdir(exist_ok=True)

    @ctx.storage.on_release
    def delete(blob):
        (blobs / blob).unlink()

    return APIRouter()
"""


def test_cli_gc_runs_module_deleters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = modules_root(tmp_path)
    write_module(root, "blobby", MODULE, BACKEND)
    state = tmp_path / "state"
    migrate_core(state)
    blob_dir = state / "modules" / "blobby" / "blobs"
    blob_dir.mkdir(parents=True)
    (blob_dir / "abc").write_bytes(b"x" * 7)
    storage = Storage(core_db_path(state))
    storage.ref("blobby", "abc", size=7)
    storage.unref("blobby", "abc")

    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    monkeypatch.setenv("SKYLOFT_MODULES_DIR", str(root))
    runner = CliRunner()
    dry = runner.invoke(cli, ["gc", "--dry-run", "--grace-hours", "0"])
    assert dry.exit_code == 0, dry.output
    assert "would delete 1 blob(s), 7 bytes" in dry.output
    assert (blob_dir / "abc").exists()
    real = runner.invoke(cli, ["gc", "--grace-hours", "0"])
    assert "deleted 1 blob(s), 7 bytes" in real.output
    assert not (blob_dir / "abc").exists()
