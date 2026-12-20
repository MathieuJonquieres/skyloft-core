"""P06-04: one request id across response, logs and audit; module id on every line."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.logs import JsonFormatter, TextFormatter
from tests.helpers import modules_root, settings_for, write_module

MODULE = """
[module]
id = "talky"
name = "Talky"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module that logs."

[entry]
runtime = "python"
backend = "backend.main:register"
"""

BACKEND = """
import logging

from skyloft.sdk import APIRouter, permission

router = APIRouter()
log = logging.getLogger("talky.inner")  # not under skyloft.modules: context still applies


@router.post("/say")
@permission("talky:say")
async def say():
    log.warning("saying something")
    return {"ok": True}


@router.post("/sync-say")
@permission("talky:say")
def sync_say():
    log.warning("saying from a thread")
    return {"ok": True}


def register(ctx):
    return router
"""


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    root = modules_root(tmp_path)
    write_module(root, "talky", MODULE, BACKEND)
    return TestClient(create_app(settings_for(tmp_path, root)))


@pytest.mark.parametrize("path", ["/api/m/talky/say", "/api/m/talky/sync-say"])
def test_one_id_across_response_logs_and_audit(client, caplog, path: str) -> None:
    caplog.set_level(logging.INFO)
    response = client.post(path)
    request_id = response.headers["x-request-id"]
    assert len(request_id) == 16

    inner = [r for r in caplog.records if r.name == "talky.inner"]
    assert inner and inner[0].request_id == request_id
    assert inner[0].module_id == "talky"

    access = [r for r in caplog.records if r.name == "skyloft.access"]
    assert access[-1].request_id == request_id
    assert access[-1].duration_ms >= 0 and access[-1].status == 200

    [row] = client.app.state.skyloft.audit.query(module="talky")
    assert row["request_id"] == request_id


def test_incoming_id_is_kept_when_sane(client) -> None:
    assert (
        client.get("/api/health", headers={"X-Request-ID": "edge-42"}).headers["x-request-id"]
        == "edge-42"
    )
    bad = client.get("/api/health", headers={"X-Request-ID": "x" * 65 + "\n"})
    assert bad.headers["x-request-id"] != "x" * 65 and len(bad.headers["x-request-id"]) == 16


def test_formatters() -> None:
    record = logging.LogRecord("skyloft.access", logging.INFO, __file__, 1, "GET /x 200", (), None)
    record.request_id, record.module_id, record.duration_ms = "abc", "talky", 1.5
    assert TextFormatter().format(record).endswith("| request_id=abc module=talky duration_ms=1.5")
    data = json.loads(JsonFormatter().format(record))
    assert data["request_id"] == "abc" and data["module"] == "talky"
    assert data["duration_ms"] == 1.5 and data["message"] == "GET /x 200"
