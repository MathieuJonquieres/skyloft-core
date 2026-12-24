"""P07-07: readiness, optional metrics, and the principal on every log line."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.core.authz import Principal, Role
from skyloft.core.logs import JsonFormatter, TextFormatter
from tests.helpers import MINIMAL, modules_root, write_module

LOGGING_BACKEND = """
import logging

from skyloft.sdk import APIRouter, permission

router = APIRouter()
log = logging.getLogger("demo.inner")


@router.get("/ping")
@permission("demo:read")
def ping():
    log.info("pinged")
    return {"ok": True}


def register(ctx):
    return router
"""
MEMBER = Principal(id="max", name="Max", role=Role.MEMBER, auth="test")


def make(tmp_path: Path, resolver=None, **settings) -> TestClient:
    root = modules_root(tmp_path)
    write_module(root, "demo", MINIMAL + '\n[access]\n"demo:read" = "member"\n', LOGGING_BACKEND)
    write_module(
        root, "broken", MINIMAL.replace('id = "demo"', 'id = "broken"'), "raise RuntimeError('x')\n"
    )
    config = Settings(
        home=tmp_path,
        modules_dir=root,
        state_dir=tmp_path / "state",
        log_level="warning",
        **settings,
    )
    return TestClient(create_app(config, principal_resolver=resolver))


def nobody(_request):
    raise HTTPException(status_code=401, detail="no session")


def test_ready_is_public_and_counts_modules_without_naming_them(tmp_path: Path) -> None:
    with make(tmp_path, resolver=nobody) as client:
        response = client.get("/api/system/ready")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ready": True,
        "checks": {"database": "ok", "jobs": "ok", "scheduler": "ok"},
        "modules": {"ok": 1, "failed": 1},
    }
    assert "broken" not in response.text


def test_not_ready_without_workers_or_database(tmp_path: Path) -> None:
    client = make(tmp_path)  # no lifespan: workers never started
    response = client.get("/api/system/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["jobs"] == "stopped"

    with make(tmp_path / "b") as client:
        client.app.state.skyloft.db_path = tmp_path  # a directory: sqlite cannot open it
        response = client.get("/api/system/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["database"].startswith("error")


def test_metrics_are_off_by_default(tmp_path: Path) -> None:
    with make(tmp_path) as client:
        response = client.get("/api/system/metrics")
    assert response.status_code == 404
    assert response.json()["hint"] == "set SKYLOFT_METRICS=true"


def test_metrics_when_enabled_are_operator_only(tmp_path: Path) -> None:
    with make(tmp_path, metrics=True) as client:
        client.get("/api/health")
        text = client.get("/api/system/metrics").text
    assert 'skyloft_http_requests_total{status="2xx"}' in text
    assert 'skyloft_modules{state="failed"} 1' in text
    assert "skyloft_uptime_seconds" in text

    with make(tmp_path / "m", resolver=lambda _r: MEMBER, metrics=True) as client:
        assert client.get("/api/system/metrics").status_code == 403


def test_every_line_of_a_request_names_the_principal(tmp_path: Path, caplog) -> None:
    with make(tmp_path, resolver=lambda _r: MEMBER) as client:
        caplog.set_level(logging.INFO)  # after create_app, which sets the configured level
        assert client.get("/api/m/demo/ping").status_code == 200
    [inner] = [r for r in caplog.records if r.name == "demo.inner"]
    assert inner.principal_id == "max"
    assert "principal=max" in TextFormatter().format(inner)
    assert '"principal": "max"' in JsonFormatter().format(inner)
    access = [r for r in caplog.records if r.name == "skyloft.access"][-1]
    assert "principal=max" in TextFormatter().format(access)
