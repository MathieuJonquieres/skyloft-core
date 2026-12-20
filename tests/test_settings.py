"""P06-01: settings registry, schemas and persistence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.settings import INSTANCE, SettingsError, SettingsRegistry, check_schema
from tests.helpers import modules_root, settings_for, write_module

SCHEMA = {
    "type": "object",
    "properties": {
        "interval": {"type": "integer", "title": "Poll interval", "default": 60, "minimum": 5},
        "mode": {"type": "string", "enum": ["fast", "safe"], "default": "safe"},
        "notify": {"type": "boolean", "default": True},
        "label": {"type": "string", "maxLength": 10},
        "token": {"type": "string", "format": "secret"},
    },
    "required": ["interval"],
}


@pytest.fixture
def registry(tmp_path: Path) -> SettingsRegistry:
    migrate_core(tmp_path / "state")
    reg = SettingsRegistry(core_db_path(tmp_path / "state"))
    reg.register("module:demo", SCHEMA, origin="test", secret_patterns=["api:*"])
    return reg


def test_defaults_then_persisted_values_survive_restart(registry: SettingsRegistry) -> None:
    assert registry.get("module:demo") == {
        "interval": 60, "mode": "safe", "notify": True, "label": None, "token": None,
    }  # fmt: skip
    registry.set("module:demo", {"interval": 120, "mode": "fast", "token": "api:key"})
    restarted = SettingsRegistry(registry.db_path)
    restarted.register("module:demo", SCHEMA, origin="test")
    assert restarted.get("module:demo")["interval"] == 120
    assert restarted.get("module:demo")["mode"] == "fast"


def test_null_resets_to_default(registry: SettingsRegistry) -> None:
    registry.set("module:demo", {"mode": "fast"})
    assert registry.set("module:demo", {"mode": None})["mode"] == "safe"


@pytest.mark.parametrize(
    ("values", "field", "message"),
    [
        ({"interval": 2}, "interval", "below the minimum 5"),
        ({"interval": 1.5}, "interval", "expected an integer"),
        ({"interval": "10"}, "interval", "expected a number"),
        ({"notify": "yes"}, "notify", "expected true or false"),
        ({"mode": "turbo"}, "mode", "is not one of"),
        ({"label": "x" * 11}, "label", "at most 10"),
        ({"nope": 1}, "nope", "unknown setting"),
        ({"token": "ssh:root"}, "token", "outside the module's declared scope"),
    ],
)
def test_invalid_values_are_refused_and_nothing_is_stored(
    registry: SettingsRegistry, values: dict, field: str, message: str
) -> None:
    with pytest.raises(SettingsError) as err:
        registry.set("module:demo", {"notify": False, **values})
    assert err.value.field == field and message in err.value.message
    assert registry.get("module:demo")["notify"] is True  # all or nothing


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ({"type": "array"}, "root must be"),
        ({"type": "object", "properties": {"x": {"type": "object"}}}, "'object' is not supported"),
        (
            {"type": "object", "properties": {"x": {"type": "string", "items": {}}}},
            "unsupported keyword",
        ),
        ({"type": "object", "properties": {"X": {"type": "string"}}}, "snake_case"),
        (
            {"type": "object", "properties": {"x": {"type": "integer", "default": "a"}}},
            "expected a number",
        ),
        (
            {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["y"]},
            "not a declared",
        ),
    ],
)
def test_bad_schemas_are_refused(schema: dict, message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        check_schema(schema, "settings.json")


def test_required_without_default(registry: SettingsRegistry) -> None:
    registry.register(
        "module:req",
        {"type": "object", "properties": {"host": {"type": "string"}}, "required": ["host"]},
        origin="test",
    )
    with pytest.raises(SettingsError, match="is required"):
        registry.set("module:req", {"host": ""})
    assert registry.set("module:req", {"host": "nas"})["host"] == "nas"


def test_instance_settings_exist_with_no_user(registry: SettingsRegistry) -> None:
    values = registry.get(INSTANCE)
    assert values["name"] == "Skyloft" and values["timezone"] == "UTC"


MODULE = """
[module]
id = "tuned"
name = "Tuned"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with settings."

[entry]
runtime = "python"
backend = "backend.main:register"

[settings]
schema = "settings.json"
"""

BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()
CTX = {}


@router.get("/interval")
@permission("tuned:read")
def interval():
    return {"interval": CTX["ctx"].settings["interval"]}


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


def install(tmp_path: Path, schema: object) -> Path:
    root = modules_root(tmp_path)
    path = write_module(root, "tuned", MODULE, BACKEND)
    (path / "settings.json").write_text(
        schema if isinstance(schema, str) else json.dumps(schema), encoding="utf-8"
    )
    return root


def test_module_settings_through_the_api(tmp_path: Path) -> None:
    root = install(tmp_path, SCHEMA)
    client = TestClient(create_app(settings_for(tmp_path, root)))
    assert client.get("/api/m/tuned/interval").json() == {"interval": 60}

    scopes = [s["scope"] for s in client.get("/api/system/settings").json()["scopes"]]
    assert scopes == ["instance", "module:tuned"]
    ok = client.put("/api/system/settings/module:tuned", json={"interval": 30})
    assert ok.status_code == 200
    assert client.get("/api/m/tuned/interval").json() == {"interval": 30}

    bad = client.put("/api/system/settings/module:tuned", json={"interval": 1})
    assert bad.status_code == 422
    assert bad.json()["detail"]["field"] == "interval"
    assert client.put("/api/system/settings/module:nope", json={}).status_code == 404

    # Survives a restart of the core.
    client = TestClient(create_app(settings_for(tmp_path, root)))
    assert client.get("/api/m/tuned/interval").json() == {"interval": 30}


def test_invalid_schema_file_fails_the_module(tmp_path: Path) -> None:
    root = install(tmp_path, "{not json")
    client = TestClient(create_app(settings_for(tmp_path, root)))
    module = client.get("/api/system/modules").json()["modules"][0]
    assert module["state"] == "failed"
    assert "modules/tuned/settings.json: line 1: invalid JSON" in module["error"]
