"""P04-06: services.registry in the core — per-caller endpoints, structured errors, orphans."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.config import Settings
from skyloft.contracts import Caller, ContractCallError
from skyloft.core.authz import Principal
from skyloft.core.doctor import check_services
from skyloft.core.errors import ManifestError
from skyloft.core.manifest import parse_manifest_text
from skyloft.core.services import CoreServicesRegistry, load_machines
from tests.helpers import modules_root, write_module

MACHINES = """
[machines.gpu-host]
label = "GPU workstation"

[[machines.gpu-host.addresses]]
kind  = "static"
value = "192.0.2.20"

[[machines.gpu-host.addresses]]
kind  = "tailscale"
value = "100.101.102.103"

[machines.gpu-host.ssh]
user = "operator"

[machines.gpu-host.services.ollama]
provider = "ai"

[machines.gpu-host.services.private]
provider = "ai"
exposure = "local"

[machines.gpu-host.services.metrics]
provider = "monitor"

[machines.nas]
[[machines.nas.addresses]]
kind  = "hostname"
value = "nas.example"
"""

AI = """
[module]
id = "ai"
name = "AI"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Declares the ollama service."

[entry]
runtime = "python"
backend = "backend.main:register"

[requires]
contracts = ["services.registry"]

[[services]]
id = "ollama"
label = "Ollama"
port = 11434

[[services]]
id = "private"
label = "Private"
port = 9000

[access]
"ai:read" = "guest"
"""

AI_BACKEND = """
from skyloft.sdk import APIRouter, ApiError, ContractCallError, Request, caller_from, permission

router = APIRouter()
CTX = {}


@router.get("/where")
@permission("ai:read")
def where(request: Request):
    registry = CTX["ctx"].contract("services.registry")
    try:
        endpoint = registry.resolve("gpu-host", "ai", "ollama", caller_from(request))
    except ContractCallError as exc:
        raise ApiError(503, exc.code, exc.message, hint=exc.hint, tried=exc.details.get("tried"))
    return {"url": endpoint.url}


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


def caller(network: str) -> Caller:
    return Caller(Principal(), network)  # type: ignore[arg-type]


def registry(
    tmp_path: Path, up: set[str], text: str = MACHINES
) -> tuple[CoreServicesRegistry, list]:
    path = tmp_path / "machines.toml"
    path.write_text(text)
    calls: list[tuple[str, int]] = []

    def probe(host: str, port: int, timeout: float) -> str | None:
        calls.append((host, port))
        return None if host in up else "timeout after 2s"

    manifest = parse_manifest_text(AI, tmp_path / "module.toml")
    return CoreServicesRegistry(path, lambda: {"ai": manifest}, probe=probe), calls


def test_lan_and_tailnet_callers_get_different_endpoints(tmp_path: Path) -> None:
    reg, _ = registry(tmp_path, up={"192.0.2.20", "100.101.102.103"})
    assert reg.resolve("gpu-host", "ai", "ollama", caller("lan")).url == "http://192.0.2.20:11434"
    assert (
        reg.resolve("gpu-host", "ai", "ollama", caller("tailnet")).url
        == "http://100.101.102.103:11434"
    )


def test_falls_back_to_the_next_candidate_and_caches_probes(tmp_path: Path) -> None:
    reg, calls = registry(tmp_path, up={"100.101.102.103"})
    assert reg.resolve("gpu-host", "ai", "ollama", caller("lan")).host == "100.101.102.103"
    reg.resolve("gpu-host", "ai", "ollama", caller("lan"))
    assert calls == [("192.0.2.20", 11434), ("100.101.102.103", 11434)]


def test_unreachable_names_every_candidate_tried(tmp_path: Path) -> None:
    reg, _ = registry(tmp_path, up=set())
    with pytest.raises(ContractCallError) as exc:
        reg.resolve("gpu-host", "ai", "ollama", caller("lan"))
    assert exc.value.code == "unreachable"
    assert [t["address"] for t in exc.value.details["tried"]] == ["192.0.2.20", "100.101.102.103"]
    assert all(t["reason"] == "timeout after 2s" for t in exc.value.details["tried"])
    assert "192.0.2.20:11434 timeout after 2s" in exc.value.message and exc.value.hint


