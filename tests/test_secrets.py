"""P04-02: encrypted secret store, scoped by module."""

from __future__ import annotations

import base64
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.db import connect, migrate_core
from skyloft.core.errors import SecretUnavailable
from skyloft.core.secrets import (
    INSTANCE,
    KEY_ENV,
    SecretStore,
    SecretStoreError,
    load_key,
    module_scope,
)
from tests.helpers import modules_root, settings_for, write_module

VALUE = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> SecretStore:
    state = tmp_path / "state"
    migrate_core(state)
    return SecretStore.open(state)


def test_round_trip_and_overwrite(store: SecretStore) -> None:
    store.set(INSTANCE, "smtp", VALUE)
    assert store.get(INSTANCE, "smtp") == VALUE
    store.set(INSTANCE, "smtp", "new")
    assert store.get(INSTANCE, "smtp") == "new"
    assert [i.name for i in store.list()] == ["smtp"]


def test_no_plaintext_on_disk(store: SecretStore, tmp_path: Path) -> None:
    store.set(module_scope("demo"), "ssh:host", VALUE)
    for file in (tmp_path / "state").iterdir():
        assert VALUE.encode() not in file.read_bytes(), file.name


def test_scope_isolation(store: SecretStore) -> None:
    store.set(module_scope("a"), "token", VALUE)
    with pytest.raises(SecretUnavailable, match="hint: skyloft secret set token --module b"):
        store.get(module_scope("b"), "token")


def test_record_moved_to_another_scope_does_not_decrypt(store: SecretStore) -> None:
    store.set(module_scope("a"), "token", VALUE)
    conn = connect(store.db_path)
    conn.execute("UPDATE secrets SET scope = ? WHERE scope = ?", (module_scope("b"), "module:a"))
    conn.close()
    with pytest.raises(SecretStoreError, match="tampered") as err:
        store.get(module_scope("b"), "token")
    assert VALUE not in str(err.value)


def test_tampered_ciphertext_is_detected(store: SecretStore) -> None:
    store.set(INSTANCE, "k", VALUE)
    conn = connect(store.db_path)
    blob = bytearray(conn.execute("SELECT ciphertext FROM secrets").fetchone()[0])
    blob[0] ^= 0xFF
    conn.execute("UPDATE secrets SET ciphertext = ?", (bytes(blob),))
    conn.close()
    with pytest.raises(SecretStoreError, match="cannot be decrypted"):
        store.get(INSTANCE, "k")


def test_wrong_key_is_detected(store: SecretStore) -> None:
    store.set(INSTANCE, "k", VALUE)
    other = SecretStore(store.db_path, os.urandom(32))
    with pytest.raises(SecretStoreError, match="wrong master key"):
        other.get(INSTANCE, "k")


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")
def test_key_file_is_created_0600_and_reused(tmp_path: Path) -> None:
    key = load_key(tmp_path)
    path = tmp_path / "secrets.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_key(tmp_path) == key


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")
def test_readable_key_file_is_refused(tmp_path: Path) -> None:
    load_key(tmp_path)
    (tmp_path / "secrets.key").chmod(0o644)
    with pytest.raises(SecretStoreError, match="chmod 600"):
        load_key(tmp_path)


def test_key_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = os.urandom(32)
    monkeypatch.setenv(KEY_ENV, base64.b64encode(key).decode())
    assert load_key(tmp_path) == key
    assert not (tmp_path / "secrets.key").exists()
    monkeypatch.setenv(KEY_ENV, "not-a-key")
    with pytest.raises(SecretStoreError, match="hint: generate one"):
        load_key(tmp_path)


def test_expiry_listing(store: SecretStore) -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    store.set(INSTANCE, "late", "x", expires_at=now + timedelta(days=60))
    store.set(INSTANCE, "soon", "x", expires_at=now + timedelta(days=3))
    store.set(INSTANCE, "gone", "x", expires_at=now - timedelta(days=1))
    store.set(INSTANCE, "never", "x")
    due = store.expiring(timedelta(days=14), now=now)
    assert [i.name for i in due] == ["gone", "soon"]
    assert due[0].expired(now) and not due[1].expired(now)


def test_purge_removes_one_scope(store: SecretStore) -> None:
    store.set(module_scope("a"), "x", "1")
    store.set(module_scope("b"), "x", "2")
    assert store.purge(module_scope("a")) == 1
    assert [i.scope for i in store.list()] == ["module:b"]


SECRET_MODULE = """
[module]
id = "vault"
name = "Demo"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module."

[entry]
runtime = "python"
backend = "backend.main:register"

[permissions]
secrets = ["ssh:*"]
"""

SECRET_BACKEND = """
from skyloft.sdk import APIRouter, SecretScopeError, SecretUnavailable, permission

router = APIRouter()
CTX = {}


@router.get("/read")
@permission("vault:read")
def read(name: str):
    try:
        return {"status": "ok", "length": len(CTX["ctx"].secret(name))}
    except SecretScopeError:
        return {"status": "scope"}
    except SecretUnavailable:
        return {"status": "missing"}


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


# A distinct id: module packages are cached in sys.modules across tests.
def test_module_reads_only_its_declared_scope(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "vault", SECRET_MODULE, SECRET_BACKEND)
    app = create_app(settings_for(tmp_path, root))
    store: SecretStore = app.state.skyloft.secrets
    store.set(module_scope("vault"), "ssh:host", VALUE)
    store.set(module_scope("other"), "ssh:other", "not yours")
    store.set(INSTANCE, "ssh:instance", "not yours either")
    store.set(module_scope("vault"), "github:pat", "out of the declared patterns")

    client = TestClient(app)

    def read(name: str) -> dict[str, object]:
        return client.get("/api/m/vault/read", params={"name": name}).json()

    assert read("ssh:host") == {"status": "ok", "length": len(VALUE)}
    assert read("ssh:other") == {"status": "missing"}
    assert read("ssh:instance") == {"status": "missing"}
    assert read("github:pat") == {"status": "scope"}


def test_cli_set_list_rm_never_prints_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["secret", "set", "pat", "-m", "github", "--expires", "2027-12-15", "--stdin"],
        input=VALUE + "\n",
    )
    assert result.exit_code == 0, result.output
    listing = runner.invoke(cli, ["secret", "list"])
    assert "module:github" in listing.output and "2027-12-15" in listing.output
    assert VALUE not in listing.output
    assert SecretStore.open(tmp_path / "state").get(module_scope("github"), "pat") == VALUE
    assert runner.invoke(cli, ["secret", "rm", "pat", "-m", "github"]).exit_code == 0
    assert runner.invoke(cli, ["secret", "rm", "pat", "-m", "github"]).exit_code == 1
