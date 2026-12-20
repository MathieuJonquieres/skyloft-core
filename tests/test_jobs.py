"""P05-04: persisted job queue with retries, timeout, cancellation and restart recovery."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.db import connect, core_db_path, migrate_core
from skyloft.core.jobs import (
    CANCELLED,
    DONE,
    FAILED,
    QUEUED,
    RESTART_REASON,
    RUNNING,
    JobError,
    JobQueue,
    JobSpec,
    backoff,
)
from tests.helpers import modules_root, settings_for, write_module


@pytest.fixture
def queue(tmp_path: Path) -> JobQueue:
    migrate_core(tmp_path / "state")
    return JobQueue(core_db_path(tmp_path / "state"))


def make_due(queue: JobQueue, job_id: str) -> None:
    """Skip the backoff delay without sleeping."""
    conn = connect(queue.db_path)
    conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job_id,))
    conn.close()


def run(queue: JobQueue) -> int:
    return asyncio.run(queue.run_due())


def test_enqueue_and_run_async_and_sync_handlers(queue: JobQueue) -> None:
    async def double(job):
        return job.payload["n"] * 2

    queue.register(JobSpec("demo", "double", double))
    queue.register(JobSpec("demo", "upper", lambda job: job.payload["s"].upper()))
    a = queue.enqueue("demo", "double", {"n": 21})
    b = queue.enqueue("demo", "upper", {"s": "ok"})
    assert queue.get(a)["state"] == QUEUED

    assert run(queue) == 2
    assert queue.get(a)["state"] == DONE
    assert queue.get(a)["result"] == 42
    assert queue.get(b)["result"] == "OK"
    assert queue.get(a)["attempts"] == 1


def test_idempotency_key_returns_the_same_job(queue: JobQueue) -> None:
    queue.register(JobSpec("demo", "x", lambda job: None))
    first = queue.enqueue("demo", "x", idempotency_key="upload-42")
    assert queue.enqueue("demo", "x", idempotency_key="upload-42") == first
    assert queue.enqueue("demo", "x", idempotency_key="upload-43") != first
    assert len(queue.list(module="demo")) == 2


def test_unknown_kind_is_refused_with_a_hint(queue: JobQueue) -> None:
    with pytest.raises(JobError, match=r"hint: declare it in \[\[jobs\]\]"):
        queue.enqueue("demo", "missing")


def test_retry_with_backoff_then_success(queue: JobQueue) -> None:
    calls = []

    def flaky(job):
        calls.append(job.attempt)
        if job.attempt < 3:
            raise RuntimeError("network down")
        return "ok"

    queue.register(JobSpec("demo", "flaky", flaky, max_attempts=3))
    job_id = queue.enqueue("demo", "flaky")

    run(queue)
    job = queue.get(job_id)
    assert job["state"] == QUEUED and job["last_error"] == "RuntimeError: network down"
    assert run(queue) == 0  # backoff: not due yet

    make_due(queue, job_id)
    run(queue)
    make_due(queue, job_id)
    run(queue)
    assert calls == [1, 2, 3]
    assert queue.get(job_id)["state"] == DONE


def test_failure_after_last_attempt_keeps_the_reason(queue: JobQueue) -> None:
    def broken(job):
        raise ValueError("bad payload")

    queue.register(JobSpec("demo", "broken", broken, max_attempts=2))
    job_id = queue.enqueue("demo", "broken")
    run(queue)
    make_due(queue, job_id)
    run(queue)
    job = queue.get(job_id)
    assert job["state"] == FAILED
    assert job["last_error"] == "ValueError: bad payload (attempt 2/2)"


def test_backoff_grows_and_is_capped() -> None:
    assert backoff(1) == timedelta(seconds=5)
    assert backoff(2) == timedelta(seconds=10)
    assert backoff(50) == timedelta(minutes=30)


def test_timeout(queue: JobQueue) -> None:
    async def slow(job):
        await asyncio.sleep(5)

    queue.register(JobSpec("demo", "slow", slow, timeout_s=0.05, max_attempts=1))
    job_id = queue.enqueue("demo", "slow")
    run(queue)
    job = queue.get(job_id)
    assert job["state"] == FAILED
    assert job["last_error"].startswith("timed out after 0.05 s")


def test_cancel_queued_job(queue: JobQueue) -> None:
    queue.register(JobSpec("demo", "x", lambda job: "ran"))
    job_id = queue.enqueue("demo", "x")
    assert queue.cancel(job_id)["state"] == CANCELLED
    assert run(queue) == 0
    assert queue.get(job_id)["result"] is None


def test_cancel_running_job(queue: JobQueue) -> None:
    started = asyncio.Event()

    async def long(job):
        started.set()
        await asyncio.sleep(5)

    queue.register(JobSpec("demo", "long", long))

    async def scenario() -> None:
        job_id = queue.enqueue("demo", "long")
        runner = asyncio.create_task(queue.run_due())
        await started.wait()
        assert queue.get(job_id)["state"] == RUNNING
        queue.cancel(job_id)
        await runner
        job = queue.get(job_id)
        assert job["state"] == CANCELLED
        assert job["last_error"] == "cancelled while running"

    asyncio.run(scenario())


def test_restart_requeues_or_fails_with_a_reason(queue: JobQueue) -> None:
    queue.register(JobSpec("demo", "x", lambda job: "again", max_attempts=2))
    resumable = queue.enqueue("demo", "x")
    exhausted = queue.enqueue("demo", "x")
    conn = connect(queue.db_path)
    conn.execute("UPDATE jobs SET state = 'running', attempts = 1 WHERE id = ?", (resumable,))
    conn.execute("UPDATE jobs SET state = 'running', attempts = 2 WHERE id = ?", (exhausted,))
    conn.close()

    restarted = JobQueue(queue.db_path)  # a new process
    restarted.register(JobSpec("demo", "x", lambda job: "again", max_attempts=2))
    assert restarted.recover() == 2

    assert restarted.get(resumable)["state"] == QUEUED
    assert restarted.get(resumable)["last_error"] == RESTART_REASON
    assert restarted.get(exhausted)["state"] == FAILED
    assert RESTART_REASON in restarted.get(exhausted)["last_error"]

    run(restarted)
    assert restarted.get(resumable)["state"] == DONE
    assert restarted.get(resumable)["result"] == "again"


def test_job_of_an_absent_module_stays_queued(queue: JobQueue) -> None:
    queue.register(JobSpec("demo", "x", lambda job: None))
    job_id = queue.enqueue("demo", "x")
    other = JobQueue(queue.db_path)  # 'demo' not loaded in this process
    other.register(JobSpec("else", "y", lambda job: None))
    assert run(other) == 0
    assert other.get(job_id)["state"] == QUEUED


MODULE = """
[module]
id = "worker"
name = "Worker"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with a job."

