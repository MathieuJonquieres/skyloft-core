"""P08-03: the install transaction — complete, or nothing left behind."""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.artifacts import Keyring, add_trusted_key, encode_public, pack, publish
from skyloft.core.db import MODULE_DB, module_state_dir
from skyloft.core.install import Installer, InstallError
from skyloft.core.lockfile import Lockfile
from tests.helpers import BACKEND_OK, MINIMAL, settings_for, write_module

MIGRATION = "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n"


@pytest.fixture
def key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def build(
    tmp_path: Path,
    key: Ed25519PrivateKey | None,
    *,
    manifest: str = MINIMAL,
    backend: str = BACKEND_OK,
    migration: str | None = MIGRATION,
    name: str = "src",
) -> Path:
    source = write_module(tmp_path / name, "demo", manifest, backend)
    if migration is not None:
        (source / "backend" / "migrations").mkdir()
        (source / "backend" / "migrations" / "0001_init.sql").write_text(migration)
    return pack(source, tmp_path / name / "dist", key)


def installer(tmp_path: Path, key: Ed25519PrivateKey, **kwargs) -> Installer:
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    return Installer(
        modules_root=tmp_path / "home" / "modules",
        state_root=tmp_path / "home" / "state",
        lock_path=tmp_path / "home" / "skyloft.lock",
        keyring=ring,
        **kwargs,
    )


def assert_nothing_left(inst: Installer) -> None:
    root = inst.modules_root
    assert not (root / "demo").exists()
    assert not root.exists() or not list(root.iterdir())
    assert "demo" not in Lockfile.load(inst.lock_path).modules
    assert not module_state_dir(inst.state_root, "demo").exists()


