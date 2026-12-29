"""P04-01: core database pragmas and the migration runner."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.db import (
    CORE_MIGRATIONS,
    MigrationError,
    connect,
    load_migrations,
    migrate,
    migrate_core,
)
from tests.helpers import modules_root, settings_for


def write(directory: Path, name: str, sql: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(sql, encoding="utf-8")


def versions(db: Path) -> list[tuple[int, str]]:
    conn = connect(db)
    try:
        rows = conn.execute("SELECT version, name FROM schema_migrations ORDER BY version")
        return [(row["version"], row["name"]) for row in rows]
    finally:
        conn.close()


def run(db: Path, directory: Path) -> list[int]:
    conn = connect(db)
    try:
        return migrate(conn, load_migrations(directory), label=str(db))
    finally:
        conn.close()


def test_pragmas(tmp_path: Path) -> None:
    conn = connect(tmp_path / "x.db")
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 1000
    finally:
        conn.close()


def test_apply_twice_records_one_row_per_version(tmp_path: Path) -> None:
    db = tmp_path / "state" / "core.db"
    assert migrate_core(db.parent) == [m.version for m in load_migrations(CORE_MIGRATIONS)]
    assert migrate_core(db.parent) == []
    recorded = versions(db)
    assert [v for v, _ in recorded] == list(range(1, len(recorded) + 1))
    assert recorded[0] == (1, "instance")


def test_pending_migrations_apply_in_order(tmp_path: Path) -> None:
    migrations, db = tmp_path / "m", tmp_path / "x.db"
    write(migrations, "0001_a.sql", "CREATE TABLE a (id INTEGER PRIMARY KEY);")
    assert run(db, migrations) == [1]
    write(migrations, "0002_b.sql", "CREATE TABLE b (a_id INTEGER REFERENCES a(id));")
    assert run(db, migrations) == [2]
    assert versions(db) == [(1, "a"), (2, "b")]


def test_trigger_body_is_allowed(tmp_path: Path) -> None:
    migrations = tmp_path / "m"
    write(
        migrations,
        "0001_trigger.sql",
        """
        CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER);
        CREATE TRIGGER t_bump AFTER INSERT ON t
        BEGIN
            UPDATE t SET n = 1 WHERE id = NEW.id;
        END;
        """,
    )
    assert run(tmp_path / "x.db", migrations) == [1]


def test_failing_migration_leaves_nothing(tmp_path: Path) -> None:
    migrations, db = tmp_path / "m", tmp_path / "x.db"
    write(migrations, "0001_ok.sql", "CREATE TABLE ok (id INTEGER);")
    write(migrations, "0002_bad.sql", "CREATE TABLE half (id INTEGER);\nNOT SQL;")
    with pytest.raises(MigrationError) as err:
        run(db, migrations)
    assert "0002_bad.sql: failed" in str(err.value)
    assert "hint:" in str(err.value)
    conn = connect(db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "ok" in tables and "half" not in tables
    assert versions(db) == [(1, "ok")]


def test_edited_migration_is_refused(tmp_path: Path) -> None:
    migrations, db = tmp_path / "m", tmp_path / "x.db"
    write(migrations, "0001_a.sql", "CREATE TABLE a (id INTEGER);")
    run(db, migrations)
    write(migrations, "0001_a.sql", "CREATE TABLE a (id INTEGER, extra TEXT);")
    with pytest.raises(MigrationError, match="fix forward"):
        run(db, migrations)


def test_future_schema_is_refused(tmp_path: Path) -> None:
    migrations, db = tmp_path / "m", tmp_path / "x.db"
    write(migrations, "0001_a.sql", "CREATE TABLE a (id INTEGER);")
    write(migrations, "0002_b.sql", "CREATE TABLE b (id INTEGER);")
    run(db, migrations)
    (migrations / "0002_b.sql").unlink()
    with pytest.raises(MigrationError, match="schema version 0002"):
        run(db, migrations)


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"0001_a.sql": "", "0003_c.sql": ""}, "0003 found where 0002"),
        ({"1_a.sql": ""}, "NNNN_name.sql"),
        ({"0001_a.sql": "BEGIN;\nCREATE TABLE a (id INTEGER);\nCOMMIT;"}, "BEGIN/COMMIT"),
    ],
)
def test_bad_migration_files(tmp_path: Path, files: dict[str, str], message: str) -> None:
    for name, sql in files.items():
        write(tmp_path / "m", name, sql)
    with pytest.raises(MigrationError, match=message):
        load_migrations(tmp_path / "m")


def test_app_startup_migrates_core_db(tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, modules_root(tmp_path)))
    db = app.state.skyloft.db_path
    assert db == tmp_path / "state" / "core.db"
    assert versions(db)[0] == (1, "instance")


def test_cli_reports_future_schema_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    migrate_core(state)
    conn = connect(state / "core.db")
    conn.execute(
        "INSERT INTO schema_migrations VALUES (9999, 'future', 'x', '2099-01-01T00:00:00+00:00')"
    )
    conn.close()
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    monkeypatch.setenv("SKYLOFT_MODULES_DIR", str(modules_root(tmp_path)))
    result = CliRunner().invoke(cli, ["module", "list"])
    assert result.exit_code == 1
    assert "schema version 9999" in result.output
    assert "hint:" in result.output
    assert "Traceback" not in result.output
