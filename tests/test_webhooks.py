"""P07-04: webhook signature helper."""

from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.webhooks import ModuleWebhooks, ReplayCache, WebhookRefused, sign
from tests.helpers import modules_root, settings_for, write_module

SECRET = "whsec-test"
BODY = b'{"event":"push"}'


@pytest.fixture
def hooks(tmp_path: Path) -> ModuleWebhooks:
    migrate_core(tmp_path / "state")
    return ModuleWebhooks("hooks", ReplayCache(core_db_path(tmp_path / "state")))


def refused(fn, *args, **kwargs) -> str:
    with pytest.raises(WebhookRefused) as err:
        fn(*args, **kwargs)
    assert err.value.status_code == 401
    assert err.value.detail == {"code": "invalid_signature", "message": "signature refused"}
    return err.value.reason


def test_valid_signature_is_accepted_once(hooks: ModuleWebhooks) -> None:
    header = sign(SECRET, BODY)
    hooks.verify(SECRET, BODY, header)
    assert refused(hooks.verify, SECRET, BODY, header) == "replayed"


def test_altered_payload_or_wrong_secret(hooks: ModuleWebhooks) -> None:
    header = sign(SECRET, BODY)
    assert refused(hooks.verify, SECRET, BODY + b" ", header) == "signature mismatch"
    assert refused(hooks.verify, "other", BODY, header) == "signature mismatch"


def test_stale_or_future_timestamp(hooks: ModuleWebhooks) -> None:
    now = time.time()
    old = sign(SECRET, BODY, int(now) - 301)
    assert refused(hooks.verify, SECRET, BODY, old, now=now) == "timestamp outside the window"
    future = sign(SECRET, BODY, int(now) + 301)
    assert refused(hooks.verify, SECRET, BODY, future, now=now) == "timestamp outside the window"


@pytest.mark.parametrize("header", [None, "", "garbage", "t=abc,v1=00", "t=1"])
def test_malformed_headers(hooks: ModuleWebhooks, header) -> None:
    refused(hooks.verify, SECRET, BODY, header)


def test_replay_survives_a_restart(tmp_path: Path, hooks: ModuleWebhooks) -> None:
    header = sign(SECRET, BODY)
    hooks.verify(SECRET, BODY, header)
    restarted = ModuleWebhooks("hooks", ReplayCache(hooks.replay.db_path))
    assert refused(restarted.verify, SECRET, BODY, header) == "replayed"
    other_module = ModuleWebhooks("else", ReplayCache(hooks.replay.db_path))
    other_module.verify(SECRET, BODY, header)  # namespaces are per module


def test_github_scheme(hooks: ModuleWebhooks) -> None:
    signature = "sha256=" + hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
    hooks.verify_github(SECRET, BODY, signature, "delivery-1")
    assert (
        refused(hooks.verify_github, SECRET, BODY, signature, "delivery-1") == "replayed delivery"
    )
    assert (
        refused(hooks.verify_github, SECRET, b"{}", signature, "delivery-2") == "signature mismatch"
    )
    assert refused(hooks.verify_github, SECRET, BODY, signature.removeprefix("sha256="), "d3")


MODULE = """
[module]
id = "hooks"
name = "Hooks"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module receiving webhooks."

[entry]
runtime = "python"
backend = "backend.main:register"

[public]
paths = ["/incoming"]
"""

BACKEND = """
from fastapi import Request

from skyloft.sdk import APIRouter

router = APIRouter()
CTX = {}


@router.post("/incoming")
async def incoming(request: Request):
    body = await request.body()
    CTX["ctx"].webhooks.verify("whsec-test", body, request.headers.get("x-skyloft-signature"))
    return {"accepted": True}


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


def test_public_webhook_route(tmp_path: Path) -> None:
    def nobody(_request):
        raise HTTPException(status_code=401, detail="no session")

    root = modules_root(tmp_path)
    write_module(root, "hooks", MODULE, BACKEND)
    client = TestClient(create_app(settings_for(tmp_path, root), principal_resolver=nobody))
    header = sign(SECRET, BODY)
    ok = client.post("/api/m/hooks/incoming", content=BODY, headers={"x-skyloft-signature": header})
    assert ok.json() == {"accepted": True}
    replay = client.post(
        "/api/m/hooks/incoming", content=BODY, headers={"x-skyloft-signature": header}
    )
    assert replay.status_code == 401
    altered = client.post(
        "/api/m/hooks/incoming", content=b"{}", headers={"x-skyloft-signature": sign(SECRET, BODY)}
    )
    assert altered.status_code == 401