def test_install_end_to_end(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    report = inst.install(str(build(tmp_path, key)))
    assert report.steps == [
        "verify",
        "unpack",
        "validate",
        "migrate",
        "healthcheck",
        "move",
        "lock",
    ]
    assert report.trust == "official"

    final = inst.modules_root / "demo"
    assert (final / "module.toml").is_file()
    assert not [p for p in inst.modules_root.iterdir() if p.name.startswith(".")]
    entry = Lockfile.load(inst.lock_path).modules["demo"]
    assert entry.source.startswith("file:") and entry.sha256 and entry.version == "0.1.0"
    db = module_state_dir(inst.state_root, "demo") / MODULE_DB
    tables = sqlite3.connect(db).execute("SELECT name FROM sqlite_master").fetchall()
    assert ("notes",) in tables

    # The core mounts it on start, with no drift against the lock.
    home = tmp_path / "home"
    app = create_app(settings_for(home, inst.modules_root))
    assert TestClient(app).get("/api/m/demo/ping").json() == {"ok": True}
    assert app.state.skyloft.registry.get("demo").warnings == []


def test_dry_run_changes_nothing(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    report = inst.install(str(build(tmp_path, key)), dry_run=True)
    assert report.dry_run and report.steps[-1] == "lock"
    assert not inst.modules_root.exists() or not list(inst.modules_root.iterdir())
    assert not inst.lock_path.exists()


def test_verify_failure(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    stranger = Ed25519PrivateKey.generate()
    with pytest.raises(InstallError, match="verify"):
        inst.install(str(build(tmp_path, stranger)))
    assert not inst.modules_root.exists()


def test_validate_failure_already_installed_and_missing_contract(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    artifact = build(tmp_path, key)
    inst.install(str(artifact))
    with pytest.raises(InstallError, match="already installed") as exc:
        inst.install(str(artifact))
    assert "skyloft module update demo" in str(exc.value)

    other = installer(tmp_path / "b", key)
    needs = MINIMAL + '\n[requires]\ncontracts = ["devices.inventory"]\n'
    with pytest.raises(InstallError, match=r"requires \['devices.inventory'\]"):
        other.install(str(build(tmp_path, key, manifest=needs, name="needs")))
    assert not (other.modules_root / "demo").exists()


def test_what_the_core_provides_is_never_missing(tmp_path: Path, key) -> None:
    contracts = '["services.registry@^1.0", "notifications.transport@^1.0"]'
    needs = MINIMAL + f"\n[requires]\ncontracts = {contracts}\n"
    inst = installer(tmp_path, key)
    inst.install(str(build(tmp_path, key, manifest=needs, name="needs")))
    assert (inst.modules_root / "demo").exists()


def test_venv_failure(tmp_path: Path, key) -> None:
    def broken(_venv: Path, _requirements: list[str]) -> None:
        raise RuntimeError("no index reachable")

    inst = installer(tmp_path, key, venv_builder=broken)
    manifest = MINIMAL.replace(
        'backend = "backend.main:register"',
        'backend = "backend.main:register"\ndependencies = ["humanize>=4"]',
    )
    with pytest.raises(InstallError, match="venv: no index reachable"):
        inst.install(str(build(tmp_path, key, manifest=manifest)))
    assert_nothing_left(inst)


def test_venv_is_built_with_the_declared_dependencies(tmp_path: Path, key) -> None:
    seen = {}

    def fake(venv: Path, requirements: list[str]) -> None:
        venv.mkdir()
        seen["requirements"] = requirements

    inst = installer(tmp_path, key, venv_builder=fake)
    manifest = MINIMAL.replace(
        'backend = "backend.main:register"',
        'backend = "backend.main:register"\ndependencies = ["humanize>=4"]',
    )
    report = inst.install(str(build(tmp_path, key, manifest=manifest)))
    assert "venv" in report.steps and seen["requirements"] == ["humanize>=4"]
    assert (inst.modules_root / "demo" / ".venv").is_dir()


def test_migration_failure(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    with pytest.raises(InstallError, match="migrate"):
        inst.install(str(build(tmp_path, key, migration="CREATE TABLE broken (;\n")))
    assert_nothing_left(inst)


def test_migration_failure_keeps_previous_state(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    state = module_state_dir(inst.state_root, "demo")
    state.mkdir(parents=True)
    (state / "kept.txt").write_text("from an earlier install")
    with pytest.raises(InstallError):
        inst.install(str(build(tmp_path, key, migration="CREATE TABLE broken (;\n")))
    assert [p.name for p in state.iterdir()] == ["kept.txt"]
    assert not [p for p in state.parent.iterdir() if p.name.startswith(".")]


def test_healthcheck_failure(tmp_path: Path, key) -> None:
    inst = installer(tmp_path, key)
    manifest = MINIMAL.replace(
        'backend = "backend.main:register"',
        'backend = "backend.main:register"\nhealth = "backend.main:health"',
    )
    backend = BACKEND_OK + "\n\ndef health():\n    raise RuntimeError('cannot reach the device')\n"
    with pytest.raises(InstallError, match="healthcheck: cannot reach the device"):
        inst.install(str(build(tmp_path, key, manifest=manifest, backend=backend)))
    assert_nothing_left(inst)


def test_lock_failure(tmp_path: Path, key, monkeypatch) -> None:
    inst = installer(tmp_path, key)

    def disk_full(self, path):
        raise OSError("No space left on device")

    monkeypatch.setattr(Lockfile, "save", disk_full)
    with pytest.raises(InstallError, match="lock: No space left"):
        inst.install(str(build(tmp_path, key)))
    monkeypatch.undo()
    assert_nothing_left(inst)


def test_cli_install(tmp_path: Path, key, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SKYLOFT_HOME", str(home))
    home.mkdir()
    artifact = build(tmp_path, key)
    runner = CliRunner()
    refused = runner.invoke(cli, ["module", "install", str(artifact)])
    assert refused.exit_code == 1 and "verify" in refused.output  # key not trusted
    assert (
        runner.invoke(cli, ["trust", "add", "me", encode_public(key.public_key())]).exit_code == 0
    )

    plan = runner.invoke(
        cli, ["module", "install", str(artifact), "--trust", "community", "--dry-run"]
    )
    assert plan.exit_code == 0 and "would install demo 0.1.0" in plan.output
    done = runner.invoke(cli, ["module", "install", str(artifact), "--trust", "community"])
    assert done.exit_code == 0, done.output
    assert "installed demo 0.1.0 (community" in done.output
    assert runner.invoke(cli, ["lock", "--check"]).exit_code == 0


def test_cli_takes_several_modules(tmp_path: Path, key, monkeypatch) -> None:
    """Ids and files together; each once, with what they require; removed in any order."""
    home, registry = tmp_path / "home", tmp_path / "registry"
    home.mkdir()
    monkeypatch.setenv("SKYLOFT_HOME", str(home))
    monkeypatch.setenv("SKYLOFT_REGISTRY_URL", (registry / "registry.json").as_uri())
    ring = Keyring()
    ring.add(key.public_key(), "community", "me")
    add_trusted_key(home / "trust.toml", "me", encode_public(key.public_key()))
    provides = '[provides]\ncontracts = ["{}"]\n'
    requires = '[requires]\ncontracts = ["{}"]\n'
    files = {}
    for name, extra in {
        "disk": provides.format("files.storage"),
        "cloud": provides.format("files.storage"),
        "reader": requires.format("files.storage"),
        "writer": requires.format("files.storage"),
        "watch": provides.format("devices.inventory"),
        "wake": requires.format("devices.inventory"),
    }.items():
        manifest = MINIMAL.replace('"demo"', f'"{name}"') + extra
        backend = BACKEND_OK.replace("demo:", f"{name}:")
        source = write_module(tmp_path / f"src-{name}", name, manifest, backend)
        files[name] = pack(source, tmp_path / "dist", key)
        publish(files[name], registry, ring)

    def run(*args: str, code: int = 0) -> str:
        result = CliRunner().invoke(cli, ["module", *args])
        assert result.exit_code == code, result.output
        return result.output

    def here() -> set[str]:
        return set(Lockfile.load(home / "skyloft.lock").modules)

    ok = ("--trust", "community")
    # Two could do the job: it asks which, and names them.
    asked = run("install", "reader", "writer", *ok, code=1)
    assert "cloud, disk" in asked and "skyloft module install reader writer cloud" in asked
    # Nobody to answer: what else is required is said, never installed silently.
    silent = run("install", "wake", "wake", *ok, code=1)
    assert (
        "also watch 0.1.0, required by wake" in silent
        and "install wake --yes --trust community" in silent
    )
    assert "would install watch" in run("install", "wake", "--dry-run", *ok)
    assert here() == set()

    out = run("install", "reader", str(files["disk"]), "writer", "reader", "disk", *ok)
    assert [line for line in out.splitlines() if line.startswith("installed")] == [
        "installed disk 0.1.0 (community, file:disk-0.1.0.tar.gz)",
        "installed reader 0.1.0 (community, registry:reader)",
        "installed writer 0.1.0 (community, registry:writer)",
    ]
    out = run("install", "disk", "wake", "reader", "--yes", *ok)
    assert "disk 0.1.0 is already installed" in out and "installed watch 0.1.0" in out
    assert here() == {"disk", "reader", "writer", "watch", "wake"}
    assert "already installed" in run("install", "wake", *ok)
    assert "only for one module" in run("install", "a", "b", "--version", "1.0.0", code=2)
    assert "no module ghost" in run("install", "ghost", "cloud", *ok, code=1)

    kept = run("uninstall", "disk", "reader", "wake", code=1)
    assert "writer cannot work without disk;" in kept  # neither reader nor wake is the reason
    assert "skyloft module uninstall reader wake writer disk" in kept
    assert "not installed: ghost" in run("uninstall", "ghost", "wake", code=1)
    assert len(here()) == 5
    out = run("uninstall", "disk", "reader", "writer", "disk")
    assert out.count("uninstalled ") == 3 and here() == {"watch", "wake"}


def test_a_module_with_a_broken_manifest_can_still_be_removed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    path = write_module(tmp_path / "modules", "demo")
    (path / "module.toml").write_text("not toml at all [")
    result = CliRunner().invoke(cli, ["module", "uninstall", "demo"])
    assert result.exit_code == 0, result.output
    assert not path.exists()


@pytest.mark.skipif(not shutil.which("uv") or os.getuid() == 0, reason="needs uv, not root")
def test_dependencies_install_without_a_home(tmp_path: Path, monkeypatch) -> None:
    """The core's container: a user id with no home to keep uv's cache in."""
    from skyloft.core.errors import SkyloftError
    from skyloft.core.install import build_venv

    closed = tmp_path / "home"
    closed.mkdir(mode=0o500)
    monkeypatch.setenv("HOME", str(closed))
    for name in ("XDG_CACHE_HOME", "UV_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SkyloftError, match=r"dependency install failed: .*nowhere"):
        build_venv(tmp_path / "venv", [str(tmp_path / "nowhere-1.0-py3-none-any.whl")])
    assert (tmp_path / "venv" / "pyvenv.cfg").is_file()  # that far without a cache
