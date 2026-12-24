"""P08-08: `skyloft backup now/list/verify` and `skyloft restore`."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skyloft.cli import app
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.secrets import SecretStore


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    monkeypatch.setenv("SKYLOFT_PORT", "1")  # nothing listens there: the core is "stopped"
    state = tmp_path / "state"
    migrate_core(state)
    SecretStore.open(state).set("instance", "token", "abc")
    (state / "notes.txt").write_text("first\n")
    return tmp_path


def run(*args: str, input: str | None = None):
    return CliRunner().invoke(app, list(args), input=input)


def test_now_list_verify(home: Path) -> None:
    first = run("backup", "now")
    assert first.exit_code == 0, first.output
    assert "master key is not in the archive" in first.output
    run("backup", "now")

    listed = json.loads(run("backup", "list", "--json").output)
    assert len(listed) == 2 and all(row["key_included"] is False for row in listed)
    assert "files" in run("backup", "list").output

    verified = run("backup", "verify")
    assert verified.exit_code == 0, verified.output
    assert "restored and match" in verified.output
    assert run("backup", "verify", listed[0]["id"]).exit_code == 0


def test_keep_prunes_old_snapshots(home: Path) -> None:
    for _ in range(3):
        run("backup", "now", "--keep", "2")
    assert len(json.loads(run("backup", "list", "--json").output)) == 2


def test_verify_rejects_a_corrupted_snapshot(home: Path) -> None:
    run("backup", "now")
    archive = next((home / "backups").glob("skyloft-*.tar.gz"))
    # Rewrite the archive with one file changed but the manifest left as is.
    rebuilt = archive.with_suffix(".tmp")
    with tarfile.open(archive) as src, tarfile.open(rebuilt, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member) if member.isfile() else None
            if member.name.endswith("notes.txt"):
                payload = b"tampered\n"
                member.size = len(payload)
                data = io.BytesIO(payload)
            dst.addfile(member, data)
    rebuilt.replace(archive)
    result = run("backup", "verify")
    assert result.exit_code == 1
    assert "checksum mismatch" in result.output


def test_restore_brings_back_the_state(home: Path) -> None:
    run("backup", "now")
    snapshot_id = json.loads(run("backup", "list", "--json").output)[0]["id"]
    (home / "state" / "notes.txt").write_text("changed\n")

    refused = run("restore", snapshot_id, input="n\n")
    assert refused.exit_code == 1 and (home / "state" / "notes.txt").read_text() == "changed\n"

    done = run("restore", snapshot_id, "--yes")
    assert done.exit_code == 0, done.output
    assert (home / "state" / "notes.txt").read_text() == "first\n"
    assert "previous state kept" in done.output
    # The key was kept from the current state, so secrets still decrypt.
    assert SecretStore.open(home / "state").get("instance", "token") == "abc"
    assert core_db_path(home / "state").exists()


def test_restore_refuses_while_the_core_runs(home: Path, monkeypatch) -> None:
    run("backup", "now")
    monkeypatch.setattr("skyloft.cli._core_running", lambda _settings: True)
    result = run("restore", json.loads(run("backup", "list", "--json").output)[0]["id"], "--yes")
    assert result.exit_code == 3  # ExitCode.CORE_RUNNING
    assert "the core is running" in result.output and "hint:" in result.output


def test_unknown_snapshot_and_empty_dir(home: Path) -> None:
    assert run("backup", "verify").exit_code == 1
    assert "run `skyloft backup now` first" in run("backup", "verify").output
    missing = run("restore", "nope", "--yes")
    assert missing.exit_code == 2 and "skyloft backup list" in missing.output
