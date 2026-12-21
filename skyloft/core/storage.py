"""Quota accounting and blob garbage collection: hooks for modules that store bytes.

The core does not store files; a module like ``drive`` does. What the core owns is the
bookkeeping every such module would otherwise reinvent:

- **Quota**: bytes used per (module, space), an optional limit, a check before writing,
  and a "near limit" flag at 90 %. A space is the module's unit: "default", a user id…
- **Blob references**: a blob shared by several nodes (deduplication, versions, copies)
  is referenced, not owned. ``unref`` at zero marks it orphaned; only garbage collection
  deletes it, through the deleter the module registered, after a grace period — so a
  crash between "delete node" and "delete blob" leaves an orphan to collect, never a node
  pointing at nothing.
- **Expired jobs**: finished jobs older than the retention are removed.

``skyloft gc`` runs the collection; modules must be loaded for their deleters to run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from skyloft.core.db import connect
from skyloft.core.errors import SkyloftError

log = logging.getLogger(__name__)

NEAR_LIMIT = 0.9
ORPHAN_GRACE = timedelta(hours=1)
JOB_RETENTION = timedelta(days=30)

BlobDeleter = Callable[[str], None]


class QuotaExceeded(SkyloftError):
    """Writing ``incoming`` bytes would exceed the module's quota for that space."""

    def __init__(self, module: str, space: str, used: int, incoming: int, limit: int) -> None:
        self.module, self.space = module, space
        super().__init__(
            f"quota exceeded for '{module}' space '{space}': {used + incoming} bytes > "
            f"limit {limit}\n  hint: free space, or raise the limit in the settings"
        )


@dataclass(frozen=True, slots=True)
class Usage:
    """Bytes accounted to one module space, and its limit if any."""

    module: str
    space: str
    bytes: int
    limit_bytes: int | None

    @property
    def near_limit(self) -> bool:
        return self.limit_bytes is not None and self.bytes >= self.limit_bytes * NEAR_LIMIT


@dataclass(slots=True)
class GcReport:
    blobs_deleted: int = 0
    bytes_released: int = 0
    blobs_kept: list[str] = field(default_factory=list)  # deleter missing or failed
    jobs_deleted: int = 0


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


