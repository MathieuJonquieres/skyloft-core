"""P07-03: public routes and rate limiting."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.core.ratelimit import RateLimiter
from tests.helpers import modules_root, write_module

MODULE = """
[module]
id = "share"
name = "Share"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with share links."

[entry]
runtime = "python"
backend = "backend.main:register"

[public]
paths = {paths}
"""

BACKEND = """
from skyloft.sdk import APIRouter, HTTPException, permission

router = APIRouter()
TOKENS = {"good-token": "holiday.jpg"}


@router.get("/s/{token}")
def shared(token: str):
    # Public: the module validates its own token.
    if token not in TOKENS:
        raise HTTPException(status_code=404, detail="unknown link")
    return {"file": TOKENS[token]}


@router.get("/private")
@permission("share:admin")
def private():
    return {"secret": True}


def register(ctx):
    return router
"""


def nobody(_request):
    raise HTTPException(status_code=401, detail="no session")


def make_client(tmp_path: Path, paths: str = '["/s/{token}"]', **limits) -> TestClient:
    root = modules_root(tmp_path)
    write_module(root, "share", MODULE.replace("{paths}", paths), BACKEND)
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning", **limits
    )
    return TestClient(create_app(settings, principal_resolver=nobody))


def test_public_link_works_with_no_session(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    assert client.get("/api/m/share/s/good-token").json() == {"file": "holiday.jpg"}
    assert client.get("/api/m/share/s/bad").status_code == 404
    assert client.get("/api/m/share/private").status_code == 401  # the rest stays guarded


def test_same_token_is_throttled(tmp_path: Path) -> None:
    client = make_client(tmp_path, public_rate_per_minute=3)
    statuses = [client.get("/api/m/share/s/good-token").status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    refused = client.get("/api/m/share/s/good-token")
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.json()["detail"]["code"] == "rate_limited"
    # Another token has its own bucket.
    assert client.get("/api/m/share/s/other").status_code == 404


def test_undeclared_public_path_fails_the_module(tmp_path: Path) -> None:
    client = make_client(tmp_path, paths='["/share/{token}"]')
    module = client.app.state.skyloft.registry.get("share")
    assert module.state.value == "failed"
    assert "public.paths" in module.error and "hint: use the exact route pattern" in module.error


def test_public_path_must_be_absolute(tmp_path: Path) -> None:
    client = make_client(tmp_path, paths='["s/{token}"]')
    assert "must start with '/'" in client.app.state.skyloft.registry.get("share").error


def test_principal_rate_limit(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning",
        principal_rate_per_minute=2,
    )  # fmt: skip
    client = TestClient(create_app(settings))
    statuses = [client.get("/api/system/info").status_code for _ in range(3)]
    assert statuses == [200, 200, 429]


def test_bucket_refills_over_time() -> None:
    now = [0.0]
    limiter = RateLimiter(60, burst=1, clock=lambda: now[0])
    assert limiter.hit("k") == 0
    assert limiter.hit("k") == pytest.approx(1.0)
    now[0] = 1.0
    assert limiter.hit("k") == 0
