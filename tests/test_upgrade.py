"""P10-01: an instance on N boots on N+1 with its state intact, and can go back.

N is this code. N+1 is this code plus one more core migration, the shape of every future
release that touches the schema. Going back is the documented path: the core refuses a
newer database, the operator restores the snapshot taken before the upgrade.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import skyloft.core.db as db
from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.core.artifacts import Keyring, pack
from skyloft.core.authz import Principal, Role
from skyloft.core.backup import list_snapshots, read_manifest, restore
from skyloft.core.db import MODULE_DB, MigrationError, module_state_dir
from skyloft.core.doctor import run as doctor
from skyloft.core.install import Installer
from skyloft.core.lockfile import Lockfile
from skyloft.core.settings import module_scope
from skyloft.core.upgrade import core_schema
from skyloft.scaffold import new_module

OWNER = Principal(id="owner", name="Owner", role=Role.OWNER, auth="test")
FUTURE = "CREATE TABLE future_feature (id INTEGER PRIMARY KEY, note TEXT);\n"
NOTES = "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n"


def settings(home: Path) -> Settings:
    return Settings(home=home, log_level="warning")


def boot(home: Path) -> TestClient:
    return TestClient(create_app(settings(home), principal_resolver=lambda _r: OWNER))


def doctor_clean(home: Path, client: TestClient) -> None:
    s = settings(home)
    checks, code = doctor(
        "http://127.0.0.1:8000",
        fetch=lambda url: client.get(urlsplit(url).path).json(),
        state_root=s.state_root,
        lock_path=s.lock_path,
        modules_root=s.modules_root,
    )
    assert code == 0, "\n".join(c.render() for c in checks)


@pytest.fixture
def next_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Switch the running code to N+1: the shipped migrations plus one."""
    future = tmp_path / "migrations-next"
    shutil.copytree(db.CORE_MIGRATIONS, future)
    last = max(int(p.name[:4]) for p in future.glob("*.sql"))
    (future / f"{last + 1:04d}_future_feature.sql").write_text(FUTURE)

    def upgrade() -> int:
        monkeypatch.setattr(db, "CORE_MIGRATIONS", future)
        monkeypatch.setattr("skyloft.core.upgrade.CORE_MIGRATIONS", future)
        monkeypatch.setattr("skyloft.core.backup.CORE_MIGRATIONS", future)
        return last + 1

    def downgrade() -> None:
        monkeypatch.undo()

    return upgrade, downgrade, last


def make_instance_on_n(tmp_path: Path) -> Path:
    """A used instance: an installed module with rows, a secret, settings, an audit trail."""
    home = tmp_path / "home"
    source = new_module("notes", tmp_path / "src", template="tab-job").root
    (source / "backend" / "migrations").mkdir()
    (source / "backend" / "migrations" / "0001_notes.sql").write_text(NOTES)
    key = Ed25519PrivateKey.generate()
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    s = settings(home)
    Installer(
        modules_root=s.modules_root, state_root=s.state_root, lock_path=s.lock_path, keyring=ring
    ).install(str(pack(source, tmp_path / "dist", key)))

    with boot(home) as client:
        runtime = client.app.state.skyloft
        assert runtime.registry.get("notes").state == "ok"
        runtime.secrets.set(module_scope("notes"), "api-key", "s3cret")
        runtime.settings_registry.set(module_scope("notes"), {"label": "kept"})
        assert client.post("/api/m/notes/refresh").status_code == 200
        doctor_clean(home, client)
    with sqlite3.connect(module_state_dir(s.state_root, "notes") / MODULE_DB) as conn:
        conn.execute("INSERT INTO notes (body) VALUES ('written on N')")
    return home


def assert_state_intact(home: Path) -> None:
    s = settings(home)
    with boot(home) as client:
        runtime = client.app.state.skyloft
        assert runtime.registry.get("notes").state == "ok", runtime.registry.get("notes").error
        assert runtime.secrets.get(module_scope("notes"), "api-key") == "s3cret"
        assert runtime.settings_registry.get(module_scope("notes"))["label"] == "kept"
        assert client.get("/api/m/notes/status").status_code == 200
        doctor_clean(home, client)
    with sqlite3.connect(module_state_dir(s.state_root, "notes") / MODULE_DB) as conn:
        assert conn.execute("SELECT body FROM notes").fetchall() == [("written on N",)]
    assert "notes" in Lockfile.load(s.lock_path).modules


def test_upgrade_keeps_state_and_archives_it_first(tmp_path: Path, next_release) -> None:
    upgrade, _, last = next_release
    home = make_instance_on_n(tmp_path)
    s = settings(home)
    assert list_snapshots(s.backup_root) == []

    target = upgrade()
    assert core_schema(s.state_root).pending
    assert_state_intact(home)

    assert core_schema(s.state_root).current == target
    with sqlite3.connect(s.state_root / "core.db") as conn:
        conn.execute("SELECT * FROM future_feature").fetchall()
    snaps = list_snapshots(s.backup_root)
    assert len(snaps) == 1
    manifest = read_manifest(snaps[0])
    assert manifest["reason"] == f"pre-upgrade {last:04d}→{target:04d}"
    assert manifest["schemas"]["core"] == last

    assert_state_intact(home)  # a second start migrates nothing, archives nothing
    assert len(list_snapshots(s.backup_root)) == 1


def test_downgrade_is_refused_then_restored_from_the_pre_upgrade_snapshot(
    tmp_path: Path, next_release
) -> None:
    upgrade, downgrade, last = next_release
    home = make_instance_on_n(tmp_path)
    s = settings(home)
    upgrade()
    assert_state_intact(home)
    snapshot = list_snapshots(s.backup_root)[0]

    downgrade()  # the operator reinstalls N
    with pytest.raises(MigrationError) as exc:
        boot(home)
    assert "restore a backup taken with this version" in str(exc.value)
    checks, code = doctor(
        "http://127.0.0.1:8000",
        fetch=lambda _url: {"scheme": "http"},
        state_root=s.state_root,
    )
    schema = next(check for check in checks if check.name == "schema")
    assert code == 2 and "pre-upgrade snapshot" in schema.render()

    restore(snapshot, s.state_root, modules_root=s.modules_root)
    assert core_schema(s.state_root).current == last
    assert_state_intact(home)


def test_fresh_and_current_instances_take_no_snapshot(tmp_path: Path) -> None:
    home = tmp_path / "home"
    with boot(home):
        pass
    with boot(home):
        pass
    assert list_snapshots(settings(home).backup_root) == []
