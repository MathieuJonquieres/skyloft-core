"""P09-02: every contract of the inventory, versioned, caller-aware, with error models."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.contracts import (
    CONTRACTS,
    Caller,
    ContractCallError,
    ContractVersionMismatch,
    network_of,
    parse_ref,
    satisfies,
)
from skyloft.contracts.devices import DeviceFacts, Machine, RedactingInventory
from skyloft.core.authz import Principal, Role
from skyloft.core.contracts import ContractRegistry
from skyloft.core.manifest import parse_manifest_text
from tests.helpers import MINIMAL, REPO, modules_root, settings_for, write_module


def caller(role: Role, network="lan") -> Caller:
    return Caller(Principal(id=role.value, name=role.value, role=role, auth="test"), network)


def test_inventory_table_and_specs_agree() -> None:
    table = (REPO / "docs" / "planning" / "feature-inventory.md").read_text(encoding="utf-8")
    section = table.split("## Contracts", 1)[1].split("\n\n", 2)[1]
    documented = set()
    for line in section.splitlines()[2:]:
        documented |= set(re.findall(r"`([a-z]+\.[a-z]+)`", line.split("|")[1]))
    assert documented == set(CONTRACTS)
    for spec in CONTRACTS.values():
        assert re.fullmatch(r"\d+\.\d+", spec.version)
        assert getattr(spec.protocol, "_is_runtime_protocol", False), spec.name


def test_refs_and_ranges() -> None:
    assert parse_ref("devices.inventory@^1.0") == ("devices.inventory", "^1.0")
    assert parse_ref("ai.inference") == ("ai.inference", None)
    assert satisfies("1.3", "^1.0") and not satisfies("2.0", "^1.0")
    assert satisfies("0.3", "^0.3") and not satisfies("0.4", "^0.3")
    text = MINIMAL + (
        '\n[provides]\ncontracts = ["files.storage@1.1"]\n'
        '\n[requires]\ncontracts = ["ai.inference@^1.2", "devices.inventory"]\n'
    )
    manifest = parse_manifest_text(text, Path("module.toml"))
    assert manifest.provides.contracts == ["files.storage"]
    assert manifest.provides.versions == {"files.storage": "1.1"}
    assert manifest.requires.versions == {"ai.inference": "^1.2", "devices.inventory": "^1.0"}


def test_a_1_0_consumer_refuses_a_2_0_provider() -> None:
    registry = ContractRegistry()
    registry.provide("ai.inference", object(), source="ai", version="2.0")
    with pytest.raises(ContractVersionMismatch) as exc:
        registry.resolve("ai.inference", required_by="chat", wanted="^1.0")
    text = str(exc.value)
    assert "module 'chat' requires ai.inference ^1.0, but 'ai' provides ai.inference 2.0" in text
    assert "hint:" in text
    assert registry.resolve("ai.inference", required_by="chat", wanted="^2.0") is not None


PROVIDER = """
from skyloft.sdk import APIRouter


class Inference:
    def models(self, caller):
        return []

    def complete(self, request, caller):
        return iter(())


def register(ctx):
    return APIRouter()


def provider():
    return Inference()
"""


def test_loader_fails_the_consumer_with_the_clear_message(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    ai = MINIMAL.replace('"demo"', '"ai"').replace(
        'backend = "backend.main:register"',
        'backend = "backend.main:register"\nprovider = "backend.main:provider"',
    )
    write_module(root, "ai", ai + '\n[provides]\ncontracts = ["ai.inference@2.0"]\n', PROVIDER)
    chat = MINIMAL.replace('"demo"', '"chat"') + '\n[requires]\ncontracts = ["ai.inference@^1.0"]\n'
    write_module(root, "chat", chat)
    app = create_app(settings_for(tmp_path, root))
    registry = app.state.skyloft.registry
    assert registry.get("ai").state.value == "ok"
    chat_module = registry.get("chat")
    assert chat_module.state.value == "failed"
    assert "requires ai.inference ^1.0, but 'ai' provides ai.inference 2.0" in chat_module.error
    assert TestClient(app).get("/api/health").status_code == 200  # the core keeps serving


class FakeInventory:
    def list(self, caller):
        return [Machine("gpu", "GPU box", ssh_user="root", ssh_port=22)]

    def get(self, machine_id, caller):
        return self.list(caller)[0]

    def probe(self, machine_id, caller, *, force=False):
        return DeviceFacts(
            machine_id, "ping", True, 3.0,
            fields={"up": True, "models": ["llama"], "ssh": "root@x", "secret_thing": 1},
        )  # fmt: skip

    def action(self, machine_id, action, caller):
        raise ContractCallError("unsupported_action", f"{action} is not supported", "try wake")


def test_the_core_strips_fields_above_the_caller() -> None:
    registry = ContractRegistry()
    registry.provide("devices.inventory", FakeInventory(), source="devices")
    inventory = registry.resolve("devices.inventory")
    assert isinstance(inventory, RedactingInventory)

    guest = inventory.probe("gpu", caller(Role.GUEST))
    assert guest.fields == {"up": True}
    member = inventory.probe("gpu", caller(Role.MEMBER))
    assert member.fields == {"up": True, "models": ["llama"]}
    admin = inventory.probe("gpu", caller(Role.ADMIN))
    assert set(admin.fields) == {"up", "models", "ssh", "secret_thing"}

    assert inventory.get("gpu", caller(Role.MEMBER)).ssh_user is None
    assert inventory.get("gpu", caller(Role.OWNER)).ssh_user == "root"
    with pytest.raises(ContractCallError) as exc:
        inventory.action("gpu", "reboot", caller(Role.ADMIN))
    assert exc.value.code == "unsupported_action" and exc.value.hint == "try wake"


@pytest.mark.parametrize(
    ("host", "network"),
    [
        ("127.0.0.1", "local"),
        ("::1", "local"),
        ("192.168.1.20", "lan"),
        ("10.0.0.4", "lan"),
        ("100.101.102.103", "tailnet"),
        ("8.8.8.8", "public"),
        (None, "local"),
    ],
)
def test_caller_network_is_derived_by_the_core(host, network) -> None:
    assert network_of(host) == network


def test_hello_style_consumer_can_type_against_the_sdk() -> None:
    from skyloft.sdk import contracts

    assert contracts.CONTRACTS["devices.inventory"].protocol is contracts.devices.DevicesInventory
    assert isinstance(FakeInventory(), contracts.devices.DevicesInventory)