class Storage:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._deleters: dict[str, BlobDeleter] = {}

    # -- quota -----------------------------------------------------------

    def _bump(self, conn, module: str, space: str, delta: int) -> None:
        conn.execute(
            "INSERT INTO quota_usage (module, space, bytes, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (module, space) DO UPDATE SET "
            "bytes = MAX(0, bytes + excluded.bytes), updated_at = excluded.updated_at",
            (module, space, delta, _iso(_now())),
        )

    def add(self, module: str, space: str, delta: int) -> None:
        """Record bytes written (positive) or freed (negative) outside blob tracking."""
        conn = connect(self.db_path)
        try:
            self._bump(conn, module, space, delta)
        finally:
            conn.close()

    def set_limit(self, module: str, space: str, limit_bytes: int | None) -> None:
        conn = connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO quota_usage (module, space, bytes, limit_bytes, updated_at) "
                "VALUES (?, ?, 0, ?, ?) ON CONFLICT (module, space) DO UPDATE SET "
                "limit_bytes = excluded.limit_bytes, updated_at = excluded.updated_at",
                (module, space, limit_bytes, _iso(_now())),
            )
        finally:
            conn.close()

    def usage(self, module: str | None = None, space: str | None = None) -> list[Usage]:
        query, params = "SELECT module, space, bytes, limit_bytes FROM quota_usage WHERE 1 = 1", []
        if module:
            query, params = query + " AND module = ?", [*params, module]
        if space:
            query, params = query + " AND space = ?", [*params, space]
        conn = connect(self.db_path)
        try:
            return [
                Usage(**dict(r)) for r in conn.execute(query + " ORDER BY module, space", params)
            ]
        finally:
            conn.close()

    def check(self, module: str, space: str, incoming: int) -> None:
        """Raise :class:`QuotaExceeded` if writing ``incoming`` bytes would pass the limit."""
        for usage in self.usage(module, space):
            if usage.limit_bytes is not None and usage.bytes + incoming > usage.limit_bytes:
                raise QuotaExceeded(module, space, usage.bytes, incoming, usage.limit_bytes)

    # -- blobs -----------------------------------------------------------

    def on_release(self, module: str, deleter: BlobDeleter) -> None:
        self._deleters[module] = deleter

    def ref(self, module: str, blob: str, *, size: int, space: str = "default") -> int:
        """Add a reference; the first one accounts the blob's bytes. Returns the refcount."""
        conn = connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT refcount FROM blobs WHERE module = ? AND blob = ?", (module, blob)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO blobs (module, blob, space, size, refcount, created_at) "
                    "VALUES (?, ?, ?, ?, 1, ?)",
                    (module, blob, space, size, _iso(_now())),
                )
                self._bump(conn, module, space, size)
                count = 1
            else:
                conn.execute(
                    "UPDATE blobs SET refcount = refcount + 1, orphaned_at = NULL "
                    "WHERE module = ? AND blob = ?",
                    (module, blob),
                )
                count = row["refcount"] + 1
            conn.execute("COMMIT")
            return count
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def unref(self, module: str, blob: str) -> int:
        """Drop a reference. At zero the blob is orphaned, not deleted. Returns the refcount."""
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "UPDATE blobs SET refcount = refcount - 1, "
                "orphaned_at = CASE WHEN refcount = 1 THEN ? ELSE NULL END "
                "WHERE module = ? AND blob = ? AND refcount > 0 RETURNING refcount",
                (_iso(_now()), module, blob),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise SkyloftError(
                f"blob '{blob}' of module '{module}' has no reference to drop\n"
                f"  hint: call ref() when a node starts pointing at a blob"
            )
        return row["refcount"]

    def refcount(self, module: str, blob: str) -> int | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT refcount FROM blobs WHERE module = ? AND blob = ?", (module, blob)
            ).fetchone()
            return None if row is None else row["refcount"]
        finally:
            conn.close()

    # -- collection ------------------------------------------------------

    def gc(
        self,
        *,
        grace: timedelta = ORPHAN_GRACE,
        job_retention: timedelta = JOB_RETENTION,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> GcReport:
        now = now or _now()
        report = GcReport()
        conn = connect(self.db_path)
        try:
            orphans = conn.execute(
                "SELECT module, blob, space, size FROM blobs "
                "WHERE refcount = 0 AND orphaned_at <= ? ORDER BY orphaned_at",
                (_iso(now - grace),),
            ).fetchall()
        finally:
            conn.close()

        for row in orphans:
            deleter = self._deleters.get(row["module"])
            if deleter is None:
                report.blobs_kept.append(f"{row['module']}/{row['blob']}: module not loaded")
                continue
            if dry_run:
                report.blobs_deleted += 1
                report.bytes_released += row["size"]
                continue
            try:
                deleter(row["blob"])
            except Exception as exc:  # the next run retries; the row stays
                log.warning("gc: %s/%s not deleted: %s", row["module"], row["blob"], exc)
                report.blobs_kept.append(f"{row['module']}/{row['blob']}: {exc}")
                continue
            conn = connect(self.db_path)
            try:
                deleted = conn.execute(
                    "DELETE FROM blobs WHERE module = ? AND blob = ? AND refcount = 0",
                    (row["module"], row["blob"]),
                ).rowcount
                if deleted:
                    self._bump(conn, row["module"], row["space"], -row["size"])
            finally:
                conn.close()
            report.blobs_deleted += deleted
            report.bytes_released += row["size"] if deleted else 0

        cutoff = _iso(now - job_retention)
        conn = connect(self.db_path)
        try:
            where = "state IN ('done', 'failed', 'cancelled') AND finished_at <= ?"
            if dry_run:
                report.jobs_deleted = conn.execute(
                    f"SELECT COUNT(*) FROM jobs WHERE {where}", (cutoff,)
                ).fetchone()[0]
            else:
                report.jobs_deleted = conn.execute(
                    f"DELETE FROM jobs WHERE {where}", (cutoff,)
                ).rowcount
        finally:
            conn.close()
        return report


@dataclass(frozen=True, slots=True)
class ModuleStorage:
    """``ctx.storage``: the same hooks with the module id fixed."""

    module: str
    _storage: Storage

    def add(self, space: str, delta: int) -> None:
        self._storage.add(self.module, space, delta)

    def check(self, space: str, incoming: int) -> None:
        self._storage.check(self.module, space, incoming)

    def usage(self, space: str | None = None) -> list[Usage]:
        return self._storage.usage(self.module, space)

    def ref(self, blob: str, *, size: int, space: str = "default") -> int:
        return self._storage.ref(self.module, blob, size=size, space=space)

    def unref(self, blob: str) -> int:
        return self._storage.unref(self.module, blob)

    def on_release(self, deleter: BlobDeleter) -> BlobDeleter:
        """Register (or decorate) the function that deletes a blob's bytes during GC."""
        self._storage.on_release(self.module, deleter)
        return deleter
