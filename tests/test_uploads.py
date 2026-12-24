"""P07-02: central body limit and resumable uploads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.core.authz import Principal, Role
from skyloft.core.uploads import UploadError
from tests.helpers import modules_root, write_module

MODULE = """
[module]
id = "drop"
name = "Drop"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module receiving uploads."

[entry]
runtime = "python"
backend = "backend.main:register"

[access]
"drop:upload" = "member"
"drop:write" = "member"
"""

BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()
CTX = {}


@router.post("/finish/{upload_id}")
@permission("drop:write")
def finish(upload_id: str):
    path = CTX["ctx"].uploads.claim(upload_id, f"files/{upload_id}.bin")
    return {"size": path.stat().st_size}


@router.post("/echo")
@permission("drop:write")
async def echo(body: dict):
    return body


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""

PEOPLE = {
    "owner": Principal(),
    "max": Principal(id="max", role=Role.MEMBER),
    "eve": Principal(id="eve", role=Role.MEMBER),
    "gus": Principal(id="gus", role=Role.GUEST),
}


def resolver(request) -> Principal:
    user = request.headers.get("x-user", "owner")
    if user not in PEOPLE:
        raise HTTPException(status_code=401, detail="no session")
    return PEOPLE[user]


@pytest.fixture
def setup(tmp_path: Path):
    root = modules_root(tmp_path)
    write_module(root, "drop", MODULE, BACKEND)
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning",
        max_body_bytes=1000, upload_max_bytes=10_000, upload_chunk_max_bytes=4000,
    )  # fmt: skip
    app = create_app(settings, principal_resolver=resolver)
    return TestClient(app, headers={"x-user": "max"}), app, tmp_path / "state" / "uploads"


def new(client, size: int, **extra) -> dict:
    response = client.post(
        "/api/uploads", json={"module": "drop", "filename": "clip.mp4", "size": size, **extra}
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_body_over_the_limit_is_refused_before_reading(setup) -> None:
    client, _, _ = setup
    response = client.post(
        "/api/m/drop/echo", content=b"x" * 1001, headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert "resumable upload" in response.json()["hint"]
    assert client.post("/api/m/drop/echo", json={"ok": True}).json() == {"ok": True}


def test_chunked_body_is_cut_at_the_limit(setup) -> None:
    client, _, _ = setup

    def chunks():
        for _ in range(5):
            yield b"x" * 300

    response = client.post(
        "/api/m/drop/echo", content=chunks(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


def test_resumable_upload_end_to_end(setup) -> None:
    client, _, parts = setup
    data = bytes(range(256)) * 20  # 5120 bytes, more than one chunk allowed
    upload = new(client, len(data))
    assert upload["offset"] == 0

    first = client.patch(
        f"/api/uploads/{upload['id']}", content=data[:3000], headers={"Upload-Offset": "0"}
    )
    assert first.status_code == 200 and first.headers["upload-offset"] == "3000"

    # Connection lost: the client asks where to resume.
    head = client.head(f"/api/uploads/{upload['id']}")
    assert head.headers["upload-offset"] == "3000" and head.headers["upload-length"] == str(
        len(data)
    )

    stale = client.patch(
        f"/api/uploads/{upload['id']}", content=data[:10], headers={"Upload-Offset": "0"}
    )
    assert stale.status_code == 409 and stale.json()["offset"] == 3000

    last = client.patch(
        f"/api/uploads/{upload['id']}", content=data[3000:], headers={"Upload-Offset": "3000"}
    )
    assert last.json()["state"] == "complete"

    assert client.post(f"/api/m/drop/finish/{upload['id']}").json() == {"size": len(data)}
    stored = parts.parent / "modules" / "drop" / "files" / f"{upload['id']}.bin"
    assert stored.read_bytes() == data
    assert not (parts / f"{upload['id']}.part").exists()


def test_chunk_past_declared_size_is_refused_before_writing(setup) -> None:
    client, _, parts = setup
    upload = new(client, 100)
    response = client.patch(
        f"/api/uploads/{upload['id']}", content=b"x" * 101, headers={"Upload-Offset": "0"}
    )
    assert response.status_code == 413 and response.json()["code"] == "chunk_too_large"
    assert (parts / f"{upload['id']}.part").stat().st_size == 0


def test_chunk_over_the_chunk_cap_is_refused(setup) -> None:
    client, _, parts = setup
    upload = new(client, 9000)
    response = client.patch(
        f"/api/uploads/{upload['id']}", content=b"x" * 4001, headers={"Upload-Offset": "0"}
    )
    assert response.status_code == 413
    assert (parts / f"{upload['id']}.part").stat().st_size == 0


def test_create_checks_size_permission_and_quota(setup) -> None:
    client, app, _ = setup
    too_big = client.post("/api/uploads", json={"module": "drop", "filename": "a", "size": 10_001})
    assert too_big.status_code == 413 and too_big.json()["code"] == "upload_too_large"
    guest = client.post(
        "/api/uploads",
        json={"module": "drop", "filename": "a", "size": 1},
        headers={"x-user": "gus"},
    )
    assert guest.status_code == 403
    unknown = client.post("/api/uploads", json={"module": "nope", "filename": "a", "size": 1})
    assert unknown.status_code == 404
    app.state.skyloft.storage.set_limit("drop", "default", 50)
    over = client.post("/api/uploads", json={"module": "drop", "filename": "a", "size": 51})
    assert over.status_code == 413 and over.json()["code"] == "quota_exceeded"


def test_uploads_are_private_to_their_principal(setup) -> None:
    client, _, _ = setup
    upload = new(client, 10)
    other = client.patch(
        f"/api/uploads/{upload['id']}",
        content=b"x",
        headers={"Upload-Offset": "0", "x-user": "eve"},
    )
    assert other.status_code == 404


def test_incomplete_upload_cannot_be_claimed_and_expires(setup) -> None:
    client, app, parts = setup
    upload = new(client, 10)
    client.patch(f"/api/uploads/{upload['id']}", content=b"abc", headers={"Upload-Offset": "0"})
    uploads = app.state.skyloft.uploads
    with pytest.raises(UploadError, match="3 of 10 bytes received"):
        uploads.claim("drop", upload["id"], parts / "x.bin")
    assert uploads.purge_expired(now=datetime.now(UTC) + timedelta(days=2)) == 1
    assert not (parts / f"{upload['id']}.part").exists()
    assert client.head(f"/api/uploads/{upload['id']}").status_code == 404


@pytest.mark.parametrize("dest", ["../core.db", "../../outside.bin", "/etc/skyloft.bin"])
def test_claim_cannot_leave_the_module_state(setup, dest: str) -> None:
    from skyloft.core.db import module_state_dir
    from skyloft.core.uploads import ModuleUploads

    client, app, parts = setup
    upload = new(client, 3)
    client.patch(f"/api/uploads/{upload['id']}", content=b"abc", headers={"Upload-Offset": "0"})
    state = module_state_dir(parts.parent, "drop")
    uploads = ModuleUploads("drop", state, app.state.skyloft.uploads)
    with pytest.raises(UploadError) as exc:
        uploads.claim(upload["id"], dest)
    assert exc.value.code == "invalid_destination"
    assert uploads.claim(upload["id"], "files/ok.bin").read_bytes() == b"abc"


def test_a_hostile_filename_is_only_metadata(setup) -> None:
    client, _, parts = setup
    upload = new(client, 3, filename="../../../etc/passwd")
    client.patch(f"/api/uploads/{upload['id']}", content=b"abc", headers={"Upload-Offset": "0"})
    stored = [p for p in parts.rglob("*") if p.is_file()]
    assert stored and all(p.is_relative_to(parts) for p in stored)
    assert not any("passwd" in p.name for p in stored)
