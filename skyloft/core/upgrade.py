"""Core upgrades are reversible: a snapshot is taken before the schema moves.

On start, if the core database exists and this code brings migrations it has not applied
yet, the whole state is archived into the backup directory first, tagged
``pre-upgrade <from>→<to>``. Rolling back is then: stop, reinstall the previous version,
``skyloft restore <that snapshot>``, start (docs/guides/upgrade.md). A database newer
than the code is refused by the migration runner with the same hint.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from skyloft.core.backup import Snapshot, snapshot
from skyloft.core.db import (
    CORE_MIGRATIONS,
    applied_versions,
    connect,
    core_db_path,
    load_migrations,
)

log = logging.getLogger("skyloft.upgrade")


@dataclass(frozen=True)
class SchemaState:
    current: int  # highest applied version, 0 for a new instance
    target: int  # highest version this code knows

    @property
    def pending(self) -> bool:
        return self.target > self.current

    @property
    def ahead(self) -> bool:
        return self.current > self.target


def core_schema(state_root: Path) -> SchemaState | None:
    """Where the core database stands against this code; ``None`` before the first start."""
    path = core_db_path(state_root)
    if not path.exists():
        return None
    conn = connect(path)
    try:
        applied = applied_versions(conn)
    finally:
        conn.close()
    known = [m.version for m in load_migrations(CORE_MIGRATIONS)]
    return SchemaState(max(applied, default=0), max(known, default=0))


def snapshot_before_upgrade(state_root: Path, backup_root: Path) -> Snapshot | None:
    """Archive the state if this start is about to migrate an existing database."""
    schema = core_schema(state_root)
    if schema is None or schema.current == 0 or not schema.pending:
        return None
    reason = f"pre-upgrade {schema.current:04d}→{schema.target:04d}"
    snap = snapshot(state_root, backup_root, reason=reason)
    log.warning("core schema %s: state archived to %s before migrating", reason, snap.path)
    return snap
