"""P07-01: streaming and Range pass-through, guarded and same-origin."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import modules_root, settings_for, write_module

GB = 1024**3

MODULE = """
[module]
id = "media"
name = "Media"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module streaming files."

[entry]
runtime = "python"
backend = "backend.main:register"

[access]
"media:read" = "guest"
"""

BACKEND = """
import asyncio

from skyloft.sdk import APIRouter, permission, stream_response

router = APIRouter()
CTX = {}


@router.get("/files/{name:path}")
@permission("media:read")
def file(name: str, download: bool = False):
    return CTX["ctx"].file_response(name, inline=not download)


@router.get("/generated")
@permission("media:read")
def generated():
    async def produce():
        for i in range(3):
            yield f"chunk{i};".encode()
    return stream_response(produce(), media_type="text/plain", filename="report é.txt")


@router.get("/stalled")
@permission("media:read")
def stalled():
    async def produce():
        yield b"first;"
        await asyncio.sleep(5)
        yield b"never"
    return stream_response(produce(), idle_timeout=0.1)


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    root = modules_root(tmp_path)
    write_module(root, "media", MODULE, BACKEND)
    app = create_app(settings_for(tmp_path, root))
    state = tmp_path / "state" / "modules" / "media"
    with (state / "movie.mp4").open("wb") as handle:  # sparse 1 GB file
        handle.truncate(GB)
        handle.seek(GB - 4)
        handle.write(b"END!")
    (state / "notes.txt").write_text("0123456789", encoding="utf-8")
    return TestClient(app)


def test_seek_in_a_1gb_video_reads_only_the_window(client) -> None:
    started = time.perf_counter()
    response = client.get("/api/m/media/files/movie.mp4", headers={"Range": f"bytes={GB - 4}-"})
    assert time.perf_counter() - started < 2
    assert response.status_code == 206
    assert response.content == b"END!"
    assert response.headers["content-range"] == f"bytes {GB - 4}-{GB - 1}/{GB}"
    assert response.headers["content-length"] == "4"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["x-request-id"]  # went through every middleware


def test_full_and_partial_reads(client) -> None:
    full = client.get("/api/m/media/files/notes.txt")
    assert full.status_code == 200 and full.text == "0123456789"
    assert full.headers["etag"] and full.headers["last-modified"]
    assert full.headers["content-disposition"].startswith("inline;")
    part = client.get("/api/m/media/files/notes.txt", headers={"Range": "bytes=2-4"})
    assert part.status_code == 206 and part.text == "234"
    multi = client.get("/api/m/media/files/notes.txt", headers={"Range": "bytes=0-1,8-9"})
    assert multi.status_code == 206
    assert multi.headers["content-type"].startswith("multipart/byteranges")


def test_unsatisfiable_range_is_416(client) -> None:
    response = client.get("/api/m/media/files/notes.txt", headers={"Range": "bytes=50-60"})
    assert response.status_code == 416
    assert response.headers["content-range"] == "bytes */10"


def test_download_disposition_and_traversal(client) -> None:
    response = client.get("/api/m/media/files/notes.txt", params={"download": "true"})
    assert response.headers["content-disposition"].startswith("attachment;")
    assert client.get("/api/m/media/files/../../core.db").status_code == 404
    assert client.get("/api/m/media/files/%2e%2e/%2e%2e/core.db").status_code == 404
    assert client.get("/api/m/media/files/missing.bin").status_code == 404


def test_generated_stream_and_utf8_filename(client) -> None:
    response = client.get("/api/m/media/generated")
    assert response.text == "chunk0;chunk1;chunk2;"
    disposition = response.headers["content-disposition"]
    assert (
        disposition.startswith("attachment;")
        and "filename*=utf-8''report%20%C3%A9.txt" in disposition
    )
    assert response.headers["cache-control"] == "no-store"


def test_stalled_producer_ends_the_body(client) -> None:
    started = time.perf_counter()
    response = client.get("/api/m/media/stalled")
    assert response.content == b"first;"
    assert time.perf_counter() - started < 2


def test_streams_stay_guarded(tmp_path: Path) -> None:
    from fastapi import HTTPException

    def nobody(_request):
        raise HTTPException(status_code=401, detail="no session")

    root = modules_root(tmp_path)
    write_module(root, "media", MODULE, BACKEND)
    client = TestClient(create_app(settings_for(tmp_path, root), principal_resolver=nobody))
    assert client.get("/api/m/media/generated").status_code == 401
