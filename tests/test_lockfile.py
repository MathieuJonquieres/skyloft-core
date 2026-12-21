"""P08-01: skyloft.lock read, write, tamper and drift detection."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.lockfile import LockError, Lockfile, drift, lock_current, tree_digest
from tests.helpers import MINIMAL, modules_root, settings_for, write_module


def test_round_trip_records_what_is_installed(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "demo")
    lock, skipped = lock_current(root)
    assert skipped == []
    path = tmp_path / "skyloft.lock"
    lock.save(path)

    data = tomllib.loads(path.read_text())
    entry = data["modules"]["demo"]
    assert entry["version"] == "0.1.0" and entry["sdk"] == "^1.0"
    assert entry["source"] == "local:demo" and len(entry["tree"]) == 64
    assert "enabled" not in entry  # presence is installation (ADR-009)
    assert Lockfile.load(path).modules == lock.modules
    assert drift(Lockfile.load(path), root) == []


def test_a_hand_edited_lock_is_refused(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "demo")
    path = tmp_path / "skyloft.lock"
    lock_current(root)[0].save(path)
    path.write_text(path.read_text().replace('version = "0.1.0"', 'version = "9.9.9"'))
    with pytest.raises(LockError, match="checksum mismatch") as exc:
        Lockfile.load(path)
    assert "hint:" in str(exc.value)


def test_drift_kinds(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "kept")
    write_module(root, "edited", MINIMAL.replace('"demo"', '"edited"'))
    write_module(root, "bumped", MINIMAL.replace('"demo"', '"bumped"'))
    write_module(root, "gone", MINIMAL.replace('"demo"', '"gone"'))
    lock = lock_current(root)[0]

    (root / "edited" / "backend" / "main.py").write_text("# changed\n")
    toml = root / "bumped" / "module.toml"
    toml.write_text(toml.read_text().replace('"0.1.0"', '"0.2.0"'))
    for item in sorted((root / "gone").rglob("*"), reverse=True):
        item.unlink() if item.is_file() else item.rmdir()
    (root / "gone").rmdir()
    write_module(root, "extra", MINIMAL.replace('"demo"', '"extra"'))

    kinds = {(item.module, item.kind) for item in drift(lock, root)}
    assert kinds == {
        ("bumped", "version"),
        ("edited", "modified"),
        ("extra", "unlocked"),
        ("gone", "missing"),
    }


def test_caches_and_venv_do_not_count(tmp_path: Path) -> None:
    path = write_module(modules_root(tmp_path), "demo")
    before = tree_digest(path)
    (path / ".venv" / "lib").mkdir(parents=True)
    (path / ".venv" / "lib" / "x.py").write_text("x")
    (path / "backend" / "__pycache__").mkdir()
    (path / "backend" / "__pycache__" / "main.cpython-313.pyc").write_bytes(b"\0")
    assert tree_digest(path) == before


def test_boot_warns_about_drift_and_keeps_serving(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "demo")
    lock_current(root)[0].save(tmp_path / "skyloft.lock")
    (root / "demo" / "backend" / "main.py").write_text(
        (root / "demo" / "backend" / "main.py").read_text() + "\n# local patch\n"
    )
    app = create_app(settings_for(tmp_path, root))
    module = app.state.skyloft.registry.get("demo")
    assert module.state.value == "ok"
    assert any("code differs from what was locked" in w for w in module.warnings)
    assert TestClient(app).get("/api/m/demo/ping").status_code == 200


def test_cli_lock_and_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    root = modules_root(tmp_path)
    write_module(root, "demo")
    runner = CliRunner()

    written = runner.invoke(cli, ["lock"])
    assert written.exit_code == 0 and "1 module(s) locked" in written.output
    assert runner.invoke(cli, ["lock", "--check"]).exit_code == 0

    (root / "demo" / "README.md").write_text("new file\n")
    drifted = runner.invoke(cli, ["lock", "--check"])
    assert drifted.exit_code == 1 and "demo: code differs" in drifted.output

    lock = tmp_path / "skyloft.lock"
    lock.write_text(lock.read_text().replace("local:demo", "registry:evil/demo"))
    tampered = runner.invoke(cli, ["lock", "--check"])
    assert tampered.exit_code == 1 and "checksum mismatch" in tampered.output
