"""Settings registry: instance defaults and module settings, validated, persisted.

A module declares ``[settings] schema = "settings.json"``. The schema is a deliberately
small JSON Schema subset — an object of flat properties of four kinds — so the core can
validate values and render the form without any front-end code from the module:

=========  ==========================================================
kind       JSON Schema
=========  ==========================================================
string     ``{"type": "string"}`` (``minLength``, ``maxLength``, ``pattern``)
number     ``{"type": "number"}`` or ``"integer"`` (``minimum``, ``maximum``)
boolean    ``{"type": "boolean"}``
enum       ``{"type": "string", "enum": [...]}`` (or numbers)
=========  ==========================================================

Every property may have ``title``, ``description`` and ``default``; ``required`` lists
the keys that must have a value. ``"format": "secret"`` on a string means the value is
the *name* of one of the module's secrets, never the secret itself.

Values are stored per (scope, key) in the core database; the effective value is the
stored one, else the default. Instance-scoped settings are valid with no user (ADR-012).
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from skyloft.core.db import connect
from skyloft.core.errors import SkyloftError

INSTANCE = "instance"
TYPES = {"string", "number", "integer", "boolean"}
KEY = re.compile(r"^[a-z][a-z0-9_]*$")
ALLOWED_PROPERTY_KEYS = {
    "type", "title", "description", "default", "enum", "minimum", "maximum",
    "minLength", "maxLength", "pattern", "format",
}  # fmt: skip

INSTANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "title": "Instance name", "description": "Shown in the menu and the page title.", "default": "Skyloft", "minLength": 1, "maxLength": 64},
        "timezone": {"type": "string", "title": "Time zone", "description": "IANA name, e.g. Europe/Paris. Quiet hours follow it.", "default": "UTC"},
        "backup_keep": {"type": "integer", "title": "Daily backups to keep", "description": "One is taken every day. 0 stops them. Those made by hand are never deleted.", "default": 7, "minimum": 0, "maximum": 365},
        "restore_test_days": {"type": "integer", "title": "Restore drill reminder (days)", "default": 30, "minimum": 1, "maximum": 365},
        "secret_expiry_warning_days": {"type": "integer", "title": "Warn before a secret expires (days)", "default": 14, "minimum": 1, "maximum": 365},
        "quiet_hours_start": {"type": "string", "title": "Quiet hours start", "description": "HH:MM in the instance time zone; empty for none. Critical messages still go through.", "default": "", "maxLength": 5},
        "quiet_hours_end": {"type": "string", "title": "Quiet hours end", "description": "HH:MM; held messages are delivered then.", "default": "", "maxLength": 5},
    },
    "required": ["name", "timezone"],
}  # fmt: skip


class SettingsError(SkyloftError):
    def __init__(self, path: str, field: str, message: str, hint: str | None = None) -> None:
        self.path, self.field, self.message, self.hint = path, field, message, hint
        lines = [f"{path}: {field}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


def module_scope(module_id: str) -> str:
    return f"module:{module_id}"


def _kind(prop: Mapping[str, Any]) -> str:
    if "enum" in prop:
        return "enum"
    return "number" if prop["type"] in {"number", "integer"} else prop["type"]


def check_schema(schema: Any, origin: str) -> dict[str, Any]:
    """Refuse anything beyond the four field kinds, with a pointed message."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise SettingsError(origin, "type", 'the root must be {"type": "object", ...}')
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        raise SettingsError(origin, "properties", "must be a non-empty object")
    for name, prop in props.items():
        field = f"properties.{name}"
        if not KEY.match(name):
            raise SettingsError(origin, field, "name must be snake_case", "e.g. poll_interval")
        if not isinstance(prop, dict):
            raise SettingsError(origin, field, "must be an object")
        unknown = sorted(set(prop) - ALLOWED_PROPERTY_KEYS)
        if unknown:
            raise SettingsError(
                origin, field, f"unsupported keyword(s) {unknown}",
                "settings support four kinds only: string, number, boolean, enum",
            )  # fmt: skip
        if prop.get("type") not in TYPES:
            raise SettingsError(
                origin, f"{field}.type", f"'{prop.get('type')}' is not supported",
                "use string, number, integer or boolean; nested objects and arrays are not settings",
            )  # fmt: skip
        if "enum" in prop:
            values = prop["enum"]
            if not isinstance(values, list) or not values or prop["type"] == "boolean":
                raise SettingsError(
                    origin, f"{field}.enum", "must be a non-empty list of strings or numbers"
                )
            for value in values:
                _validate_value(prop | {"enum": None}, value, origin, field)
        if prop.get("format") not in (None, "secret"):
            raise SettingsError(origin, f"{field}.format", 'only "secret" is supported')
        if "default" in prop:
            _validate_value(prop, prop["default"], origin, f"{field}.default")
    for name in schema.get("required", []):
        if name not in props:
            raise SettingsError(origin, "required", f"'{name}' is not a declared property")
    return schema


