"""Persisted job queue: one queue for the core and every module.

A module declares its job kinds in ``[[jobs]]`` of its manifest, registers a handler with
``@ctx.job("kind")`` and enqueues with ``ctx.enqueue("kind", payload)``. The queue stores
every job in the core database, retries with exponential backoff, enforces a timeout,
honours cancellation, and after a restart requeues (or fails, with a reason) whatever was
running. A job never silently disappears.

Handlers receive a :class:`JobRun`; they may be ``async def`` or plain functions (run in a
thread). A plain function cannot be interrupted: on timeout or cancel its result is
ignored and the job is marked accordingly, so long sync handlers should check
``run.cancel_requested``.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from skyloft.core.authz import Principal, Role
from skyloft.core.db import connect
from skyloft.core.errors import Forbidden, SkyloftError
from skyloft.core.events import EventBus
from skyloft.core.logs import module_var, request_id_var

log = logging.getLogger(__name__)

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
FINAL = (DONE, FAILED, CANCELLED)
BACKOFF_BASE = timedelta(seconds=5)
BACKOFF_MAX = timedelta(minutes=30)
RESTART_REASON = "interrupted by a core restart"

Handler = Callable[["JobRun"], Any | Awaitable[Any]]
OWN_JOBS = "core:jobs.own"  # every role follows the jobs it queued


def principal_id(principal: dict[str, Any] | None) -> str | None:
    """The id of who queued a job (``job["principal"]``), ``None`` for core/schedules."""
    return principal.get("id") if isinstance(principal, dict) else None


class JobError(SkyloftError):
    """A job cannot be queued or run (unknown kind, bad payload)."""

    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds")


def backoff(attempt: int) -> timedelta:
    """Delay before attempt ``attempt + 1``: 5 s, 10 s, 20 s, … capped at 30 min."""
    return min(BACKOFF_BASE * (2 ** min(max(attempt - 1, 0), 20)), BACKOFF_MAX)


@dataclass(frozen=True, slots=True)
class JobSpec:
    module: str
    kind: str
    handler: Handler
    timeout_s: float = 300.0
    max_attempts: int = 3


@dataclass(slots=True)
class JobRun:
    """What a handler sees: payload, attempt, a cancel flag, and who queued the job.

    Check a permission for that principal with ``ctx.require(perm, job.principal)``.
    """

    id: str
    module: str
    kind: str
    payload: dict[str, Any]
    attempt: int
    _queue: JobQueue = field(repr=False)
    principal: Principal | None = None  # who queued it; None for the core or a schedule

    @property
    def cancel_requested(self) -> bool:
        return self._queue.get(self.id)["cancel_requested"]

    def progress(self, percent: float, message: str | None = None) -> None:
        """Report progress (0-100). Stored, and pushed to the UI as ``core.job.progress``."""
        value = min(max(float(percent), 0.0), 100.0)
        self._queue._update(self.id, progress=value, progress_message=message)


class JobQueue:
    def __init__(
        self,
        db_path: Path,
        *,
        concurrency: int = 4,
        poll_interval: float = 0.5,
        events: EventBus | None = None,
    ) -> None:
        self.db_path = db_path
        self.events = events
        self.on_failure: Callable[[str, str], None] | None = None  # (module, message)
        self.concurrency = concurrency
        self.poll_interval = poll_interval
        self._specs: dict[tuple[str, str], JobSpec] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._worker: asyncio.Task[None] | None = None
        self._wake: asyncio.Event | None = None
        self._stopping = False

    # -- registration ----------------------------------------------------

    def register(self, spec: JobSpec) -> None:
        self._specs[(spec.module, spec.kind)] = spec

    def registered(self, module: str, kind: str) -> bool:
        return (module, kind) in self._specs

    # -- producer side ---------------------------------------------------

    def enqueue(
        self,
        module: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        delay: timedelta | None = None,
        principal: Principal | None = None,
    ) -> str:
        """Store a job and return its id. Same idempotency key → same job, not a new one."""
        spec = self._specs.get((module, kind))
        if spec is None:
            raise JobError(
                f"job '{kind}' of module '{module}' has no handler.\n"
                f"  hint: declare it in [[jobs]] of module.toml and decorate a function "
                f"with @ctx.job('{kind}')"
            )
        body = json.dumps(payload or {})
        now = _now()
        job_id = uuid.uuid4().hex
        conn = connect(self.db_path)
        try:
            if idempotency_key is not None:
                row = conn.execute(
                    "SELECT id FROM jobs WHERE module = ? AND idempotency_key = ?",
                    (module, idempotency_key),
                ).fetchone()
                if row is not None:
                    return row["id"]
            conn.execute(
                "INSERT INTO jobs (id, module, kind, payload, max_attempts, timeout_s, "
                "idempotency_key, run_after, created_at, updated_at, principal) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    module,
                    kind,
                    body,
                    spec.max_attempts,
                    spec.timeout_s,
                    idempotency_key,
                    _iso(now + (delay or timedelta())),
                    _iso(now),
                    _iso(now),
                    _principal_json(principal),
                ),
            )
        finally:
            conn.close()
        self._emit(job_id)
        if self._wake is not None:
            self._wake.set()
        return job_id

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel a queued job now; ask a running one to stop. Final jobs are unchanged."""
        job = self.get(job_id)
        if job["state"] == QUEUED:
            self._finish(job_id, CANCELLED, error="cancelled before it started")
        elif job["state"] == RUNNING:
            self._update(job_id, cancel_requested=1)
            task = self._tasks.get(job_id)
            if task is not None:
                task.cancel()
        return self.get(job_id)

    # -- reading ---------------------------------------------------------

    def get(self, job_id: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise JobError(
                f"job '{job_id}' does not exist.\n  hint: list jobs with GET /api/system/jobs"
            )
        return _public(row)

    def counts(self) -> dict[str, int]:
        """Jobs by state, for metrics and readiness."""
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")
            return {row["state"]: row["n"] for row in rows}
        finally:
            conn.close()

    def list(self, *, module: str | None = None, state: str | None = None, limit: int = 100):
        query, params = "SELECT * FROM jobs WHERE 1 = 1", []
        if module:
            query += " AND module = ?"
            params.append(module)
        if state:
            query += " AND state = ?"
            params.append(state)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        conn = connect(self.db_path)
        try:
            return [_public(row) for row in conn.execute(query, params)]
        finally:
            conn.close()

    # -- worker side -----------------------------------------------------

    def recover(self) -> int:
        """At startup: whatever was running died with the previous process."""
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, attempts, max_attempts, cancel_requested FROM jobs WHERE state = ?",
                (RUNNING,),
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            if row["cancel_requested"]:
                self._finish(row["id"], CANCELLED, error=RESTART_REASON)
            elif row["attempts"] < row["max_attempts"]:
                self._update(
                    row["id"], state=QUEUED, last_error=RESTART_REASON, run_after=_iso(_now())
                )
            else:
                self._finish(row["id"], FAILED, error=f"{RESTART_REASON}, no attempt left")
        if rows:
            log.warning("jobs: %d interrupted job(s) recovered after restart", len(rows))
        return len(rows)

    def _claim_due(self, limit: int) -> list[dict[str, Any]]:
        """Atomically move due jobs that have a handler from queued to running."""
        if limit <= 0 or not self._specs:
            return []
        now = _iso(_now())
        conn = connect(self.db_path)
        claimed: list[dict[str, Any]] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state = ? AND run_after <= ? ORDER BY run_after",
                (QUEUED, now),
            ).fetchall()
            for row in rows:
                if (row["module"], row["kind"]) not in self._specs:
                    continue  # module not loaded right now: keep it queued, never drop it
                conn.execute(
                    "UPDATE jobs SET state = ?, attempts = attempts + 1, started_at = ?, "
                    "updated_at = ? WHERE id = ?",
                    (RUNNING, now, now, row["id"]),
                )
                claimed.append(dict(row) | {"attempts": row["attempts"] + 1})
                if len(claimed) >= limit:
                    break
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        for job in claimed:
            self._emit(job["id"])
        return claimed

    def _spawn_due(self) -> list[asyncio.Task[Any]]:
        tasks = []
        for job in self._claim_due(self.concurrency - len(self._tasks)):
            task = asyncio.create_task(self._execute(job))
            self._tasks[job["id"]] = task
            tasks.append(task)
        return tasks

    async def run_due(self) -> int:
        """Run the jobs due now, up to ``concurrency``, and wait for them. For tests and CLI."""
        tasks = self._spawn_due()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    async def _execute(self, job: dict[str, Any]) -> None:
        spec = self._specs[(job["module"], job["kind"])]
        # Runs in its own task: these context values cover the handler and its log lines.
        request_id_var.set(f"job:{job['id'][:12]}")
        module_var.set(job["module"])
        run = JobRun(
            id=job["id"],
            module=job["module"],
            kind=job["kind"],
            payload=json.loads(job["payload"]),
            attempt=job["attempts"],
            _queue=self,
            principal=_principal_from(job.get("principal")),
        )
        try:
            if inspect.iscoroutinefunction(spec.handler):
                call = spec.handler(run)
            else:
                call = asyncio.to_thread(spec.handler, run)
            result = await asyncio.wait_for(call, timeout=job["timeout_s"])
        except asyncio.CancelledError:
            if self._stopping:
                raise  # shutdown, not a cancel: recover() requeues it on the next start
            self._finish(job["id"], CANCELLED, error="cancelled while running")
        except TimeoutError:
            self._retry_or_fail(job, f"timed out after {job['timeout_s']:g} s")
        except Forbidden as exc:  # a denial does not heal with time: fail, never retry
            log.warning("job %s (%s/%s) refused: %s", job["id"], job["module"], job["kind"], exc)
            self._finish(job["id"], FAILED, error=f"Forbidden: {exc}")
        except Exception as exc:
            log.warning("job %s (%s/%s) failed: %s", job["id"], job["module"], job["kind"], exc)
            self._retry_or_fail(job, f"{type(exc).__name__}: {exc}")
        else:
            if self.get(job["id"])["cancel_requested"]:
                self._finish(job["id"], CANCELLED, error="cancelled while running")
            else:
                self._finish(job["id"], DONE, result=result)
        finally:
            self._tasks.pop(job["id"], None)
            if self._wake is not None:
                self._wake.set()

    def _retry_or_fail(self, job: dict[str, Any], reason: str) -> None:
        if self.get(job["id"])["cancel_requested"]:
            self._finish(job["id"], CANCELLED, error=reason)
        elif job["attempts"] < job["max_attempts"]:
            self._update(
                job["id"],
                state=QUEUED,
                last_error=reason,
                run_after=_iso(_now() + backoff(job["attempts"])),
            )
        else:
            self._finish(
                job["id"],
                FAILED,
                error=f"{reason} (attempt {job['attempts']}/{job['max_attempts']})",
            )

    def _finish(
        self, job_id: str, state: str, *, error: str | None = None, result: Any = None
    ) -> None:
        fields: dict[str, Any] = {"state": state, "finished_at": _iso(_now())}
        if state == FAILED and self.on_failure is not None:
            job = self.get(job_id)
            if job is not None:
                try:
                    self.on_failure(job["module"], f"{job['kind']}: {error or 'failed'}")
                except Exception:  # health bookkeeping must never break the queue
                    log.exception("jobs: failure hook raised for %s", job_id)
        if error is not None:
            fields["last_error"] = error
        if result is not None:
            try:
                fields["result"] = json.dumps(result)
            except TypeError:
                fields["result"] = json.dumps(repr(result))
        self._update(job_id, **fields)

    def _update(self, job_id: str, **fields: Any) -> None:
        fields["updated_at"] = _iso(_now())
        columns = ", ".join(f"{name} = ?" for name in fields)
        conn = connect(self.db_path)
        try:
            conn.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*fields.values(), job_id))
        finally:
            conn.close()
        if "state" in fields or "progress" in fields:
            self._emit(job_id)

    def _emit(self, job_id: str) -> None:
        """Publish the job's current state: ``core.job.<state>`` or ``core.job.progress``.

        Receivers need ``<module>:jobs`` (owner only unless the module grants it in
        ``[access]``); the principal who queued the job gets its own copy, so a member
        follows their job live. The payload never contains the job's input or result.
        """
        if self.events is None:
            return
        job = self.get(job_id)
        topic = (
            "progress" if job["state"] == RUNNING and job["progress"] is not None else job["state"]
        )
        data = {
            key: job[key]
            for key in (
                "id",
                "module",
                "kind",
                "state",
                "attempts",
                "max_attempts",
                "progress",
                "progress_message",
                "last_error",
                "run_after",
            )
        }
        try:
            self.events.publish(
                "core", f"core.job.{topic}", data, permission=f"{job['module']}:jobs"
            )
            owner = _principal_from(job.get("principal"))
            # The one who queued it gets a copy, unless the permission already covers them.
            if owner is not None and not self.events.authz.check(owner, f"{job['module']}:jobs"):
                self.events.publish(
                    "core", f"core.job.{topic}", data, permission=OWN_JOBS, to=owner.id
                )
        except Exception:  # an event problem must never break the queue
            log.exception("jobs: could not publish the state of %s", job_id)

    # -- lifecycle -------------------------------------------------------

    async def _loop(self) -> None:
        assert self._wake is not None
        while True:
            try:
                self._spawn_due()
            except Exception:  # the worker must outlive any single bad job
                log.exception("jobs: worker iteration failed")
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)

    @property
    def running(self) -> bool:
        """The worker loop is alive (readiness)."""
        return self._worker is not None and not self._worker.done()

    def start(self) -> None:
        self._stopping = False
        self.recover()
        self._wake = asyncio.Event()
        self._worker = asyncio.create_task(self._loop(), name="skyloft-jobs")

    async def stop(self) -> None:
        self._stopping = True
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
        # Running jobs stay 'running' in the database: recover() handles them next start.
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._wake = None


def _principal_json(principal: Principal | None) -> str | None:
    if principal is None:
        return None
    return json.dumps(
        {
            "id": principal.id,
            "name": principal.name,
            "role": str(principal.role),
            "auth": principal.auth,
        }
    )


def _principal_from(raw: str | dict[str, Any] | None) -> Principal | None:
    if not raw:
        return None
    data = json.loads(raw) if isinstance(raw, str) else raw
    return Principal(id=data["id"], name=data["name"], role=Role(data["role"]), auth=data["auth"])


def _public(row: Any) -> dict[str, Any]:
    job = dict(row)
    job["payload"] = json.loads(job["payload"])
    job["result"] = json.loads(job["result"]) if job["result"] is not None else None
    job["cancel_requested"] = bool(job["cancel_requested"])
    if job.get("principal"):
        job["principal"] = json.loads(job["principal"])
    return job
