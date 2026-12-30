"""P08-05: update and rollback, from the CLI and from the shell API (admin only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core import restart
from skyloft.core.artifacts import Keyring, encode_public, pack
from skyloft.core.authz import Principal, Role
from skyloft.core.db import MODULE_DB, module_state_dir
from skyloft.core.install import Installer, InstallError
from skyloft.core.lockfile import Lockfile
from tests.helpers import BACKEND_OK, MINIMAL, settings_for, write_module

V1_SQL = "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n"
V2_SQL = "ALTER TABLE notes ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;\n"


@pytest.fixture
def key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def build(
    tmp_path: Path, key, version: str, migrations: list[str], *, backend=BACKEND_OK, name=None
):
    manifest = MINIMAL.replace('version = "0.1.0"', f'version = "{version}"')
    if "health" in backend:
        manifest = manifest.replace(
            'backend = "backend.main:register"',
            'backend = "backend.main:register"\nhealth = "backend.main:health"',
        )
    source = write_module(tmp_path / (name or f"src-{version}"), "demo", manifest, backend)
    (source / "backend" / "migrations").mkdir()
    for number, sql in enumerate(migrations, start=1):
        (source / "backend" / "migrations" / f"{number:04d}_step.sql").write_text(sql)
    return pack(source, tmp_path / (name or f"src-{version}") / "dist", key)


def installer(home: Path, key) -> Installer:
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    return Installer(
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        keyring=ring,
    )


def columns(home: Path) -> list[str]:
    db = module_state_dir(home / "state", "demo") / MODULE_DB
    conn = sqlite3.connect(db)
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(notes)")]
    finally:
        conn.close()


def write_note(home: Path, body: str) -> None:
    conn = sqlite3.connect(module_state_dir(home / "state", "demo") / MODULE_DB)
    with conn:
        conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))
    conn.close()


@pytest.fixture
def installed(tmp_path: Path, key) -> tuple[Path, Installer]:
    home = tmp_path / "home"
    inst = installer(home, key)
    inst.install(str(build(tmp_path, key, "0.1.0", [V1_SQL])))
    write_note(home, "before the update")
    return home, inst


def test_update_then_rollback_restores_version_and_state(tmp_path, key, installed) -> None:
    home, inst = installed
    report = inst.update("demo", source=str(build(tmp_path, key, "0.2.0", [V1_SQL, V2_SQL])))
    assert report.version == "0.2.0" and report.steps[-2:] == ["swap", "lock"]
    assert "pinned" in columns(home)
    assert Lockfile.load(home / "skyloft.lock").modules["demo"].version == "0.2.0"
    write_note(home, "after the update")

    back = inst.rollback("demo")
    assert back.version == "0.1.0"
    assert "pinned" not in columns(home)  # the state as it was before the update
    conn = sqlite3.connect(module_state_dir(home / "state", "demo") / MODULE_DB)
    assert [r[0] for r in conn.execute("SELECT body FROM notes")] == ["before the update"]
    conn.close()
    lock = Lockfile.load(home / "skyloft.lock")
    assert lock.modules["demo"].version == "0.1.0"
    assert not (home / "modules" / ".previous" / "demo").exists()
    with pytest.raises(InstallError, match="no previous version"):
        inst.rollback("demo")


def test_failed_migration_leaves_the_old_version_running(tmp_path, key, installed) -> None:
    home, inst = installed
    lock_before = (home / "skyloft.lock").read_text()
    with pytest.raises(InstallError, match="migrate") as exc:
        inst.update(
            "demo", source=str(build(tmp_path, key, "0.2.0", [V1_SQL, "ALTER TABLE nope;"]))
        )
    assert "0.1.0 is still installed, unchanged" in str(exc.value)
    assert (home / "skyloft.lock").read_text() == lock_before
    assert "pinned" not in columns(home)
    assert not (home / "modules" / ".previous" / "demo").exists()
    assert sorted(p.name for p in (home / "modules").iterdir()) == ["demo"]


def test_failed_healthcheck_is_a_gate(tmp_path, key, installed) -> None:
    home, inst = installed
    broken = BACKEND_OK + "\n\ndef health():\n    raise RuntimeError('new code is broken')\n"
    with pytest.raises(InstallError, match="healthcheck: new code is broken"):
        inst.update("demo", source=str(build(tmp_path, key, "0.2.0", [V1_SQL], backend=broken)))
    assert Lockfile.load(home / "skyloft.lock").modules["demo"].version == "0.1.0"


def test_downgrade_and_sdk_range_are_refused(tmp_path, key, installed, monkeypatch) -> None:
    _, inst = installed
    with pytest.raises(InstallError, match="not newer") as exc:
        inst.update("demo", source=str(build(tmp_path, key, "0.1.0", [V1_SQL], name="same")))
    assert "skyloft module rollback demo" in str(exc.value)
    # An artifact built for a future SDK: valid where it was packed, not here.
    with monkeypatch.context() as patch:
        patch.setattr("skyloft.core.manifest.SDK_VERSION", "9.0.0")
        source = write_module(
            tmp_path / "future",
            "demo",
            MINIMAL.replace('version = "0.1.0"', 'version = "0.3.0"').replace(
                'sdk = "^1.0"', 'sdk = "^9.0"'
            ),
        )
        future = pack(source, tmp_path / "future" / "dist", key)
    with pytest.raises(InstallError, match=r"verify: .*requires SDK \^9.0"):
        inst.update("demo", source=str(future))


def admin(_request):
    return Principal(id="ada", name="Ada", role=Role.ADMIN, auth="test")


def member(_request):
    return Principal(id="bob", name="Bob", role=Role.MEMBER, auth="test")


def test_shell_api_is_admin_only_and_restarts(tmp_path, key, installed, monkeypatch) -> None:
    home, _ = installed
    (home / "trust.toml").parent.mkdir(exist_ok=True)
    from skyloft.core.artifacts import add_trusted_key

    add_trusted_key(home / "trust.toml", "me", encode_public(key.public_key()))
    artifact = build(tmp_path, key, "0.2.0", [V1_SQL, V2_SQL])
    settings = settings_for(home, home / "modules")

    forbidden = TestClient(create_app(settings, principal_resolver=member)).post(
        "/api/system/modules/demo/update", json={}
    )
    assert forbidden.status_code == 403

    # Serve the artifact through the "registry" (the installer resolves the id there).
    monkeypatch.setattr(
        "skyloft.core.install.Installer._fetch",
        lambda self, source, version: (artifact, None, "registry:demo"),
    )
    kills: list[int] = []
    monkeypatch.setenv("SKYLOFT_SUPERVISED", "1")
    monkeypatch.setattr(restart, "DELAY_S", 0.0)
    monkeypatch.setattr(restart.os, "kill", lambda pid, sig: kills.append(sig))
    app = create_app(settings, principal_resolver=admin)
    client = TestClient(app)
    body = client.post("/api/system/modules/demo/update", json={"trust": "community"}).json()
    assert body["version"] == "0.2.0" and body["restart"] == "restarting"
    assert app.state.skyloft.restart_required == "updated demo 0.2.0"  # in /api/system/info

    again = client.post("/api/system/modules/demo/update", json={"trust": "community"})
    assert again.status_code == 409 and again.json()["code"] == "lifecycle_failed"
    assert "rollback" in again.json()["hint"]

    back = client.post("/api/system/modules/demo/rollback").json()
    assert back["version"] == "0.1.0"
    import time

    time.sleep(0.2)
    assert kills  # the supervisor brings the core back


def test_without_a_supervisor_the_restart_is_only_flagged(monkeypatch) -> None:
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.delenv("SKYLOFT_SUPERVISED", raising=False)
    monkeypatch.delenv("SKYLOFT_HOST_ROOT", raising=False)

    class Runtime:
        restart_required = None

    runtime = Runtime()
    assert restart.request_restart(runtime, "updated x") == "restart_required"
    assert runtime.restart_required == "updated x"
    monkeypatch.setenv("SKYLOFT_HOST_ROOT", "/srv/instance")  # a container of `skyloft start`
    assert restart.supervised()
