"""P07-08: a user's file opened from the shell's origin can never act as the user."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

BACKEND = """
from skyloft.sdk import APIRouter, stream_response

router = APIRouter()


def register(ctx):
    @router.get("/files/{name}")
    def file(name: str):
        return ctx.file_response(name)

    @router.get("/stream")
    def stream():
        return stream_response([b"<script>document.title='ran'</script>"], media_type="text/html",
                               filename="a.html", inline=True)

    return router
"""
PAGE = (
    "<!doctype html><title>safe</title><style>p { color: rgb(1, 2, 3) }</style>"
    "<p id='text'>hello</p><script>document.title = 'ran'</script>"
    "<img src='x' onerror=\"document.title = 'ran'\">"
)
SVG = "<svg xmlns='http://www.w3.org/2000/svg'><script>document.title = 'ran'</script></svg>"


@pytest.fixture
def app(tmp_path: Path):
    root = modules_root(tmp_path)
    write_module(root, "demo", MINIMAL, BACKEND)
    state = tmp_path / "state" / "modules" / "demo"
    state.mkdir(parents=True)
    (state / "page.html").write_text(PAGE, encoding="utf-8")
    (state / "drawing.svg").write_text(SVG, encoding="utf-8")
    (state / "paper.pdf").write_bytes(b"%PDF-1.4")
    (state / "notes.txt").write_text("plain", encoding="utf-8")
    return create_app(settings_for(tmp_path, root))


def test_every_served_file_is_sandboxed_except_pdf(app) -> None:
    client = TestClient(app)
    for path in ("files/page.html", "files/drawing.svg", "files/notes.txt", "stream"):
        response = client.get(f"/api/m/demo/{path}")
        assert response.status_code == 200
        csp = response.headers["content-security-policy"]
        assert "sandbox" in csp and "allow-" not in csp and "script-src" not in csp
        assert "default-src 'none'" in csp
        assert response.headers["x-content-type-options"] == "nosniff"
    # Browsers refuse to open their PDF viewer in a sandbox; it is isolated on its own.
    pdf = client.get("/api/m/demo/files/paper.pdf")
    assert pdf.headers["content-type"] == "application/pdf"
    assert "content-security-policy" not in pdf.headers


def test_a_partial_read_keeps_the_sandbox(app) -> None:
    part = TestClient(app).get("/api/m/demo/files/page.html", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and "sandbox" in part.headers["content-security-policy"]


def test_an_uploaded_page_opened_inline_runs_no_script(app) -> None:
    with live_server(app) as url, browser_page() as page:
        page.goto(f"{url}/api/m/demo/files/page.html")
        page_expect()(page.locator("#text")).to_have_text("hello")
        page.wait_for_load_state("networkidle")
        assert page.title() == "safe"
        # The page's own style still applies: it is readable, only inert.
        page_expect()(page.locator("#text")).to_have_css("color", "rgb(1, 2, 3)")
        page.goto(f"{url}/api/m/demo/files/drawing.svg")
        page.wait_for_load_state("networkidle")
        assert page.title() != "ran"
