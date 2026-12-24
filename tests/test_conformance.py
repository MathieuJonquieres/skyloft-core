"""P09-03: fixtures that behave like real modules, the conformance kit, every transition."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.contracts import ContractCallError, devices
from skyloft.core.artifacts import Keyring, pack
from skyloft.core.install import Installer, InstallError
from skyloft.core.lockfile import Lockfile
from skyloft.testing import assert_conforms, check_provider
from tests.helpers import settings_for

FIXTURES = Path(__file__).parent / "fixtures" / "modules"


def instance(tmp_path: Path, *names: str) -> TestClient:
    root = tmp_path / "modules"
    root.mkdir()
    for name in names:
        shutil.copytree(FIXTURES / name, root / name)
    return TestClient(create_app(settings_for(tmp_path, root)))


@pytest.fixture
def stack(tmp_path: Path) -> TestClient:
    return instance(tmp_path, "fake-devices", "fake-ai", "fake-chat")


def test_happy_path_through_three_modules(stack: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DEVICES_MODE", "happy")
    states = {m["id"]: m["state"] for m in stack.get("/api/system/modules").json()["modules"]}
    assert states == {"fake-devices": "ok", "fake-ai": "ok", "fake-chat": "ok"}
    assert stack.get("/api/m/fake-ai/models").json() == {
        "models": ["echo@alpha", "echo@beta"],
        "degraded": [],
    }
    answer = stack.post("/api/m/fake-chat/ask", json={"text": "hello skyloft"}).json()
    assert answer == {"model": "echo@alpha", "answer": "hello skyloft"}


def test_provider_down_is_a_clean_503(stack: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DEVICES_MODE", "down")
    models = stack.get("/api/m/fake-ai/models")
    assert models.status_code == 503
    assert models.json()["code"] == "unreachable" and models.json()["hint"] == "retry later"
    asked = stack.post("/api/m/fake-chat/ask", json={"text": "hi"})
    assert asked.status_code == 503 and "request_id" in asked.json()
    assert stack.get("/api/health").status_code == 200


def test_a_slow_machine_is_skipped_not_waited_for(stack: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DEVICES_MODE", "timeout")
    monkeypatch.setenv("FAKE_DEVICES_DELAY", "1.5")
    started = time.monotonic()
    body = stack.get("/api/m/fake-ai/models").json()
    assert time.monotonic() - started < 1.2
    assert body == {"models": ["echo@alpha"], "degraded": ["beta: timeout"]}


def test_partial_facts_degrade_one_machine(stack: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DEVICES_MODE", "partial")
    assert stack.get("/api/m/fake-ai/models").json() == {
        "models": ["echo@alpha"],
        "degraded": ["beta: unknown"],
    }


def test_crash_and_container_fixtures(tmp_path: Path) -> None:
    client = instance(tmp_path, "crash", "container-fake", "fake-devices")
    modules = {m["id"]: m for m in client.get("/api/system/modules").json()["modules"]}
    assert modules["crash"]["state"] == "failed"
    assert "register() exploded" in modules["crash"]["error"]
    assert modules["container-fake"]["state"] == "ok"  # proxied; the container may come later
    assert modules["fake-devices"]["state"] == "ok"
    assert client.get("/api/health").status_code == 200


def test_consumer_without_its_provider_fails_alone(tmp_path: Path) -> None:
    client = instance(tmp_path, "fake-chat")
    module = client.get("/api/system/modules").json()["modules"][0]
    assert module["state"] == "failed" and "ai.inference" in module["error"]


# -- the kit ---------------------------------------------------------------------


def _load_inventory():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fixture_fake_devices", FIXTURES / "fake-devices" / "backend" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Inventory()


def test_fixture_providers_conform(monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DEVICES_MODE", "happy")
    assert_conforms("devices.inventory", _load_inventory())


def test_the_kit_reports_what_is_wrong() -> None:
    class Leaky:
        def list(self, caller):
            return [devices.Machine("a", "A")]

        def get(self, machine_id, caller):
            return {"a": devices.Machine("a", "A")}[machine_id]  # KeyError leaks

        def probe(self, machine_id, caller, *, force=False):
            if machine_id != "a":
                raise ContractCallError("nope", "wrong code")
            return devices.DeviceFacts("a", "x")

        def action(self, machine_id, action, caller):
            pass

    problems = check_provider("devices.inventory", Leaky())
    assert (
        "devices.inventory.get: raised KeyError instead of ContractCallError('unknown_machine')"
        in problems
    )
    assert "devices.inventory.probe: raised code 'nope', expected 'unknown_machine'" in problems
    with pytest.raises(AssertionError, match="2 problem"):
        assert_conforms("devices.inventory", Leaky())

    class Incomplete:
        def list(self, caller):
            return []

    assert (
        "missing ['action', 'get', 'probe']" in check_provider("devices.inventory", Incomplete())[0]
    )

    class NoCaller:
        def send(self):  # forgot the notification parameter
            return None

    assert check_provider("notifications.transport", NoCaller()) == [
        "notifications.transport.send: missing parameter(s) ['notification']"
    ]
    assert "unknown contract" in check_provider("nope.nope", object())[0]


# -- lifecycle transitions ---------------------------------------------------------


def test_every_lifecycle_transition(tmp_path: Path) -> None:
    key = Ed25519PrivateKey.generate()
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    home = tmp_path / "home"
    inst = Installer(
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        keyring=ring,
    )

    def artifact(name: str, version: str | None = None) -> str:
        source = tmp_path / "src" / f"{name}-{version or 'base'}"
        shutil.copytree(FIXTURES / name, source / name)
        if version:
            toml = source / name / "module.toml"
            toml.write_text(
                toml.read_text().replace('version     = "1.0.0"', f'version     = "{version}"')
            )
        return str(pack(source / name, source / "dist", key))

    # absent → installed
    inst.install(artifact("fake-devices"))
    inst.install(artifact("fake-ai"))
    assert set(Lockfile.load(home / "skyloft.lock").modules) == {"fake-ai", "fake-devices"}
    # installed → running (and the core keeps the lock without drift)
    app = create_app(settings_for(home, home / "modules"))
    assert {m.module_id: m.state.value for m in app.state.skyloft.registry.all()} == {
        "fake-ai": "ok",
        "fake-devices": "ok",
    }
    # installed → updated → rolled back
    inst.update("fake-devices", source=artifact("fake-devices", "1.1.0"))
    assert Lockfile.load(home / "skyloft.lock").modules["fake-devices"].version == "1.1.0"
    inst.rollback("fake-devices")
    assert Lockfile.load(home / "skyloft.lock").modules["fake-devices"].version == "1.0.0"
    # uninstall refused while a consumer exists, then in order
    from skyloft.core.install import uninstall

    paths = {
        "modules_root": home / "modules",
        "state_root": home / "state",
        "lock_path": home / "skyloft.lock",
    }
    with pytest.raises(InstallError, match="skyloft module uninstall fake-ai"):
        uninstall("fake-devices", **paths)
    uninstall("fake-ai", **paths)
    uninstall("fake-devices", purge=True, **paths)
    assert Lockfile.load(home / "skyloft.lock").modules == {}
