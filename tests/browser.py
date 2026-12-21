"""Browser tests: a real core on a free port and a headless Chromium.

Skipped, never failed, when Playwright or a browser is missing, so ``pytest`` stays
green on a machine without one. Any cached Playwright Chromium is accepted, so a
version bump of the Python package does not force a 150 MB download.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

CACHE = Path.home() / ".cache" / "ms-playwright"


def _cached_chromium() -> str | None:
    for pattern in (
        "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
        "chromium-*/chrome-linux64/chrome",
    ):
        found = sorted(CACHE.glob(pattern), reverse=True)
        if found:
            return str(found[0])
    return None


@contextmanager
def browser_page(**context: object) -> Iterator[object]:
    """A page; ``context`` goes to ``new_context`` (e.g. a phone ``viewport``)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception:
            executable = _cached_chromium()
            if executable is None:
                pytest.skip("no Chromium for Playwright (uv run playwright install chromium)")
            browser = playwright.chromium.launch(executable_path=executable)
        try:
            yield browser.new_context(**context).new_page()
        finally:
            browser.close()


@contextmanager
def live_server(app: object) -> Iterator[str]:
    import uvicorn

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("live server did not start within 10 s")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def page_expect():
    """Playwright's ``expect``: polls through the DOM, so the shell's CSP (no eval) holds."""
    return pytest.importorskip("playwright.sync_api").expect
