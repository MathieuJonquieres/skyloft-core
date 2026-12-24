"""Persisted scheduler: interval, cron and one-shot schedules that enqueue jobs.

One scheduler for the whole instance. A schedule belongs to a module and names one of
that module's job kinds. Firing is "enqueue first, then advance": the job is queued with
the idempotency key ``schedule:<id>:<fire time>``, so a crash between the two steps
re-enqueues the same key on the next tick and is deduplicated — no double fire, no lost
fire. Runs missed while the core was down fire once on restart, then the schedule
continues from now.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from skyloft.core.cron import Cron, zone_info
from skyloft.core.db import connect
from skyloft.core.errors import SkyloftError
from skyloft.core.jobs import JobQueue

log = logging.getLogger(__name__)

Kind = Literal["interval", "cron", "once"]
Origin = Literal["manifest", "code"]


class ScheduleError(SkyloftError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class ScheduleDef:
    module: str
    id: str
    job: str
    kind: Kind
    spec: str
    tz: str = "UTC"
    payload: dict[str, Any] | None = None

    def validate(self) -> None:
        zone_info(self.tz)
        if self.kind == "interval":
            if not self.spec.isdigit() or int(self.spec) < 1:
                raise ScheduleError(
                    f"schedule '{self.id}': every: '{self.spec}' is not a positive number of "
                    f"seconds\n  hint: every = 3600 runs it hourly"
                )
        elif self.kind == "cron":
            Cron.parse(self.spec)
        else:
            _parse_at(self.spec, self.id)

    def first_run(self, now: datetime) -> datetime:
        if self.kind == "interval":
            return now + timedelta(seconds=int(self.spec))
        if self.kind == "cron":
            return Cron.parse(self.spec).next_after(now, self.tz)
        return _parse_at(self.spec, self.id)

    def next_after_fire(self, fired: datetime, now: datetime) -> datetime | None:
        if self.kind == "interval":
            every = timedelta(seconds=int(self.spec))
            following = fired + every
            return following if following > now else now + every
        if self.kind == "cron":
            return Cron.parse(self.spec).next_after(now, self.tz)
        return None


def _parse_at(text: str, schedule_id: str) -> datetime:
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise ScheduleError(
            f"schedule '{schedule_id}': at: '{text}' is not ISO 8601\n"
            f"  hint: pass an aware datetime, e.g. 2027-01-01T14:10:00+01:00"
        ) from None
    if value.tzinfo is None:
        raise ScheduleError(
            f"schedule '{schedule_id}': at: '{text}' has no time zone\n"
            f"  hint: pass an aware datetime (UTC or with an offset)"
        )
    return value.astimezone(UTC)


class Scheduler:
    def __init__(self, db_path: Path, jobs: JobQueue, *, poll_interval: float = 1.0) -> None:
        self.db_path = db_path
        self.jobs = jobs
        self.poll_interval = poll_interval
        self._task: asyncio.Task[None] | None = None

    # -- definitions -----------------------------------------------------

    def upsert(
        self, definition: ScheduleDef, *, origin: Origin, now: datetime | None = None
    ) -> None:
        """Create or update a schedule. An unchanged definition keeps its next run."""
        definition.validate()
        now = now or _now()
        payload = json.dumps(definition.payload or {})
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT job, payload, kind, spec, tz, next_run FROM schedules "
                "WHERE module = ? AND id = ?",
                (definition.module, definition.id),
            ).fetchone()
            same = row is not None and (
                row["job"],
                row["payload"],
                row["kind"],
                row["spec"],
                row["tz"],
            ) == (definition.job, payload, definition.kind, definition.spec, definition.tz)
            if same and (row["next_run"] is not None or definition.kind == "once"):
                return
            conn.execute(
                "INSERT INTO schedules (module, id, job, payload, kind, spec, tz, origin, "
                "next_run, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (module, id) DO UPDATE SET job = excluded.job, "
                "payload = excluded.payload, kind = excluded.kind, spec = excluded.spec, "
                "tz = excluded.tz, origin = excluded.origin, next_run = excluded.next_run, "
                "updated_at = excluded.updated_at",
                (
                    definition.module,
                    definition.id,
                    definition.job,
                    payload,
                    definition.kind,
                    definition.spec,
                    definition.tz,
                    origin,
                    _iso(definition.first_run(now)),
                    _iso(now),
                    _iso(now),
                ),
            )
        finally:
            conn.close()

    def sync_manifest(self, module: str, definitions: list[ScheduleDef]) -> None:
        """Make the manifest the truth for this module's manifest-origin schedules."""
        for definition in definitions:
            self.upsert(definition, origin="manifest")
        keep = [d.id for d in definitions]
        conn = connect(self.db_path)
        try:
            marks = ",".join("?" * len(keep))
            clause = f" AND id NOT IN ({marks})" if keep else ""
            conn.execute(
                f"DELETE FROM schedules WHERE module = ? AND origin = 'manifest'{clause}",
                (module, *keep),
            )
        finally:
            conn.close()

    def remove(self, module: str, schedule_id: str) -> bool:
        conn = connect(self.db_path)
        try:
            cur = conn.execute(
                "DELETE FROM schedules WHERE module = ? AND id = ?", (module, schedule_id)
            )
            return cur.rowcount > 0
        finally:
            conn.close()

    def list(self, module: str | None = None) -> list[dict[str, Any]]:
        query, params = "SELECT * FROM schedules", ()
        if module:
            query, params = query + " WHERE module = ?", (module,)
        conn = connect(self.db_path)
        try:
            rows = conn.execute(query + " ORDER BY next_run IS NULL, next_run", params).fetchall()
        finally:
            conn.close()
        return [dict(row) | {"payload": json.loads(row["payload"])} for row in rows]

    # -- firing ----------------------------------------------------------

    def tick(self, now: datetime | None = None) -> list[str]:
        """Enqueue every due schedule whose job has a handler; return the job ids."""
        now = now or _now()
        conn = connect(self.db_path)
        try:
            due = conn.execute(
                "SELECT * FROM schedules WHERE next_run IS NOT NULL AND next_run <= ? "
                "ORDER BY next_run",
                (_iso(now),),
            ).fetchall()
        finally:
            conn.close()

        fired: list[str] = []
        for row in due:
            if not self.jobs.registered(row["module"], row["job"]):
                continue  # module not loaded: stays due, fires when it is back
            definition = ScheduleDef(
                row["module"],
                row["id"],
                row["job"],
                row["kind"],
                row["spec"],
                row["tz"],
                json.loads(row["payload"]),
            )
            fire_time = datetime.fromisoformat(row["next_run"])
            job_id = self.jobs.enqueue(
                row["module"],
                row["job"],
                definition.payload,
                idempotency_key=f"schedule:{row['id']}:{row['next_run']}",
            )
            following = definition.next_after_fire(fire_time, now)
            conn = connect(self.db_path)
            try:
                # Conditional: a concurrent tick that already advanced it changes nothing.
                conn.execute(
                    "UPDATE schedules SET next_run = ?, last_run = ?, last_job = ?, "
                    "updated_at = ? WHERE module = ? AND id = ? AND next_run = ?",
                    (
                        _iso(following) if following else None,
                        _iso(now),
                        job_id,
                        _iso(now),
                        row["module"],
                        row["id"],
                        row["next_run"],
                    ),
                )
            finally:
                conn.close()
            fired.append(job_id)
        return fired

    # -- lifecycle -------------------------------------------------------

    @property
    def running(self) -> bool:
        """The scheduling loop is alive (readiness)."""
        return self._task is not None and not self._task.done()

    async def _loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # one bad schedule must not stop the others
                log.exception("scheduler: tick failed")
            await asyncio.sleep(self.poll_interval)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="skyloft-scheduler")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