def _validate_value(prop: Mapping[str, Any], value: Any, origin: str, field: str) -> Any:
    kind = prop["type"]
    if kind == "boolean":
        if not isinstance(value, bool):
            raise SettingsError(origin, field, f"expected true or false, got {value!r}")
        return value
    if kind in {"number", "integer"}:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise SettingsError(origin, field, f"expected a number, got {value!r}")
        if kind == "integer" and not float(value).is_integer():
            raise SettingsError(origin, field, f"expected an integer, got {value!r}")
        if "minimum" in prop and value < prop["minimum"]:
            raise SettingsError(origin, field, f"{value} is below the minimum {prop['minimum']}")
        if "maximum" in prop and value > prop["maximum"]:
            raise SettingsError(origin, field, f"{value} is above the maximum {prop['maximum']}")
    else:
        if not isinstance(value, str):
            raise SettingsError(origin, field, f"expected text, got {value!r}")
        if "minLength" in prop and len(value) < prop["minLength"]:
            raise SettingsError(origin, field, f"must be at least {prop['minLength']} characters")
        if "maxLength" in prop and len(value) > prop["maxLength"]:
            raise SettingsError(origin, field, f"must be at most {prop['maxLength']} characters")
        if "pattern" in prop and not re.fullmatch(prop["pattern"], value):
            raise SettingsError(origin, field, f"does not match {prop['pattern']}")
    if prop.get("enum") and value not in prop["enum"]:
        raise SettingsError(origin, field, f"{value!r} is not one of {prop['enum']}")
    return value


class SettingsRegistry:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._schemas: dict[str, dict[str, Any]] = {}
        self._secret_scopes: dict[str, list[str]] = {}
        self.register(INSTANCE, INSTANCE_SCHEMA, origin="core")

    def register(
        self, scope: str, schema: Any, *, origin: str, secret_patterns: list[str] | None = None
    ) -> None:
        self._schemas[scope] = check_schema(schema, origin)
        self._secret_scopes[scope] = secret_patterns or []

    def scopes(self) -> list[str]:
        return sorted(self._schemas)

    def schema(self, scope: str) -> dict[str, Any]:
        try:
            return self._schemas[scope]
        except KeyError:
            raise SettingsError(scope, "scope", "no settings are declared here",
                                "list scopes with GET /api/system/settings") from None  # fmt: skip

    def _stored(self, scope: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE scope = ?", (scope,)
            ).fetchall()
        finally:
            conn.close()
        return {row["key"]: json.loads(row["value"]) for row in rows}

    def get(self, scope: str) -> dict[str, Any]:
        """Effective values: stored, else default; keys no longer declared are ignored."""
        props = self.schema(scope)["properties"]
        stored = self._stored(scope)
        return {
            key: stored[key] if key in stored else prop.get("default")
            for key, prop in props.items()
        }

    def set(self, scope: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """Validate every value first, then store them all, or nothing."""
        schema = self.schema(scope)
        props = schema["properties"]
        origin = f"settings[{scope}]"
        clean: dict[str, Any] = {}
        for key, value in values.items():
            if key not in props:
                raise SettingsError(origin, key, "unknown setting", f"known: {sorted(props)}")
            if value is None:
                clean[key] = None  # reset to default
                continue
            clean[key] = _validate_value(props[key], value, origin, key)
            if props[key].get("format") == "secret":
                patterns = self._secret_scopes.get(scope, [])
                if not any(fnmatch.fnmatchcase(value, p) for p in patterns):
                    raise SettingsError(
                        origin, key, f"secret '{value}' is outside the module's declared scope",
                        "store the secret name, matching [permissions].secrets",
                    )  # fmt: skip
        effective = self.get(scope) | {
            k: (v if v is not None else props[k].get("default")) for k, v in clean.items()
        }
        for key in schema.get("required", []):
            if effective.get(key) in (None, ""):
                raise SettingsError(origin, key, "is required")
        now = datetime.now(UTC).isoformat(timespec="seconds")
        conn = connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for key, value in clean.items():
                if value is None:
                    conn.execute("DELETE FROM settings WHERE scope = ? AND key = ?", (scope, key))
                else:
                    conn.execute(
                        "INSERT INTO settings (scope, key, value, updated_at) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (scope, key) DO UPDATE SET value = excluded.value, "
                        "updated_at = excluded.updated_at",
                        (scope, key, json.dumps(value), now),
                    )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return self.get(scope)

    def describe(self, scope: str) -> dict[str, Any]:
        """Form metadata: one entry per field, in declaration order (P06-02 renders it)."""
        schema = self.schema(scope)
        required = set(schema.get("required", []))
        values = self.get(scope)
        fields = []
        for key, prop in schema["properties"].items():
            fields.append(
                {
                    "key": key,
                    "kind": _kind(prop),
                    "type": prop["type"],
                    "label": prop.get("title") or key.replace("_", " ").capitalize(),
                    "help": prop.get("description"),
                    "default": prop.get("default"),
                    "required": key in required,
                    "options": prop.get("enum"),
                    "secret": prop.get("format") == "secret",
                    "min": prop.get("minimum", prop.get("minLength")),
                    "max": prop.get("maximum", prop.get("maxLength")),
                    "value": values[key],
                }
            )
        return {"scope": scope, "fields": fields}
