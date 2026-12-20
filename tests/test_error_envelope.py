"""P07-05: every 4xx/5xx is {code, message, hint?, request_id}; never a traceback or HTML."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import modules_root, settings_for, write_module

MODULE = """
[module]
id = "oops"
name = "Oops"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module that fails."

[entry]
runtime = "python"
backend = "backend.main:register"
"""

BACKEND = """
from pydantic import BaseModel

from skyloft.sdk import APIRouter, ApiError, HTTPException, permission

router = APIRouter()


class Item(BaseModel):
    name: str
    size: int


@router.get("/crash")
@permission("oops:x")
def crash():
    raise RuntimeError("secret internal detail /etc/passwd")


@router.get("/typed")
@permission("oops:x")
def typed():
    raise ApiError(409, "already_exists", "a folder with that name exists", hint="pick another name", name="docs")


@router.get("/plain")
@permission("oops:x")
def plain():
    raise HTTPException(status_code=404, detail="no such note")


@router.post("/items")
@permission("oops:x")
def items(item: Item):
    return item


def register(ctx):
    return router
"""


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    root = modules_root(tmp_path)
    write_module(root, "oops", MODULE, BACKEND)
    return TestClient(create_app(settings_for(tmp_path, root)), raise_server_exceptions=False)


def check(response, status: int, code: str) -> dict:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["code"] == code and body["message"]
    assert body["request_id"] == response.headers["x-request-id"]
    assert "detail" not in body and "Traceback" not in response.text
    return body


def test_unhandled_module_exception_returns_the_envelope(client, caplog) -> None:
    body = check(
        client.get("/api/m/oops/crash", headers={"X-Request-ID": "trace-me"}), 500, "internal_error"
    )
    assert body["message"] == "unexpected error in module 'oops'" and body["module"] == "oops"
    assert "passwd" not in str(body)
    logged = [r for r in caplog.records if r.name == "skyloft.errors"]
    assert logged and logged[0].request_id == "trace-me" and logged[0].exc_info


def test_typed_error(client) -> None:
    body = check(client.get("/api/m/oops/typed"), 409, "already_exists")
    assert body["hint"] == "pick another name" and body["name"] == "docs"


def test_plain_http_exception(client) -> None:
    body = check(client.get("/api/m/oops/plain"), 404, "not_found")
    assert body["message"] == "no such note"


def test_validation_error(client) -> None:
    body = check(
        client.post("/api/m/oops/items", json={"name": "a", "size": "big"}), 422, "invalid_request"
    )
    assert body["errors"][0]["field"] == "size"
    assert body["message"].startswith("size:")


def test_unknown_api_route_and_missing_asset(client) -> None:
    check(client.get("/api/nope"), 404, "not_found")
    check(client.get("/assets/missing.0123abcd.js"), 404, "not_found")


def test_guard_and_body_limit_errors(client, tmp_path: Path) -> None:
    from fastapi import HTTPException

    from skyloft.core.authz import Principal, Role

    def guest(_request):
        return Principal(id="gus", role=Role.GUEST)

    root = modules_root(tmp_path)
    app = create_app(settings_for(tmp_path, root), principal_resolver=guest)
    denied = TestClient(app).get("/api/system/info")
    body = check(denied, 403, "forbidden")
    assert body["module"] == "core"

    def nobody(_request):
        raise HTTPException(status_code=401, detail="no session")

    anon = TestClient(create_app(settings_for(tmp_path, root), principal_resolver=nobody))
    check(anon.get("/api/system/info"), 401, "unauthorized")
    big = check(
        anon.post("/api/system/info", content=b"x" * (11 * 1024**2)), 413, "payload_too_large"
    )
    assert big["hint"].startswith("use a resumable upload")
