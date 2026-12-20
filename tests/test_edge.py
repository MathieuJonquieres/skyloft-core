"""P07-06: proxy awareness, security headers, CORS off, module assets, doctor transport."""

from __future__ import annotations

import urllib.error
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.doctor import check_transport, run
from skyloft.core.edge import ProxyHeadersMiddleware, parse_trusted, secure_context
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

PROXY = ("127.0.0.1", 40000)
FORWARDED = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "sky.example"}


def make_app(tmp_path: Path):
    return create_app(settings_for(tmp_path, modules_root(tmp_path)))


def test_forwarded_headers_from_the_proxy_are_honoured(tmp_path: Path) -> None:
    client = TestClient(make_app(tmp_path), client=PROXY)
    body = client.get("/api/health", headers=FORWARDED).json()
    assert body["scheme"] == "https"
    assert body["secure_context"] is True
    response = client.get("/api/health", headers=FORWARDED)
    assert response.headers["strict-transport-security"].startswith("max-age=")


def test_forwarded_headers_from_anyone_else_are_ignored(tmp_path: Path) -> None:
    client = TestClient(make_app(tmp_path), client=("203.0.113.9", 40000))
    response = client.get("/api/health", headers={**FORWARDED, "Host": "sky.example"})
    assert response.json() == {
        "status": "ok",
        "version": response.json()["version"],
        "scheme": "http",
        "secure_context": False,
    }
    assert "strict-transport-security" not in response.headers


def test_forwarded_for_names_the_real_client() -> None:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    def whoami(request: Request) -> JSONResponse:
        return JSONResponse({"client": request.client.host if request.client else None})

    inner = Starlette(routes=[Route("/", whoami)])
    app = ProxyHeadersMiddleware(inner, trusted="127.0.0.1,10.0.0.0/8")
    hops = {"X-Forwarded-For": "198.51.100.7, 10.0.0.2"}
    assert TestClient(app, client=PROXY).get("/", headers=hops).json()["client"] == "198.51.100.7"
    spoofed = TestClient(app, client=("203.0.113.9", 1)).get("/", headers=hops)
    assert spoofed.json()["client"] == "203.0.113.9"


def test_every_response_carries_the_security_headers(tmp_path: Path) -> None:
    client = TestClient(make_app(tmp_path))
    for path in ("/", "/api/health", "/api/nope", "/assets/missing.js"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "same-origin"
        assert headers["x-frame-options"] == "SAMEORIGIN"
    shell = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in shell and "frame-ancestors 'self'" in shell
    # Swagger keeps its CDN scripts: no CSP on the docs page.
    assert "content-security-policy" not in client.get("/api/docs").headers


def test_cors_is_off(tmp_path: Path) -> None:
    client = TestClient(make_app(tmp_path))
    origin = {"Origin": "https://evil.example"}
    assert "access-control-allow-origin" not in client.get("/api/health", headers=origin).headers
    preflight = client.options(
        "/api/system/info", headers={**origin, "Access-Control-Request-Method": "DELETE"}
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_module_bundle_is_served_from_its_namespace(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    manifest = (
        MINIMAL
        + '\n[ui]\nentry = "ui/dist/index.js"\nshared = ["react", "react-dom", "@skyloft/sdk"]\n'
    )
    path = write_module(root, "demo", manifest)
    dist = path / "ui" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.js").write_text("export default 1;\n")
    (dist / "chunk.3f2a9c1b.js").write_text("export const x = 2;\n")
    (tmp_path / "secret.txt").write_text("nope")
    client = TestClient(create_app(settings_for(tmp_path, root)))

    entry = client.get("/api/m/demo/ui/index.js")
    assert entry.status_code == 200
    assert entry.headers["cache-control"] == "no-cache"
    assert "javascript" in entry.headers["content-type"]
    chunk = client.get("/api/m/demo/ui/chunk.3f2a9c1b.js")
    assert chunk.headers["cache-control"] == "public, max-age=31536000, immutable"
    missing = client.get("/api/m/demo/ui/nope.js")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    escape = client.get("/api/m/demo/ui/..%2F..%2F..%2F..%2Fsecret.txt")
    assert escape.status_code == 404


def test_module_bundle_needs_a_principal(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    path = write_module(root, "demo")
    (path / "ui" / "dist").mkdir(parents=True)
    (path / "ui" / "dist" / "index.js").write_text("export default 1;\n")

    def nobody(_request):
        raise HTTPException(status_code=401, detail="no session")

    client = TestClient(create_app(settings_for(tmp_path, root), principal_resolver=nobody))
    assert client.get("/api/m/demo/ui/index.js").status_code == 401


def test_trusted_proxies_are_validated() -> None:
    assert parse_trusted("*") == ["*"]
    assert len(parse_trusted("127.0.0.1, ::1, 10.0.0.0/8")) == 3
    with pytest.raises(ValueError, match="hint:"):
        parse_trusted("proxy.local")


@pytest.mark.parametrize(
    ("scheme", "host", "secure"),
    [
        ("https", "sky.example", True),
        ("http", "localhost:8000", True),
        ("http", "127.0.0.1:8000", True),
        ("http", "[::1]:8000", True),
        ("http", "sky.example", False),
        ("http", "192.0.2.4:8000", False),
    ],
)
def test_secure_context(scheme: str, host: str, secure: bool) -> None:
    assert secure_context(scheme, host) is secure


def test_doctor_warns_on_plain_http() -> None:
    check = check_transport("http://sky.example", fetch=lambda _url: {"scheme": "http"})
    assert check.level == "warn"
    assert any("service worker" in item for item in check.details)
    assert "HTTPS" in (check.hint or "")
    assert run("http://sky.example", fetch=lambda _url: {"scheme": "http"})[1] == 1


def test_doctor_catches_an_untrusted_proxy() -> None:
    check = check_transport("https://sky.example", fetch=lambda _url: {"scheme": "http"})
    assert check.level == "warn"
    assert "SKYLOFT_TRUSTED_PROXIES" in (check.hint or "")


def test_doctor_is_clean_over_https_and_on_loopback() -> None:
    assert run("https://sky.example", fetch=lambda _url: {"scheme": "https"})[1] == 0
    assert run("http://127.0.0.1:8000", fetch=lambda _url: {"scheme": "http"})[1] == 0


def test_doctor_reports_an_unreachable_instance() -> None:
    def down(_url: str) -> dict[str, object]:
        raise urllib.error.URLError("connection refused")

    checks, code = run("https://sky.example", fetch=down)
    assert code == 2 and "unreachable" in checks[0].message


def test_doctor_cli_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("skyloft.core.doctor.fetch_json", lambda _url: {"scheme": "http"})
    result = CliRunner().invoke(cli, ["doctor", "--url", "http://sky.example"])
    assert result.exit_code == 1
    assert "[warn] transport: plain HTTP" in result.output
