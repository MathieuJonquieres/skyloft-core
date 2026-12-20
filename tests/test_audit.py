"""P06-03: audit log with query and export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from skyloft.core.errors import SecretUnavailable
from skyloft.core.secrets import INSTANCE, KEY_ENV, module_scope
from tests.helpers import REPO, settings_for

SECRET_VALUE = "hunter2-not-in-the-log"


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)


def resolver(request) -> Principal:
    user = request.headers.get("x-user", "owner")
    people = {"owner": Principal(), "max": Principal(id="max", role=Role.MEMBER)}
    if user not in people:
        raise HTTPException(status_code=401, detail="no session")
    return people[user]


@pytest.fixture
def app(tmp_path: Path):
    return create_app(settings_for(tmp_path, REPO / "modules"), principal_resolver=resolver)


def test_mutating_route_produces_a_row(app) -> None:
    client = TestClient(app)
    client.post(
        "/api/m/hello/echo", json={"text": "body is never logged"}, headers={"x-user": "max"}
    )
    client.get("/api/m/hello/greeting")  # reads are not audited
    [row] = app.state.skyloft.audit.query()
    assert row["principal"] == "max" and row["role"] == "member"
    assert row["module"] == "hello"
    assert row["action"] == "POST /api/m/hello/echo"
    assert row["outcome"] == "ok" and row["status"] == 200
    assert "body is never logged" not in json.dumps(row)


def test_denied_and_core_routes(app) -> None:
    client = TestClient(app)
    client.put("/api/system/settings/module:hello", json={"repeat": 2}, headers={"x-user": "max"})
    client.put("/api/system/settings/module:hello", json={"repeat": 9})
    rows = app.state.skyloft.audit.query(module="core")
    assert [(r["principal"], r["outcome"], r["status"]) for r in rows] == [
        ("owner", "error", 422),
        ("max", "denied", 403),
    ]
    assert rows[0]["action"] == "PUT /api/system/settings/{scope}"
    assert rows[0]["target"] == "/api/system/settings/module:hello"


def test_secret_read_produces_a_row_without_the_value(app) -> None:
    secrets = app.state.skyloft.secrets
    secrets.set(module_scope("hello"), "api:key", SECRET_VALUE)
    assert secrets.get(module_scope("hello"), "api:key") == SECRET_VALUE
    with pytest.raises(SecretUnavailable):
        secrets.get(INSTANCE, "missing")
    rows = app.state.skyloft.audit.query(action="secret.")
    assert [(r["action"], r["outcome"], r["module"]) for r in rows] == [
        ("secret.read", "missing", "core"),
        ("secret.read", "ok", "hello"),
        ("secret.write", "ok", "hello"),
    ]
    assert rows[1]["target"] == "module:hello/api:key"
    assert SECRET_VALUE not in json.dumps(rows)


def test_query_filters_and_export(app) -> None:
    client = TestClient(app)
    client.post("/api/m/hello/echo", json={}, headers={"x-user": "max"})
    client.post("/api/m/hello/echo", json={})
    client.post("/api/m/hello/echo", json={}, headers={"x-user": "nobody"})

    entries = client.get("/api/system/audit", params={"principal": "max"}).json()["entries"]
    assert len(entries) == 1
    assert (
        client.get("/api/system/audit", params={"outcome": "denied"}).json()["entries"][0][
            "principal"
        ]
        == "anonymous"
    )

    export = client.get("/api/system/audit/export")
    assert export.headers["content-disposition"].endswith('filename="skyloft-audit.json"')
    rows = export.json()
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)  # oldest first
    assert len(rows) >= 3
