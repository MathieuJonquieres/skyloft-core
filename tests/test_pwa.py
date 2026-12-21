"""P03-05: installable shell, shell-only service worker, offline banner, reload offer."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.shell import SHELL_DIR
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import modules_root, settings_for

WAIT_CONTROLLED = """async () => {
  await window.skyloftPwa;
  await navigator.serviceWorker.ready;
  return true;
}"""


def app_for(tmp_path: Path, web_dir: Path | None = None):
    settings = settings_for(tmp_path, modules_root(tmp_path))
    if web_dir is not None:
        settings = settings.model_copy(update={"web_dir": web_dir})
    return create_app(settings)


def test_manifest_and_icons(tmp_path: Path) -> None:
    client = TestClient(app_for(tmp_path))
    response = client.get("/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    sizes = {icon["sizes"] for icon in manifest["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert '<link rel="manifest" href="/manifest.webmanifest" />' in client.get("/").text


def test_worker_caches_the_shell_and_never_the_api(tmp_path: Path) -> None:
    client = TestClient(app_for(tmp_path))
    worker = client.get("/sw.js")
    assert worker.headers["cache-control"] == "no-cache"
    assert "javascript" in worker.headers["content-type"]
    precache = json.loads(worker.text.split("const SHELL = ", 1)[1].split(";", 1)[0])
    assets = sorted(p.name for p in (SHELL_DIR / "assets").iterdir())
    assert precache == ["/", *(f"/assets/{name}" for name in assets)]
    assert "url.pathname.startsWith('/api/')) return" in worker.text
    assert "skipWaiting" in worker.text and "'activate'" in worker.text


def test_a_shell_change_is_a_new_build(tmp_path: Path) -> None:
    web = tmp_path / "web"
    shutil.copytree(SHELL_DIR, web)
    client = TestClient(app_for(tmp_path, web))
    before = client.get("/sw.js").text
    (web / "assets" / "extra.0123abcd.js").write_text("export {};\n")
    after = client.get("/sw.js").text
    assert before != after
    assert before.split("const BUILD = ", 1)[1][:16] != after.split("const BUILD = ", 1)[1][:16]


def test_installable_and_offline_shows_a_banner(tmp_path: Path) -> None:
    with live_server(app_for(tmp_path)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        assert page.evaluate(WAIT_CONTROLLED)
        cdp = page.context.new_cdp_session(page)
        errors = cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]
        assert errors == []
        manifest = cdp.send("Page.getAppManifest")
        assert manifest.get("errors", []) == []

        page.reload()  # now controlled by the worker
        expect(page.locator("[data-offline]")).to_be_hidden()
        page.context.set_offline(True)
        page.reload()
        expect(page.locator("h1")).to_have_text("Skyloft")  # the cached shell
        expect(page.locator("[data-offline]")).to_be_visible()
        expect(page.locator("[data-status]")).to_contain_text("unreachable")
        page.context.set_offline(False)


def test_a_new_build_is_offered_never_swapped(tmp_path: Path) -> None:
    web = tmp_path / "web"
    shutil.copytree(SHELL_DIR, web)
    with live_server(app_for(tmp_path, web)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        page.evaluate(WAIT_CONTROLLED)
        page.reload()
        page.evaluate(WAIT_CONTROLLED)
        page.evaluate("window.marker = 'same page'")

        (web / "assets" / "extra.0123abcd.js").write_text("export {};\n")
        page.evaluate("async () => (await navigator.serviceWorker.getRegistration()).update()")
        banner = page.locator("[data-update]")
        expect(banner).to_be_visible(timeout=10_000)
        assert page.evaluate("window.marker") == "same page"  # not reloaded behind our back

        with page.expect_navigation():
            banner.locator("button").click()
        assert page.evaluate("window.marker") is None
        expect(page.locator("[data-update]")).to_be_hidden()
