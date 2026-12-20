"""P05-03: websockets behind the guard."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from skyloft.core.guard import WS_FORBIDDEN, WS_REVOKED
from tests.helpers import modules_root, settings_for, write_module

MODULE = """
[module]
id = "term"
name = "Term"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with websockets."

[entry]
runtime = "python"
backend = "backend.main:register"

[access]
"term:use" = "member"
"""

BACKEND = """
from skyloft.sdk import APIRouter, WebSocket, WebSocketDisconnect, permission

router = APIRouter()


@router.websocket("/echo")
@permission("term:use")
async def echo(ws: WebSocket):
    await ws.accept()
    who = ws.state.principal.id
    try:
        while True:
            text = await ws.receive_text()
            await ws.send_text(f"{who}:{text}")
    except WebSocketDisconnect:
        pass


@router.websocket("/undeclared")
async def undeclared(ws: WebSocket):
    await ws.accept()
    await ws.send_text("operator only")
    await ws.close()


def register(ctx):
    return router
"""


def resolver_for(principals: dict[str, Principal]):
    def resolve(connection: Request) -> Principal:
        token = connection.headers.get("x-test-user") or connection.query_params.get("user")
        if token not in principals:
            raise HTTPException(status_code=401, detail="no session")
        return principals[token]

    return resolve


PEOPLE = {
    "owner": Principal(),
    "max": Principal(id="max", role=Role.MEMBER),
    "gus": Principal(id="gus", role=Role.GUEST),
}


@pytest.fixture
def app(tmp_path: Path):
    root = modules_root(tmp_path)
    write_module(root, "term", MODULE, BACKEND)
    return create_app(settings_for(tmp_path, root), principal_resolver=resolver_for(PEOPLE))


def test_member_can_open_and_principal_is_attached(app) -> None:
    client = TestClient(app)
    with client.websocket_connect("/api/m/term/echo?user=max") as ws:
        ws.send_text("hi")
        assert ws.receive_text() == "max:hi"
        assert app.state.skyloft.sockets.count("max") == 1
    assert app.state.skyloft.sockets.count() == 0


def test_anonymous_upgrade_is_refused(app) -> None:
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as err, client.websocket_connect("/api/m/term/echo"):
        pass
    assert err.value.code == WS_FORBIDDEN


def test_missing_permission_is_refused(app) -> None:
    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect) as err,
        client.websocket_connect("/api/m/term/echo?user=gus"),
    ):
        pass
    assert err.value.code == WS_FORBIDDEN
    assert "term:use" in err.value.reason


def test_undeclared_socket_is_operator_only(app) -> None:
    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/m/term/undeclared?user=max"),
    ):
        pass
    with client.websocket_connect("/api/m/term/undeclared?user=owner") as ws:
        assert ws.receive_text() == "operator only"


def test_revoked_session_closes_the_socket(app) -> None:
    sockets = app.state.skyloft.sockets
    with TestClient(app) as client, client.websocket_connect("/api/m/term/echo?user=max") as ws:
        ws.send_text("before")
        assert ws.receive_text() == "max:before"
        assert client.portal.call(sockets.revoke, "max") == 1
        with pytest.raises(WebSocketDisconnect) as err:
            ws.receive_text()
        assert err.value.code == WS_REVOKED
    assert sockets.count("max") == 0


def test_revoking_someone_else_leaves_the_socket_open(app) -> None:
    client = TestClient(app)
    with client.websocket_connect("/api/m/term/echo?user=max") as ws:
        assert asyncio.run(app.state.skyloft.sockets.revoke("gus")) == 0
        ws.send_text("still")
        assert ws.receive_text() == "max:still"


def test_http_routes_still_return_403_json(app) -> None:
    client = TestClient(app)
    response = client.get("/api/system/modules", headers={"x-test-user": "max"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"
