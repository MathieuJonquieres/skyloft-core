"""P08-04: uninstall transaction, dependent refusal, state kept unless --purge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.db import MODULE_DB, connect, core_db_path, migrate_core, module_state_dir
from skyloft.core.install import InstallError, dependents, uninstall
from skyloft.core.lockfile import Lockfile, lock_current
from skyloft.core.secrets import SecretStore
from tests.helpers import MINIMAL, write_module


def manifest(module_id: str, provides: str = "", requires: str = "") -> str:
    text = MINIMAL.replace('"demo"', f'"{module_id}"')
    if provides:
        text += f'\n[provides]\ncontracts = ["{provides}"]\n'
    if requires:
        text += f'\n[requires]\ncontracts = ["{requires}"]\n'
    return text


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    root = tmp_path / "modules"
    write_module(root, "devices", manifest("devices", provides="devices.inventory"))
    write_module(root, "power", manifest("power", requires="devices.inventory"))
    write_module(root, "demo")
    lock_current(root)[0].save(tmp_path / "skyloft.lock")
    state = tmp_path / "state"
    migrate_core(state)
    for module_id in ("devices", "demo"):
        module_state_dir(state, module_id).mkdir(parents=True)
        (module_state_dir(state, module_id) / MODULE_DB).write_bytes(b"x" * 100)
    return tmp_path


def run_uninstall(home: Path, module_id: str, purge: bool = False):
    return uninstall(
        module_id,
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        purge=purge,
    )


def test_refuses_while_a_consumer_needs_the_contract(home: Path) -> None:
    assert dependents(home / "modules", "devices") == ["power"]
    with pytest.raises(InstallError) as exc:
        run_uninstall(home, "devices")
    text = str(exc.value)
    assert "power requires a contract only 'devices' provides" in text
    assert "skyloft module uninstall power && skyloft module uninstall devices" in text
    assert (home / "modules" / "devices").is_dir()
    assert "devices" in Lockfile.load(home / "skyloft.lock").modules


def test_a_second_provider_unblocks(home: Path) -> None:
    write_module(home / "modules", "devices2", manifest("devices2", provides="devices.inventory"))
    assert dependents(home / "modules", "devices") == []


def test_uninstall_keeps_state(home: Path) -> None:
    report = run_uninstall(home, "demo")
    assert not (home / "modules" / "demo").exists()
    assert "demo" not in Lockfile.load(home / "skyloft.lock").modules
    assert report.kept_bytes == 100
    assert (module_state_dir(home / "state", "demo") / MODULE_DB).exists()
    assert not [p for p in (home / "modules").iterdir() if p.name.startswith(".")]


def test_purge_removes_state_settings_and_secrets(home: Path) -> None:
    store = SecretStore.open(home / "state")
    store.set("module:demo", "token", "abc")
    store.set("instance", "kept", "yes")
    conn = connect(core_db_path(home / "state"))
    with conn:
        conn.execute(
            "INSERT INTO settings (scope, key, value, updated_at) VALUES (?, ?, ?, ?)",
            ("module:demo", "greeting", json.dumps("hi"), "2026-12-21T00:00:00+00:00"),
        )
    conn.close()

    report = run_uninstall(home, "demo", purge=True)
    assert report.purged and report.secrets_removed == 1
    assert not module_state_dir(home / "state", "demo").exists()
    assert [i.name for i in store.list()] == ["kept"]
    conn = connect(core_db_path(home / "state"))
    assert (
        conn.execute("SELECT COUNT(*) FROM settings WHERE scope = 'module:demo'").fetchone()[0] == 0
    )
    conn.close()


def test_lock_failure_puts_the_code_back(home: Path, monkeypatch) -> None:
    def disk_full(self, path):
        raise OSError("No space left on device")

    monkeypatch.setattr(Lockfile, "save", disk_full)
    with pytest.raises(OSError):
        run_uninstall(home, "demo")
    assert (home / "modules" / "demo" / "module.toml").is_file()


def test_cli(home: Path) -> None:
    runner = CliRunner()
    blocked = runner.invoke(cli, ["module", "uninstall", "devices"])
    assert blocked.exit_code == 1
    assert "skyloft module uninstall power && skyloft module uninstall devices" in blocked.output
    done = runner.invoke(cli, ["module", "uninstall", "demo"])
    assert done.exit_code == 0 and "kept" in done.output and "--purge" in done.output
    missing = runner.invoke(cli, ["module", "uninstall", "demo"])
    assert missing.exit_code == 1 and "not installed" in missing.output
