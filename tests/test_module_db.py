"""P04-03: one database per module, created on load and migrated from its own files."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import modules_root, settings_for, write_module


def manifest(module_id: str) -> str:
    return f"""
[module]
id = "{module_id}"
name = "Notes"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with a database."

[entry]
runtime = "python"
backend = "backend.main:register"
"""


BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()
CTX = {}


@router.post("/notes")
@permission("notes:write")
def add(text: str):
    conn = CTX["ctx"].db()
    try:
        conn.execute("INSERT INTO notes (text) VALUES (?)", (text,))
    finally:
        conn.close()
    return {"ok": True}


@router.get("/notes")
@permission("notes:read")
def list_notes():
    conn = CTX["ctx"].db()
    try:
        return [row["text"] for row in conn.execute("SELECT text FROM notes ORDER BY id")]
    finally:
        conn.close()


def register(ctx):
    CTX["ctx"] = ctx
    return router
"""


def install(root: Path, module_id: str, migrations: dict[str, str]) -> Path:
    path = write_module(root, module_id, manifest(module_id), BACKEND)
    (path / "backend" / "migrations").mkdir(exist_ok=True)
    for name, sql in migrations.items():
        (path / "backend" / "migrations" / name).write_text(sql, encoding="utf-8")
    return path


def module_info(client: TestClient, module_id: str) -> dict:
    modules = client.get("/api/system/modules").json()["modules"]
    return next(m for m in modules if m["id"] == module_id)


INIT = {"0001_notes.sql": "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL);"}


def test_install_uninstall_install_keeps_file_and_rows(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    install(root, "notes-a", INIT)
    client = TestClient(create_app(settings_for(tmp_path, root)))
    assert client.post("/api/m/notes-a/notes", params={"text": "first"}).status_code == 200

    db = tmp_path / "state" / "modules" / "notes-a" / "data.db"
    assert db.is_file()

    shutil.rmtree(root / "notes-a")  # uninstall: code gone, state kept
    client = TestClient(create_app(settings_for(tmp_path, root)))
    assert client.get("/api/system/modules").json()["modules"] == []
    assert db.is_file()

    install(root, "notes-a", INIT)  # reinstall the same version
    client = TestClient(create_app(settings_for(tmp_path, root)))
    assert client.get("/api/m/notes-a/notes").json() == ["first"]


def test_new_migration_applies_on_update(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    install(root, "notes-b", INIT)
    create_app(settings_for(tmp_path, root))
    install(root, "notes-b", {"0002_tags.sql": "ALTER TABLE notes ADD COLUMN tag TEXT;"})
    create_app(settings_for(tmp_path, root))

    conn = sqlite3.connect(tmp_path / "state" / "modules" / "notes-b" / "data.db")
    columns = [row[1] for row in conn.execute("PRAGMA table_info(notes)")]
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]
    conn.close()
    assert columns == ["id", "text", "tag"]
    assert versions == [1, 2]


def test_module_without_migrations_gets_an_empty_database(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "notes-c", manifest("notes-c"), BACKEND)
    create_app(settings_for(tmp_path, root))
    assert (tmp_path / "state" / "modules" / "notes-c" / "data.db").is_file()


def test_failing_migration_fails_the_module_not_the_core(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    install(root, "notes-d", {"0001_bad.sql": "CREATE TABLE ok (id INTEGER);\nNOT SQL;"})
    client = TestClient(create_app(settings_for(tmp_path, root)))

    assert client.get("/api/health").status_code == 200
    info = module_info(client, "notes-d")
    assert info["state"] == "failed"
    assert "0001_bad.sql: failed" in info["error"]
    assert "hint:" in info["error"]
    assert client.get("/api/m/notes-d/notes").status_code == 404


def test_module_database_is_not_the_core_database(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    install(root, "notes-e", INIT)
    app = create_app(settings_for(tmp_path, root))
    core_db = app.state.skyloft.db_path

    conn = sqlite3.connect(core_db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert "notes" not in tables
    assert "secrets" in tables
