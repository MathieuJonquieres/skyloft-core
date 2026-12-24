"""A broken module must degrade, never take the core down."""

from __future__ import annotations

from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import MINIMAL, REPO, modules_root, settings_for, write_module

PROVIDER = """
[module]
id = "{id}"
name = "{id}"
version = "0.1.0"
api = "1"
sdk = "^1.0"

[entry]
runtime = "python"
backend = "backend.main:register"
provider = "backend.main:provider"

[provides]
contracts = ["devices.inventory"]
"""

PROVIDER_BACKEND = """
provider = object()


def register(ctx):
    return None
"""


def app_for(tmp_path, modules_dir=None, **kwargs):
    return create_app(settings_for(tmp_path, modules_dir or modules_root(tmp_path)), **kwargs)


def module_state(client: TestClient, module_id: str) -> dict:
    modules = client.get("/api/system/modules").json()["modules"]
    return next(module for module in modules if module["id"] == module_id)


def test_reference_module_serves_its_routes(tmp_path):
    client = TestClient(app_for(tmp_path, REPO / "modules"))

    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/m/hello/greeting").json() == {"message": "hello from a module"}
    assert client.post("/api/m/hello/echo", json={"a": 1}).json() == {"echo": {"a": 1}}


def test_reference_module_gets_its_own_state_directory(tmp_path):
    app_for(tmp_path, REPO / "modules")

    assert (tmp_path / "state" / "modules" / "hello").is_dir()


def test_boots_without_any_module(tmp_path):
    client = TestClient(app_for(tmp_path))

    assert client.get("/api/health").status_code == 200
    body = client.get("/api/system/modules").json()
    assert body["modules"] == []
    assert body["tabs"] == []


def test_missing_contract_marks_the_module_failed(tmp_path):
    root = modules_root(tmp_path)
    write_module(
        root,
        "needs-devices",
        MINIMAL.replace('id = "demo"', 'id = "needs-devices"')
        + '\n[requires]\ncontracts = ["devices.inventory"]\n',
    )

    client = TestClient(app_for(tmp_path, root))
    module = module_state(client, "needs-devices")

    assert module["state"] == "failed"
    assert "contract 'devices.inventory' is not provided" in module["error"]
    assert "install a module" in module["error"]
    assert client.get("/api/m/needs-devices/ping").status_code == 404


def test_a_failing_healthcheck_does_not_kill_the_core(tmp_path):
    root = modules_root(tmp_path)
    write_module(
        root,
        "broken",
        MINIMAL.replace('id = "demo"', 'id = "broken"').replace(
            'backend = "backend.main:register"',
            'backend = "backend.main:register"\nhealth = "backend.main:health"',
        ),
        backend="""
        from skyloft.sdk import APIRouter

        router = APIRouter()


        @router.get("/ping")
        def ping():
            return {"ok": True}


        def health():
            raise RuntimeError("boom")


        def register(ctx):
            return router
        """,
    )

    client = TestClient(app_for(tmp_path, root))
    module = module_state(client, "broken")

    assert module["state"] == "failed"
    assert "boom" in module["error"]
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/m/broken/ping").status_code == 404


def test_directory_name_must_match_the_manifest_id(tmp_path):
    root = modules_root(tmp_path)
    write_module(root, "wrong-name")

    client = TestClient(app_for(tmp_path, root))
    module = module_state(client, "wrong-name")

    assert module["state"] == "failed"
    assert "does not match the directory name" in module["error"]


def test_contract_conflict_rejects_the_second_provider(tmp_path):
    root = modules_root(tmp_path)
    write_module(root, "a-provider", PROVIDER.format(id="a-provider"), PROVIDER_BACKEND)
    write_module(root, "b-provider", PROVIDER.format(id="b-provider"), PROVIDER_BACKEND)

    client = TestClient(app_for(tmp_path, root))

    assert module_state(client, "a-provider")["state"] == "ok"
    second = module_state(client, "b-provider")
    assert second["state"] == "failed"
    assert "already provided by 'a-provider'" in second["error"]


def test_unresolvable_backend_reference(tmp_path):
    root = modules_root(tmp_path)
    write_module(root, "demo", MINIMAL.replace("backend.main:register", "backend.main:missing"))

    client = TestClient(app_for(tmp_path, root))
    module = module_state(client, "demo")

    assert module["state"] == "failed"
    assert "does not resolve" in module["error"]


def test_container_module_without_upstream_fails_with_a_hint(tmp_path):
    root = modules_root(tmp_path)
    manifest = (
        MINIMAL.replace('id = "demo"', 'id = "boxed"')
        .replace('runtime = "python"', 'runtime = "container"')
        .replace('backend = "backend.main:register"', 'compose = "compose.yml"')
    )
    write_module(root, "boxed", manifest, backend=None)

    client = TestClient(app_for(tmp_path, root))
    module = module_state(client, "boxed")

    assert module["state"] == "failed"
    assert "[entry].upstream" in module["error"] and "app:8080" in module["error"]


def test_tab_descriptors_are_namespaced_by_module(tmp_path):
    client = TestClient(app_for(tmp_path, REPO / "modules"))

    tabs = client.get("/api/system/modules").json()["tabs"]
    hello = next(tab for tab in tabs if tab["module"] == "hello")

    assert hello["id"] == "hello:hello"
    assert hello["audience"] == "guest"
