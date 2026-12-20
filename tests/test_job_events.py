"""P05-06: job lifecycle and progress events reach subscribers without polling."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import DefaultAuthorizer, Principal, Role
from skyloft.core.db import connect, core_db_path, migrate_core
from skyloft.core.events import EventBus
from skyloft.core.jobs import JobQueue, JobSpec
from tests.helpers import modules_root, settings_for, write_module

OWNER = Principal()
MEMBER = Principal(id="max", role=Role.MEMBER)
GUEST = Principal(id="gus", role=Role.GUEST)


def setup(tmp_path: Path, grants=None) -> tuple[EventBus, JobQueue]:
    migrate_core(tmp_path / "state")
    bus = EventBus(DefaultAuthorizer(grants or {}))
    return bus, JobQueue(core_db_path(tmp_path / "state"), events=bus)


def topics(bus: EventBus, principal: Principal = OWNER) -> list[str]:
    events, _ = bus.since(0, principal)
    return [e.topic for e in events]


def test_done_lifecycle_with_progress(tmp_path: Path) -> None:
    bus, queue = setup(tmp_path)

    def upload(job):
        for pct in (25, 50, 100):
            job.progress(pct, f"{pct}%")
        return "ok"

    queue.register(JobSpec("drive", "upload", upload))
    queue.enqueue("drive", "upload", {"secret": "do-not-leak"})
    asyncio.run(queue.run_due())

    assert topics(bus) == [
        "core.job.queued",
        "core.job.running",
        "core.job.progress",
        "core.job.progress",
        "core.job.progress",
        "core.job.done",
    ]
    events, _ = bus.since(0, OWNER)
    assert [e.data["progress"] for e in events[2:5]] == [25, 50, 100]
    assert events[3].data["progress_message"] == "50%"
    for event in events:
        assert "payload" not in event.data and "result" not in event.data
        assert "do-not-leak" not in str(event.data)


def test_retry_then_failure_events(tmp_path: Path) -> None:
    bus, queue = setup(tmp_path)

    def broken(job):
        raise RuntimeError("disk full")

    queue.register(JobSpec("drive", "broken", broken, max_attempts=2))
    job_id = queue.enqueue("drive", "broken")
    asyncio.run(queue.run_due())
    conn = connect(queue.db_path)
    conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job_id,))
    conn.close()
    asyncio.run(queue.run_due())

    assert topics(bus) == [
        "core.job.queued",
        "core.job.running",
        "core.job.queued",  # retry scheduled
        "core.job.running",
        "core.job.failed",
    ]
    events, _ = bus.since(0, OWNER)
    assert events[2].data["last_error"] == "RuntimeError: disk full"
    assert events[-1].data["attempts"] == 2


def test_cancel_event(tmp_path: Path) -> None:
    bus, queue = setup(tmp_path)
    queue.register(JobSpec("drive", "x", lambda job: None))
    queue.cancel(queue.enqueue("drive", "x"))
    assert topics(bus) == ["core.job.queued", "core.job.cancelled"]


def test_job_events_follow_the_module_jobs_permission(tmp_path: Path) -> None:
    bus, queue = setup(tmp_path, {"drive:jobs": Role.MEMBER})
    queue.register(JobSpec("drive", "x", lambda job: None))
    queue.register(JobSpec("vault", "y", lambda job: None))
    queue.enqueue("drive", "x")
    queue.enqueue("vault", "y")
    assert len(topics(bus, OWNER)) == 2
    assert [e.data["module"] for e in bus.since(0, MEMBER)[0]] == ["drive"]
    assert topics(bus, GUEST) == []


MODULE = """
[module]
id = "uploader"
name = "Uploader"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module reporting progress."

[entry]
runtime = "python"
backend = "backend.main:register"

[[jobs]]
id = "upload"

[access]
"uploader:jobs" = "member"
"""

BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()
CTX = {}


@router.post("/upload")
@permission("uploader:jobs")
def start():
    return {"job": CTX["ctx"].enqueue("upload")}


def register(ctx):
    CTX["ctx"] = ctx

    @ctx.job("upload")
    async def upload(job):
        job.progress(50)
        job.progress(100)

    return router
"""


def test_progress_reaches_the_sse_stream(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "uploader", MODULE, BACKEND)
    app = create_app(settings_for(tmp_path, root))
    app.state.skyloft.heartbeat_s = 0.05

    with TestClient(app) as client:
        job_id = client.post("/api/m/uploader/upload").json()["job"]
        seen = []
        with client.stream("GET", "/api/events", params={"since": 0}) as response:
            for line in response.iter_lines():
                if line.startswith("event: core.job."):
                    seen.append(line.removeprefix("event: core.job."))
                if seen and seen[-1] == "done":
                    break
    assert seen == ["queued", "running", "progress", "progress", "done"]
    assert app.state.skyloft.jobs.get(job_id)["progress"] == 100
