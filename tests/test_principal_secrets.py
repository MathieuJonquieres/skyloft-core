"""P06-05: the principal in handlers, jobs and sockets; user secrets; key rotation; expiry."""

from __future__ import annotations

import base64
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.core.authz import Principal, Role
from skyloft.core.db import migrate_core
from skyloft.core.doctor import check_secrets
from skyloft.core.errors import SecretScopeError
from skyloft.core.secrets import (
    KEY_FILE,
    SecretStore,
    SecretStoreError,
    load_key,
    module_scope,
    rotate_master_key,
)
from tests.helpers import modules_root, write_module

MANIFEST = """
[module]
id = "demo"
name = "Demo"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Principal and user secrets."

[entry]
runtime = "python"
backend = "backend.main:register"

[permissions]
secrets = ["token"]

[[jobs]]
id = "act"

[access]
"demo:read" = "guest"
"demo:write" = "member"
"""

BACKEND = """
from skyloft.sdk import APIRouter, Forbidden, WebSocket, permission

router = APIRouter()
CTX = {}


@router.get("/whoami")
@permission("demo:read")
def whoami():
    ctx = CTX["ctx"]
    return {"id": ctx.principal.id, "at_register": CTX["at_register"]}


@router.post("/act")
@permission("demo:read")
def act():
    return {"job": CTX["ctx"].enqueue("act")}


@router.post("/token")
@permission("demo:read")
def save(body: dict):
    CTX["ctx"].set_user_secret("token", body["value"])
    return {"ok": True}


@router.get("/token")
@permission("demo:read")
def read():
    return {"value": CTX["ctx"].user_secret("token")}


@router.websocket("/ws")
@permission("demo:read")
async def ws(socket: WebSocket):
    await socket.accept()
    ctx = CTX["ctx"]
    try:
        ctx.require("demo:write")
        await socket.send_json({"id": ctx.principal.id, "write": True})
    except Forbidden:
        await socket.send_json({"id": ctx.principal.id, "write": False})
    await socket.close()


def register(ctx):
    CTX["ctx"] = ctx
    CTX["at_register"] = ctx.principal

    @ctx.job("act")
    def act_job(job):
        who = ctx.require("demo:write", job.principal)
        return {"by": who.id}

    return router
"""

PEOPLE = {
    "owner": Principal(),
    "max": Principal(id="max", name="Max", role=Role.MEMBER, auth="session"),
    "eve": Principal(id="eve", name="Eve", role=Role.MEMBER, auth="session"),
    "gus": Principal(id="gus", name="Gus", role=Role.GUEST, auth="session"),
}


def resolver(connection):
    return PEOPLE[connection.query_params.get("user") or connection.headers.get("x-user", "owner")]


@pytest.fixture
def client(tmp_path: Path):
    root = modules_root(tmp_path)
    write_module(root, "demo", MANIFEST, BACKEND)
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning"
    )
    with TestClient(create_app(settings, principal_resolver=resolver)) as client:
        yield client


def as_(user: str) -> dict[str, str]:
    return {"x-user": user}


