"""P10-04: release artifacts — a static registry that serves hello, the image, a clean tree."""

from __future__ import annotations

import functools
import importlib.util
import shutil
import threading
import tomllib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.artifacts import ArtifactError, Keyring, RegistryClient, pack, publish
from skyloft.core.install import Installer
from skyloft.testing import module_client
from tests.helpers import REPO


@pytest.fixture
def official():
    key = Ed25519PrivateKey.generate()
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    return key, ring


@pytest.fixture
def serve():
    servers = []

    def start(directory: Path) -> str:
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(directory))
        handler.log_message = lambda *args: None
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/registry.json"

    yield start
    for server in servers:
        server.shutdown()


def test_the_seed_registry_serves_hello(tmp_path: Path, official, serve) -> None:
    key, ring = official
    artifact = pack(REPO / "modules" / "hello", tmp_path / "dist", key)
    release = publish(artifact, tmp_path / "registry", ring)
    assert release.url == f"hello/hello-{release.version}.tar.gz"

    url = serve(tmp_path / "registry")
    home = tmp_path / "home"
    installer = Installer(
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        keyring=ring,
        registry=RegistryClient(url, home / "cache"),
    )
    report = installer.install("hello")
    assert (report.module, report.trust, report.source) == ("hello", "official", "registry:hello")
    with module_client(home / "modules" / "hello", role="guest") as client:
        assert client.module.state == "ok", client.module.error
        assert client.get("/api/m/hello/greeting").status_code == 200


def test_published_versions_are_immutable_and_signed(tmp_path: Path, official) -> None:
    key, ring = official
    first = pack(REPO / "modules" / "hello", tmp_path / "a", key)
    publish(first, tmp_path / "registry", ring)
    publish(first, tmp_path / "registry", ring)  # same bytes again: fine

    changed = tmp_path / "hello-changed"
    shutil.copytree(
        REPO / "modules" / "hello", changed, ignore=shutil.ignore_patterns("__pycache__")
    )
    (changed / "README.md").write_text("changed\n")
    other = pack(changed, tmp_path / "b", key)
    with pytest.raises(ArtifactError, match="already published with other bytes"):
        publish(other, tmp_path / "registry", ring)

    unsigned = pack(REPO / "modules" / "hello", tmp_path / "c", None)
    with pytest.raises(ArtifactError, match="unsigned"):
        publish(unsigned, tmp_path / "registry2", ring)
    assert publish(unsigned, tmp_path / "registry2", ring, allow_unsigned=True)


def test_cli_publish(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    artifact = pack(REPO / "modules" / "hello", tmp_path / "dist", None)
    runner = CliRunner()
    refused = runner.invoke(
        cli, ["registry", "publish", str(artifact), "--dir", str(tmp_path / "r")]
    )
    assert refused.exit_code == 1 and "hint:" in refused.output
    ok = runner.invoke(
        cli,
        ["registry", "publish", str(artifact), "--dir", str(tmp_path / "r"), "--allow-unsigned"],
    )
    assert ok.exit_code == 0, ok.output
    assert (tmp_path / "r" / "registry.json").is_file()


def test_the_image_runs_unprivileged_and_reports_health() -> None:
    dockerfile = (REPO / "Dockerfile").read_text()
    assert "uv sync --frozen --no-dev" in dockerfile
    assert "USER skyloft" in dockerfile and "HEALTHCHECK" in dockerfile
    assert "/api/health" in dockerfile
    ignored = (REPO / ".dockerignore").read_text().split()
    for path in (".git", "tests", "*.key", ".env"):
        assert path in ignored


def test_the_tree_holds_no_personal_data() -> None:
    spec = importlib.util.spec_from_file_location(
        "scan", REPO / "scripts" / "scan_personal_data.py"
    )
    scan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scan)
    assert scan.scan_tree() == []
    windows = "C:" + "\\\\Users\\\\someone\\\\x"
    home = "/ho" + "me/someone/x"
    tailnet = "box.tail1234" + ".ts.net"
    key = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    kinds = [kind for _, kind in scan.findings_in("\n".join([windows, home, tailnet, key]))]
    assert kinds == ["Windows user path", "home directory", "tailnet name", "private key"]
    assert scan.findings_in("100.101.102.103 and /home/<user> and 192.0.2.10") == []


def test_contributing_and_release_docs_exist() -> None:
    contributing = (REPO / "CONTRIBUTING.md").read_text()
    assert "scan_personal_data.py" in contributing and "authoring guide" in contributing
    assert "SKYLOFT_OFFICIAL_KEY" in (REPO / "docs" / "guides" / "releasing.md").read_text()


def test_the_release_notes_follow_the_tag() -> None:
    from skyloft import __version__

    spec = importlib.util.spec_from_file_location("notes", REPO / "scripts" / "release_notes.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = module.notes(f"v{__version__}")
    assert text and "](docs/" not in text  # a release page needs absolute links
    for tag in ("v0.0.1", __version__):
        with pytest.raises(SystemExit, match="hint: bump it"):
            module.notes(tag)


def test_the_release_stops_before_anything_is_public() -> None:
    text = (REPO / ".github" / "workflows" / "release.yml").read_text()
    public = text.index("docker/login-action")
    for step in (
        "release_notes.py",
        "pytest",
        "SKYLOFT_OFFICIAL_KEY is missing",
        "--trust official",
    ):
        assert 0 < text.index(step) < public, step


def test_the_source_archive_names_what_it_ships() -> None:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    names = config["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"]
    assert {"skyloft", "CHANGELOG.md"} <= set(names)
    assert all((REPO / name).exists() for name in names)


def test_packing_twice_gives_the_same_bytes(tmp_path: Path, official, monkeypatch) -> None:
    key, ring = official
    first = pack(REPO / "modules" / "hello", tmp_path / "a", key)
    monkeypatch.setattr("time.time", lambda: 4_000_000_000.0)
    again = pack(REPO / "modules" / "hello", tmp_path / "b", key)
    assert first.read_bytes() == again.read_bytes()
    publish(first, tmp_path / "registry", ring)
    publish(again, tmp_path / "registry", ring)  # the next core release does this
