"""Install and remove modules from the shell: an admin, signed modules, known keys only."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.artifacts import Keyring, add_trusted_key, encode_public, pack, publish
from skyloft.core.authz import Principal, Role
from skyloft.core.lockfile import Lockfile
from tests.browser import browser_page, live_server
from tests.helpers import BACKEND_OK, MINIMAL, settings_for, write_module

PROVIDES = """
[provides]
contracts = ["files.storage@1.0"]
"""
REQUIRES = """
[requires]
contracts = ["files.storage@^1.0", "services.registry"]
"""


def manifest(module_id: str, extra: str = "", version: str = "0.1.0") -> str:
    text = MINIMAL.replace('"demo"', f'"{module_id}"').replace('"0.1.0"', f'"{version}"')
    return text + extra


@pytest.fixture
def shop(tmp_path: Path, monkeypatch):
    """A registry on disk, a home that trusts one key, and how to publish to the first."""
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.delenv("SKYLOFT_SUPERVISED", raising=False)
    monkeypatch.delenv("SKYLOFT_HOST_ROOT", raising=False)
    home, registry = tmp_path / "home", tmp_path / "registry"
    (home / "modules").mkdir(parents=True)
    known, stranger = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    add_trusted_key(home / "trust.toml", "me", encode_public(known.public_key()))
    ring = Keyring()
    for key in (known, stranger):
        ring.add(key.public_key(), "community", "any")
    count = iter(range(1000))

    def put(module_id: str, extra="", *, version="0.1.0", key=known, backend=None, readme=None):
        source = write_module(
            tmp_path / f"src{next(count)}", module_id, manifest(module_id, extra, version),
            backend or BACKEND_OK.replace("demo:read", f"{module_id}:read"),
        )  # fmt: skip
        if readme:
            (source / "README.md").write_text(readme)
        publish(pack(source, source / "dist", key), registry, ring, allow_unsigned=True)

    def client(role: Role = Role.ADMIN) -> TestClient:
        settings = settings_for(home, home / "modules")
        settings.registry_url = (registry / "registry.json").as_uri()
        who = Principal(id="ada", name="Ada", role=role, auth="test")
        return TestClient(create_app(settings, principal_resolver=lambda _request: who))

    put.stranger = stranger
    return home, registry, put, client


def install(http: TestClient, *modules: str, trust: str = "community"):
    return http.post("/api/system/modules/install", json={"trust": trust, "modules": modules})


def remove(http: TestClient, *modules: str):
    return http.post("/api/system/modules/remove", json={"modules": modules})


def ids(found: list[dict]) -> list[str]:
    return [m["id"] for m in found]


def listed(http: TestClient) -> dict[str, dict]:
    return {m["id"]: m for m in http.get("/api/system/registry").json()["modules"]}


def test_the_registry_says_what_fits(shop) -> None:
    _, registry, put, client = shop
    put("notes")
    put("odd", key=put.stranger)
    put("plain", key=None)
    assert install(client(), "notes").status_code == 201
    put("notes", version="0.2.0")
    index = json.loads((registry / "registry.json").read_text())
    index["modules"]["broken"] = {"versions": {"nope": {}}}
    index["modules"]["vague"] = {"versions": {"1.0.0": {"url": "v", "sha256": "0", "size": []}}}
    index["modules"]["vague"]["versions"]["1.0.0"]["provides"] = 7
    # An index written before 1.2 has no words for its modules.
    old = index["modules"]["plain"]["versions"]["0.1.0"]
    index["modules"]["plain"]["versions"]["0.1.0"] = {k: old[k] for k in ("url", "sha256", "sdk")}
    (registry / "registry.json").write_text(json.dumps(index))

    found = listed(client())
    assert sorted(found) == ["notes", "odd", "plain", "vague"]
    assert found["notes"] == {
        "id": "notes", "name": "Demo", "description": "Test module.", "version": "0.2.0",
        "installed": "0.1.0", "update": True, "trust": "community", "health": "ok",
        "signer": found["notes"]["signer"], "previous": False, "also": [], "problems": [],
    }  # fmt: skip
    assert found["odd"]["trust"] is None and found["odd"]["signer"]
    assert found["plain"]["name"] == "plain" and found["plain"]["trust"] is None


# app → (library → storage), and storage is what two modules can do.
LIBRARY = """
[provides]
contracts = ["projects.workspace@1.0"]
[requires]
contracts = ["files.storage@^1.0"]
"""
APP = """
[requires]
contracts = ["projects.workspace@^1.0", "services.registry"]
"""


def chain(put) -> None:
    put("disk", PROVIDES)
    put("cloud", PROVIDES)
    put("library", LIBRARY)
    put("app", APP)


def test_everything_a_module_requires_is_shown_then_installed(shop) -> None:
    home, _, put, client = shop
    chain(put)
    http = client()
    assert listed(http)["app"]["also"] == ["cloud", "library"]
    url = "/api/system/modules/install"
    planned = http.get(f"{url}?module=app").json()
    assert [(m["id"], m["asked"]) for m in planned["modules"]] == [
        ("cloud", False), ("library", False), ("app", True),
    ]  # fmt: skip
    (choice,) = planned["choices"]
    assert (choice["contract"], choice["chosen"]) == ("files.storage", "cloud")
    assert ids(choice["modules"]) == ["cloud", "disk"]
    chosen = http.get(f"{url}?module=app&prefer=disk").json()
    assert ids(chosen["modules"]) == ["disk", "library", "app"]
    about = http.get("/api/system/registry/app").json()
    assert [(m["id"], m["direct"]) for m in about["requires"]] == [
        ("cloud", False), ("library", True),
    ]  # fmt: skip

    # Only what was accepted: an incomplete list installs nothing.
    refused = install(http, "app")
    assert refused.status_code == 409 and "also requires" in refused.json()["message"]
    assert list((home / "modules").iterdir()) == []

    assert install(http, "app", "disk", "library", "app").json()["modules"] == [
        "disk", "library", "app",
    ]  # fmt: skip
    after = client()
    found = listed(after)
    assert {m for m, about in found.items() if about["installed"]} == {"disk", "library", "app"}
    assert "same job" in found["cloud"]["problems"][0]
    library = after.get("/api/system/registry/library").json()
    assert ids(library["required_by"]) == ["app"] and library["also"] == []
    assert [(m["id"], m["installed"]) for m in library["requires"]] == [("disk", "0.1.0")]


def test_several_at_once_each_only_once(shop) -> None:
    home, _, put, client = shop
    chain(put)
    put("notes")
    put("reader", REQUIRES)
    assert install(client(), "notes").status_code == 201
    http = client()
    query = "module=reader&module=disk&module=notes&module=app&module=reader"
    planned = http.get(f"/api/system/modules/install?{query}").json()
    assert ids(planned["already"]) == ["notes"] and planned["choices"] == []
    assert ids(planned["modules"]) == ["disk", "reader", "library", "app"]
    done = install(http, "reader", "disk", "notes", "app", "library").json()
    assert done["modules"] == ["disk", "reader", "library", "app"]
    assert len(Lockfile.load(home / "skyloft.lock").modules) == 5

    # Removing: with what cannot work without them, only when that was accepted too.
    http = client()
    going = http.get("/api/system/modules/remove?module=disk&module=notes").json()["modules"]
    assert [(m["id"], m["asked"]) for m in going] == [
        ("app", False), ("notes", True), ("reader", False), ("library", False), ("disk", True),
    ]  # fmt: skip
    refused = remove(http, "disk", "notes")
    assert refused.status_code == 409 and "nothing was removed" in refused.json()["message"]
    assert len(listed(client())) == 6 and (home / "modules" / "notes").is_dir()
    assert remove(http, "disk", "notes", "library", "reader", "app", "disk").status_code == 200
    assert Lockfile.load(home / "skyloft.lock").modules == {}


def test_when_one_fails_none_stays(shop) -> None:
    home, _, put, client = shop
    put("disk", PROVIDES)
    put("library", LIBRARY)
    put("app", APP, backend="raise RuntimeError('boom')\n")
    http = client()
    answer = install(http, "disk", "library", "app")
    assert answer.status_code == 409 and "boom" in answer.json()["message"]
    assert [p.name for p in (home / "modules").iterdir()] == []
    assert Lockfile.load(home / "skyloft.lock").modules == {}
    assert not (home / "state" / "modules" / "disk").exists()


def test_the_readme_comes_from_the_registry(shop) -> None:
    home, registry, put, client = shop
    put("notes", readme="# Notes\n\nOld words.\n")
    put("notes", version="0.2.0", readme="# Notes\n\nNew words.\n")
    assert (registry / "notes" / "README.md").read_text().endswith("New words.\n")
    http = client()
    body = http.get("/api/system/registry/notes").json()
    assert "New words." in body["readme"] and body["size"] > 0
    write_module(home / "modules", "mine", manifest("mine"))
    (home / "modules" / "mine" / "README.md").write_text("Only here.")
    assert client().get("/api/system/registry/mine").json()["readme"] == "Only here."
    assert http.get("/api/system/registry/ghost").status_code == 404
    assert http.get("/api/system/registry/..%2Fsecret").status_code in (404, 422)


def test_install_then_remove_keeps_the_data(shop) -> None:
    home, _, put, client = shop
    put("notes")
    http = client()
    body = install(http, "notes").json()
    assert (body["modules"], body["restart"]) == (["notes"], "restart_required")
    assert "notes" in Lockfile.load(home / "skyloft.lock").modules
    loaded = client().get("/api/system/registry").json()["modules"]  # after the restart
    assert [(m["installed"], m["health"]) for m in loaded] == [("0.1.0", "ok")]

    state = home / "state" / "modules" / "notes"
    state.mkdir(parents=True, exist_ok=True)
    (state / "kept.txt").write_text("mine")
    http = client()
    assert remove(http, "notes").status_code == 200
    assert not (home / "modules" / "notes").exists()
    assert "notes" not in Lockfile.load(home / "skyloft.lock").modules
    assert (state / "kept.txt").read_text() == "mine"
    assert remove(http, "notes").status_code == 409


def test_what_is_refused(shop) -> None:
    home, _, put, client = shop
    put("notes")
    put("odd", key=put.stranger)
    put("plain", key=None)
    http = client()
    for module_id, trust, why in (
        ("notes", "official", "not allowed"),
        ("odd", "community", "does not match any trusted key"),
        ("plain", "community", "not signed"),
        ("ghost", "community", "no module ghost"),
    ):
        answer = install(http, module_id, trust=trust)
        assert answer.status_code == 409 and why in answer.json()["message"], module_id
    # A path is for the command line, never for the browser.
    assert install(http, "x.tar.gz").status_code == 422
    assert remove(http, ".previous").status_code == 422
    assert list((home / "modules").iterdir()) == []


def test_a_module_others_need_stays(shop) -> None:
    home, _, _, client = shop
    source = write_module(home / "modules", "disk", manifest("disk", PROVIDES))
    write_module(home / "modules", "reader", manifest("reader", REQUIRES))
    answer = remove(client(), "disk")
    assert answer.status_code == 409 and "reader" in answer.json()["message"]
    assert source.is_dir()


def test_two_modules_never_do_the_same_job(shop) -> None:
    home, _, put, client = shop
    write_module(home / "modules", "disk", manifest("disk", PROVIDES))
    put("cloud", PROVIDES)
    assert "same job" in listed(client())["cloud"]["problems"][0]
    answer = install(client(), "cloud")
    assert answer.status_code == 409 and "same job" in answer.json()["message"]


def test_members_neither_see_nor_change(shop) -> None:
    _, _, put, client = shop
    put("notes")
    http = client(Role.MEMBER)
    assert http.get("/api/system/registry").status_code == 403
    assert http.get("/api/system/registry/notes").status_code == 403
    assert install(http, "notes").status_code == 403
    assert remove(http, "notes").status_code == 403


def test_an_unreachable_registry_still_shows_what_is_installed(shop) -> None:
    home, _, _, client = shop
    write_module(home / "modules", "mine", manifest("mine"))
    body = client().get("/api/system/registry").json()
    assert "registry" in body["problem"] and body["restart_required"] is None
    (mine,) = body["modules"]
    assert (mine["id"], mine["installed"], mine["version"]) == ("mine", "0.1.0", None)


def test_the_deployed_core_restarts_even_with_a_page_open(tmp_path: Path) -> None:
    """Under `skyloft start`: the process ends by itself, the container starts it again."""
    write_module(tmp_path / "modules", "notes", manifest("notes"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ | {"SKYLOFT_HOME": str(tmp_path), "SKYLOFT_HOST_ROOT": str(tmp_path)}
    core = subprocess.Popen(
        [sys.executable, "-m", "skyloft", "serve", "--port", str(port)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(url + "/api/health", timeout=2).close()
                break
            except OSError:
                assert time.monotonic() < deadline and core.poll() is None
                time.sleep(0.1)
        page = urllib.request.urlopen(url + "/api/events?plain=true", timeout=30)
        remove = urllib.request.Request(
            url + "/api/system/modules/remove", data=b'{"modules": ["notes"]}',
            headers={"content-type": "application/json"},
        )  # fmt: skip

        with urllib.request.urlopen(remove, timeout=10) as answer:
            assert json.load(answer)["restart"] == "restarting"
        core.wait(timeout=15)
        page.close()
    finally:
        core.kill()
        core.wait()


def test_an_instance_tab_sits_above_the_inbox(tmp_path: Path) -> None:
    root = tmp_path / "modules"
    ui = (
        '\n[ui]\nentry = "ui/dist/index.js"\nshared = ["react", "react-dom", "@skyloft/sdk"]\n'
        'tabs = [{ id = "main", label = "Notes" }, '
        '{ id = "all", label = "Everything", group = "instance" }]\n'
    )
    path = write_module(root, "notes", manifest("notes", ui))
    (path / "ui" / "dist").mkdir(parents=True)
    (path / "ui" / "dist" / "index.js").write_text(
        "import { createElement } from 'react';\n"
        "export default ({ tab }) => createElement('p', { id: 'it' }, tab);\n"
    )
    with live_server(create_app(settings_for(tmp_path, root))) as url, browser_page() as page:
        page.goto(url + "/")
        page.wait_for_selector("[data-tools] a[data-tab='notes:all']")
        assert page.locator("[data-tabs] a").all_inner_texts() == ["Notes"]
        links = [t.strip() for t in page.locator("[data-tools] a").all_inner_texts()]
        assert links == ["Everything", "Inbox", "System", "Settings"]
        page.click("[data-tools] a[data-tab='notes:all']")
        page.wait_for_selector("#it")
        assert page.locator("[data-tools] a[aria-current]").count() == 1