@pytest.mark.parametrize(
    ("machine", "provider", "service", "code", "hint"),
    [
        ("nope", "ai", "ollama", "unknown_machine", "[machines.nope]"),
        ("nas", "ai", "ollama", "service_unavailable", "[machines.nas.services.ollama]"),
        ("gpu-host", "monitor", "metrics", "service_unavailable", "skyloft module install monitor"),
        ("gpu-host", "ai", "private", "unreachable", "matching kind"),  # exposure local
    ],
)
def test_structured_errors(tmp_path, machine, provider, service, code, hint) -> None:
    reg, _ = registry(tmp_path, up={"192.0.2.20", "100.101.102.103"})
    with pytest.raises(ContractCallError) as exc:
        reg.resolve(machine, provider, service, caller("lan"))
    assert exc.value.code == code and hint in (exc.value.hint or "")


def test_orphans_are_listed_never_dropped(tmp_path: Path) -> None:
    reg, _ = registry(tmp_path, up=set())
    states = {(r["provider"], r["service"]): r["state"] for r in reg.bindings()}
    assert states[("monitor", "metrics")] == "orphaned" and states[("ai", "ollama")] == "ok"


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("[machines.Bad]\n", "machines.Bad"),
        ('[machines.a]\n[[machines.a.addresses]]\nkind = "wifi"\nvalue = "x"\n', "addresses[0]"),
        ('[machines.a]\n[[machines.a.addresses]]\nkind = "static"\nvalue = "nas"\n', "IP literal"),
        (
            '[machines.a]\n[[machines.a.addresses]]\nkind = "static"\nvalue = "192.0.2.1"\n'
            '[[machines.a.addresses]]\nkind = "static"\nvalue = "192.0.2.1"\n',
            "duplicate",
        ),
        ('[machines.a.services.x]\nprovider = "ai"\nexposure = "world"\n', "exposure"),
        ('[machines.a.services.x]\nprovider = "ai"\nport = 70000\n', "out of range"),
    ],
)
def test_invalid_machines_toml_is_refused_with_a_hint(
    tmp_path: Path, text: str, where: str
) -> None:
    path = tmp_path / "machines.toml"
    path.write_text(text)
    with pytest.raises(ManifestError) as exc:
        load_machines(path)
    assert where in str(exc.value) and "hint:" in str(exc.value)


def test_a_module_resolves_through_the_core(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "machines.toml").write_text(MACHINES)
    root = modules_root(tmp_path)
    write_module(root, "ai", AI, AI_BACKEND)
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning"
    )
    app = create_app(settings)
    monkeypatch.setattr(app.state.skyloft.services, "probe", lambda host, port, t: None)
    client = TestClient(app, client=("192.168.1.50", 5000))  # a LAN client
    assert client.get("/api/m/ai/where").json() == {"url": "http://192.0.2.20:11434"}

    listing = client.get("/api/system/services").json()
    assert {m["id"] for m in listing["machines"]} == {"gpu-host", "nas"}
    assert {"machine": "gpu-host", "provider": "monitor", "service": "metrics",
            "exposure": "any", "state": "orphaned"} in listing["bindings"]  # fmt: skip

    monkeypatch.setattr(
        app.state.skyloft.services, "probe", lambda host, port, t: "connection refused"
    )
    app.state.skyloft.services._cache.clear()
    failed = client.get("/api/m/ai/where")
    assert failed.status_code == 503 and failed.json()["code"] == "unreachable"


def test_doctor_reports_orphans_and_broken_config(tmp_path: Path) -> None:
    (tmp_path / "machines.toml").write_text(MACHINES)
    root = modules_root(tmp_path)
    write_module(root, "ai", AI, AI_BACKEND)
    check = check_services(tmp_path / "machines.toml", root)
    assert check.level == "warn" and "gpu-host: monitor/metrics" in check.render()
    (tmp_path / "machines.toml").write_text("[machines.Bad]\n")
    assert check_services(tmp_path / "machines.toml", root).level == "error"
