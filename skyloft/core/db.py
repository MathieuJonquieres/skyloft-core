"""Core database and migration runner.

One SQLite file per database, opened the same way everywhere: WAL, foreign keys on, a busy
timeout. Migrations are ``NNNN_name.sql`` files applied in order, each in its own
transaction, and recorded with a checksum so an edited migration is caught instead of
silently diverging. A shipped migration is never edited: fix forward.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from skyloft.core.errors import SkyloftError

CORE_MIGRATIONS = Path(__file__).with_name("migrations")
BUSY_TIMEOUT_MS = 5000
MIGRATION_FILE = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9_]+)\.sql$")
# Statement-level transaction control only: a trigger body (BEGIN … END;) stays allowed.
TRANSACTION_CONTROL = re.compile(
    r"^\s*(BEGIN(\s+(DEFERRED|IMMEDIATE|EXCLUSIVE))?(\s+TRANSACTION)?\s*;"
    r"|COMMIT\b|ROLLBACK\b|END\s+TRANSACTION\b)",
    re.IGNORECASE | re.MULTILINE,
)

LEDGER = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


class MigrationError(SkyloftError):
    def __init__(self, path: str, message: str, hint: str | None = None) -> None:
        self.path = path
        self.message = message
        self.hint = hint
        lines = [f"{path}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str
    path: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def connect(path: Path) -> sqlite3.Connection:
    """Open a database with the core's pragmas. The caller owns the connection."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, autocommit=True, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


def load_migrations(directory: Path) -> list[Migration]:
    """Read ``NNNN_name.sql`` files, numbered 1, 2, 3… with no gap and no duplicate."""
    if not directory.is_dir():
        return []
    found: list[Migration] = []
    for file in sorted(directory.iterdir()):
        if file.suffix != ".sql":
            continue
        match = MIGRATION_FILE.match(file.name)
        if not match:
            raise MigrationError(
                str(file),
                "file name does not match NNNN_name.sql",
                "rename it, e.g. 0002_add_jobs.sql (lowercase, digits, underscores)",
            )
        sql = file.read_text(encoding="utf-8")
        if TRANSACTION_CONTROL.search(sql):
            raise MigrationError(
                str(file),
                "contains BEGIN/COMMIT/ROLLBACK",
                "remove them: the runner wraps each migration in its own transaction",
            )
        found.append(Migration(int(match["version"]), match["name"], sql, str(file)))
    for expected, migration in enumerate(found, start=1):
        if migration.version != expected:
            raise MigrationError(
                migration.path,
                f"version {migration.version:04d} found where {expected:04d} was expected",
                "number migrations 0001, 0002, … without gaps or duplicates",
            )
    return found


def applied_versions(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    conn.execute(LEDGER)
    rows = conn.execute("SELECT version, name, checksum FROM schema_migrations").fetchall()
    return {row["version"]: row for row in rows}


def migrate(conn: sqlite3.Connection, migrations: list[Migration], *, label: str) -> list[int]:
    """Apply pending migrations in order; return the versions applied by this call.

    Fails closed: an edited migration, a database newer than the code, or a failing
    statement stops the run, and the failing migration leaves nothing behind.
    """
    applied = applied_versions(conn)
    known = {m.version: m for m in migrations}

    future = sorted(v for v in applied if v not in known)
    if future:
        raise MigrationError(
            label,
            f"database is at schema version {max(applied):04d}, this code knows up to "
            f"{max(known, default=0):04d}",
            "upgrade Skyloft, or restore a backup taken with this version",
        )

    for version, row in applied.items():
        migration = known[version]
        if row["checksum"] != migration.checksum:
            raise MigrationError(
                migration.path,
                "already applied, but its content changed since",
                "restore the shipped file and add a new migration instead (fix forward)",
            )

    done: list[int] = []
    for migration in migrations:
        if migration.version in applied:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executescript(migration.sql)
            if not conn.in_transaction:
                raise sqlite3.OperationalError("the migration ended the runner's transaction")
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    migration.version,
                    migration.name,
                    migration.checksum,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(
                migration.path,
                f"failed: {exc}",
                "nothing from this migration was kept; fix the file and start again",
            ) from exc
        done.append(migration.version)
    return done


def core_db_path(state_root: Path) -> Path:
    return state_root / "core.db"


def migrate_core(state_root: Path) -> list[int]:
    """Bring the core database to the latest schema. Called once at startup."""
    state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = state_root.stat().st_mode & 0o777
    if mode & 0o022:  # state/ is the core's alone: never writable by group or others
        state_root.chmod(mode & ~0o022)
    path = core_db_path(state_root)
    conn = connect(path)
    try:
        return migrate(conn, load_migrations(CORE_MIGRATIONS), label=str(path))
    finally:
        conn.close()


MODULE_DB = "data.db"
MODULE_MIGRATIONS = Path("backend", "migrations")


def module_state_dir(state_root: Path, module_id: str) -> Path:
    """``state/modules/<id>/``: survives uninstall, removed only by ``--purge``."""
    return state_root / "modules" / module_id


def migrate_module(module_id: str, module_dir: Path, db_path: Path) -> list[int]:
    """Create the module's own database and apply ``<module>/backend/migrations/*.sql``.

    A module without a migrations directory still gets an empty database, so the
    file exists from the first install and is covered by backups.
    """
    conn = connect(db_path)
    try:
        return migrate(
            conn,
            load_migrations(module_dir / MODULE_MIGRATIONS),
            label=f"module '{module_id}' ({db_path})",
        )
    finally:
        conn.close()
