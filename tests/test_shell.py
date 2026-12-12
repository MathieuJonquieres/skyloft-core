"""P03-01: the shell is served by the core, same origin, without CORS (ADR-013)."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from tests.helpers import REPO, settings_for


def client(tmp_path: Path, web_dir: Path | None = None) -> TestClient:
    settings = settings_for(tmp_path, REPO / "modules")
    if web_dir is not None:
        settings = settings.model_copy(update={"web_dir": web_dir})
    return TestClient(create_app(settings))


def test_root_serves_the_shell_without_cors(tmp_path):
    response = client(tmp_path).get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>Skyloft</title>" in response.text
    assert response.headers["cache-control"] == "no-cache"
    assert "access-control-allow-origin" not in response.headers


def test_the_shell_is_public_for_a_guest(tmp_path):
    def guest(_request):
        return Principal(id="guest", name="Guest", role=Role.GUEST, auth="test")

    app = create_app(settings_for(tmp_path, REPO / "modules"), principal_resolver=guest)

    assert TestClient(app).get("/").status_code == 200


def test_history_fallback_serves_the_shell(tmp_path):
    response = client(tmp_path).get("/settings/general")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>Skyloft</title>" in response.text


def test_referenced_hashed_assets_are_served_and_immutable(tmp_path):
    shell = client(tmp_path)
    html = shell.get("/").text
    referenced = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)

    assert referenced, "index.html must reference at least one asset"
    for path in referenced:
        response = shell.get(path)
        assert response.status_code == 200, path
        assert "immutable" in response.headers["cache-control"], path


def test_an_unhashed_asset_is_revalidated(tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<title>Skyloft</title>", encoding="utf-8")
    (web / "assets" / "plain.js").write_text("export {};", encoding="utf-8")

    response = client(tmp_path, web).get("/assets/plain.js")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_unknown_api_path_is_json_not_the_shell(tmp_path):
    response = client(tmp_path).get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert "Skyloft" not in response.text


def test_a_missing_asset_is_a_404_not_the_shell(tmp_path):
    response = client(tmp_path).get("/assets/missing.0123abcd.js")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")


def test_asset_traversal_is_refused(tmp_path):
    response = client(tmp_path).get("/assets/..%2F..%2Fpyproject.toml")

    assert response.status_code == 404


def test_a_missing_shell_index_fails_with_a_hint(tmp_path):
    empty = tmp_path / "empty-web"
    empty.mkdir()

    try:
        client(tmp_path / "instance", empty)
    except RuntimeError as error:
        assert "hint:" in str(error)
    else:  # pragma: no cover - the assertion is the point
        raise AssertionError("a missing shell index must fail at startup")