def wait_job(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.app.state.skyloft.jobs.get(job_id)
        if job["state"] in {"done", "failed"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_ctx_principal_in_a_handler_and_none_outside(client) -> None:
    assert client.get("/api/m/demo/whoami", headers=as_("max")).json() == {
        "id": "max",
        "at_register": None,
    }


def test_a_job_checks_the_permission_of_whoever_queued_it(client) -> None:
    job = wait_job(client, client.post("/api/m/demo/act", headers=as_("max")).json()["job"])
    assert job["state"] == "done" and job["result"] == {"by": "max"}
    assert job["principal"]["id"] == "max"

    refused = client.post("/api/m/demo/act", headers=as_("gus")).json()["job"]
    job = wait_job(client, refused)  # a denial fails at once: no retry
    assert job["state"] == "failed" and job["attempts"] == 1
    assert "permission 'demo:write' denied for 'gus'" in job["last_error"]


def test_a_socket_checks_a_permission_for_its_principal(client) -> None:
    with client.websocket_connect("/api/m/demo/ws?user=max") as ws:
        assert ws.receive_json() == {"id": "max", "write": True}
    with client.websocket_connect("/api/m/demo/ws?user=gus") as ws:
        assert ws.receive_json() == {"id": "gus", "write": False}


def test_user_secrets_are_per_user_with_accounts(client) -> None:
    client.post("/api/m/demo/token", json={"value": "max-token"}, headers=as_("max"))
    client.post("/api/m/demo/token", json={"value": "eve-token"}, headers=as_("eve"))
    assert client.get("/api/m/demo/token", headers=as_("max")).json() == {"value": "max-token"}
    assert client.get("/api/m/demo/token", headers=as_("eve")).json() == {"value": "eve-token"}
    secrets = client.app.state.skyloft.secrets
    assert {i.scope for i in secrets.list()} == {"user:max:module:demo", "user:eve:module:demo"}
    rows = client.app.state.skyloft.audit.query(module="core")  # user scopes audit as core
    assert any(r["principal"] == "max" and r["action"] == "secret.write" for r in rows)


def test_trusted_mode_falls_back_to_the_module_scope(client) -> None:
    client.post("/api/m/demo/token", json={"value": "instance"}, headers=as_("owner"))
    secrets = client.app.state.skyloft.secrets
    assert secrets.get(module_scope("demo"), "token") == "instance"
    ctx = client.app.state.skyloft.registry.get("demo")
    assert ctx.state == "ok"


def test_undeclared_user_secret_is_refused(client) -> None:
    ctx = client.app.state.skyloft.registry.get("demo")
    assert ctx.state == "ok"
    module_ctx = __import__("skyloft_mod_demo.backend.main", fromlist=["CTX"]).CTX["ctx"]
    with pytest.raises(SecretScopeError):
        module_ctx.user_secret("other")


def fresh(state: Path) -> Path:
    migrate_core(state)
    return state


def test_rotate_master_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SKYLOFT_SECRET_KEY", raising=False)
    state = fresh(tmp_path / "state")
    store = SecretStore.open(state)
    store.set(module_scope("demo"), "token", "s3cret")
    store.set("instance", "other", "x")
    old_key = load_key(state)

    assert rotate_master_key(state) == 2
    new_key = load_key(state)
    assert new_key != old_key and not (state / f"{KEY_FILE}.next").exists()
    assert SecretStore.open(state).get(module_scope("demo"), "token") == "s3cret"
    with pytest.raises(SecretStoreError, match="cannot be decrypted"):
        SecretStore(store.db_path, old_key).get(module_scope("demo"), "token")

    monkeypatch.setenv("SKYLOFT_SECRET_KEY", base64.b64encode(os.urandom(32)).decode())
    with pytest.raises(SecretStoreError, match="rotate it where it is defined"):
        rotate_master_key(state)


def test_rekey_is_all_or_nothing(tmp_path: Path) -> None:
    store = SecretStore.open(fresh(tmp_path / "state"))
    store.set("instance", "good", "1")
    SecretStore(store.db_path, os.urandom(32)).set("instance", "alien", "2")  # other key
    with pytest.raises(SecretStoreError, match="nothing was rotated"):
        store.rekey(os.urandom(32))
    assert store.get("instance", "good") == "1"


def test_doctor_reports_expiring_and_expired_secrets(tmp_path: Path) -> None:
    state = fresh(tmp_path / "state")
    store = SecretStore.open(state)
    assert check_secrets(state).level == "ok"
    store.set("instance", "soon", "x", expires_at=datetime.now(UTC) + timedelta(days=3))
    soon = check_secrets(state)
    assert soon.level == "warn" and "instance/soon: expires" in soon.render()
    store.set("instance", "gone", "x", expires_at=datetime.now(UTC) - timedelta(days=1))
    gone = check_secrets(state)
    assert gone.level == "error" and "1 expired, 1 expiring soon" in gone.render()
    assert "x" not in gone.details[0].split(":")[-1]  # never a value