[entry]
runtime = "python"
backend = "backend.main:register"

[[jobs]]
id = "greet"
timeout = 10
attempts = 2
"""

BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()
CTX = {}


@router.post("/greet")
@permission("worker:run")
def start(name: str):
    return {"job": CTX["ctx"].enqueue("greet", {"name": name})}


def register(ctx):
    CTX["ctx"] = ctx

    @ctx.job("greet")
    async def greet(job):
        return f"hello {job.payload['name']}"

    return router
"""


def test_module_job_runs_through_the_app_worker(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "worker", MODULE, BACKEND)
    app = create_app(settings_for(tmp_path, root))

    with TestClient(app) as client:  # the context manager starts the worker (lifespan)
        job_id = client.post("/api/m/worker/greet", params={"name": "sky"}).json()["job"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = client.get("/api/system/jobs", params={"module": "worker"}).json()["jobs"][0]
            if job["state"] == DONE:
                break
            time.sleep(0.05)
        assert job["id"] == job_id
        assert job["state"] == DONE and job["result"] == "hello sky"
        assert job["max_attempts"] == 2 and job["timeout_s"] == 10
        assert client.post(f"/api/system/jobs/{job_id}/cancel").json()["state"] == DONE
        assert client.post("/api/system/jobs/nope/cancel").status_code == 404


UNDECLARED = BACKEND.replace('@ctx.job("greet")', '@ctx.job("other")')


def test_undeclared_job_fails_the_module_with_a_hint(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "worker2", MODULE.replace('"worker"', '"worker2"'), UNDECLARED)
    client = TestClient(create_app(settings_for(tmp_path, root)))
    module = client.get("/api/system/modules").json()["modules"][0]
    assert module["state"] == "failed"
    assert "jobs: job 'other' is registered in code but not declared" in module["error"]
    assert 'hint: add [[jobs]] with id = "other"' in module["error"]
