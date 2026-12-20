"""P05-05: cron parsing and the persisted scheduler."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.cron import Cron, CronError
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.jobs import DONE, JobQueue, JobSpec
from skyloft.core.manifest import load_manifest
from skyloft.core.scheduler import ScheduleDef, ScheduleError, Scheduler
from tests.helpers import modules_root, settings_for, write_module

T0 = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)  # a Monday


# -- cron ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "after", "expected"),
    [
        ("0 3 * * *", T0, datetime(2027, 3, 2, 3, 0, tzinfo=UTC)),
        ("*/15 * * * *", T0, datetime(2027, 3, 1, 12, 15, tzinfo=UTC)),
        (
            "30 8 * * 1-5",
            datetime(2027, 3, 5, 9, 0, tzinfo=UTC),
            datetime(2027, 3, 8, 8, 30, tzinfo=UTC),
        ),
        ("0 0 1 * *", T0, datetime(2027, 4, 1, 0, 0, tzinfo=UTC)),
        ("0 0 29 2 *", T0, datetime(2028, 2, 29, 0, 0, tzinfo=UTC)),
        ("0 12 13 * 5", T0, datetime(2027, 3, 5, 12, 0, tzinfo=UTC)),  # dom OR dow
        ("0 0 * * 7", T0, datetime(2027, 3, 7, 0, 0, tzinfo=UTC)),  # 7 = Sunday
    ],
)
def test_cron_next(expression: str, after: datetime, expected: datetime) -> None:
    assert Cron.parse(expression).next_after(after) == expected


def test_cron_in_a_time_zone() -> None:
    # 08:00 in Paris is 07:00 UTC in winter.
    assert Cron.parse("0 8 * * *").next_after(T0, "Europe/Paris") == datetime(
        2027, 3, 2, 7, 0, tzinfo=UTC
    )


def test_cron_skips_a_dst_gap() -> None:
    # 2027-03-28: Paris jumps from 02:00 to 03:00; 02:30 does not exist that day.
    after = datetime(2027, 3, 27, 12, 0, tzinfo=UTC)
    nxt = Cron.parse("30 2 * * *").next_after(after, "Europe/Paris")
    assert nxt == datetime(2027, 3, 29, 0, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("* * * *", "expected 5"),
        ("60 * * * *", "minute: '60' is outside 0-59"),
        ("a * * * *", "not a number"),
        ("0 0 31 2 *", "never fires"),
    ],
)
def test_cron_errors(expression: str, message: str) -> None:
    with pytest.raises(CronError, match=message):
        Cron.parse(expression).next_after(T0)


# -- scheduler ----------------------------------------------------------


@pytest.fixture
def parts(tmp_path: Path) -> tuple[JobQueue, Scheduler]:
    migrate_core(tmp_path / "state")
    queue = JobQueue(core_db_path(tmp_path / "state"))
    queue.register(JobSpec("demo", "ping", lambda job: "pong"))
    return queue, Scheduler(queue.db_path, queue)


def test_interval_fires_once_per_period(parts) -> None:
    queue, scheduler = parts
    scheduler.upsert(ScheduleDef("demo", "hb", "ping", "interval", "60"), origin="code", now=T0)
    assert scheduler.list()[0]["next_run"] == "2027-03-01T12:01:00+00:00"

    assert scheduler.tick(T0 + timedelta(seconds=30)) == []
    first = scheduler.tick(T0 + timedelta(seconds=61))
    assert len(first) == 1
    assert scheduler.tick(T0 + timedelta(seconds=62)) == []  # no double fire
    assert scheduler.list()[0]["next_run"] == "2027-03-01T12:02:00+00:00"
    assert len(scheduler.tick(T0 + timedelta(seconds=125))) == 1
    assert len(queue.list(module="demo")) == 2


def test_missed_runs_fire_once_then_resume_from_now(parts) -> None:
    _, scheduler = parts
    scheduler.upsert(ScheduleDef("demo", "hb", "ping", "interval", "60"), origin="code", now=T0)
    later = T0 + timedelta(hours=5)  # core was down for five hours
    assert len(scheduler.tick(later)) == 1
    assert scheduler.list()[0]["next_run"] == "2027-03-01T17:01:00+00:00"


def test_once_fires_then_is_spent(parts) -> None:
    queue, scheduler = parts
    at = (T0 + timedelta(minutes=10)).isoformat()
    scheduler.upsert(
        ScheduleDef("demo", "resume", "ping", "once", at, payload={"conv": 7}),
        origin="code",
        now=T0,
    )
    assert scheduler.tick(T0 + timedelta(minutes=9)) == []
    [job_id] = scheduler.tick(T0 + timedelta(minutes=10))
    assert queue.get(job_id)["payload"] == {"conv": 7}
    assert scheduler.list()[0]["next_run"] is None
    assert scheduler.tick(T0 + timedelta(days=1)) == []


def test_schedule_survives_restart_without_double_fire(parts) -> None:
    queue, scheduler = parts
    scheduler.upsert(ScheduleDef("demo", "c", "ping", "cron", "*/5 * * * *"), origin="code", now=T0)
    fire = T0 + timedelta(minutes=5)
    assert len(scheduler.tick(fire)) == 1

    # New process; the previous one may have crashed right after enqueueing.
    queue2 = JobQueue(queue.db_path)
    queue2.register(JobSpec("demo", "ping", lambda job: "pong"))
    scheduler2 = Scheduler(queue.db_path, queue2)
    assert scheduler2.list()[0]["next_run"] == "2027-03-01T12:10:00+00:00"
    assert scheduler2.tick(fire) == []
    assert len(queue2.list(module="demo")) == 1


def test_crash_between_enqueue_and_advance_is_deduplicated(parts) -> None:
    queue, scheduler = parts
    scheduler.upsert(ScheduleDef("demo", "hb", "ping", "interval", "60"), origin="code", now=T0)
    row = scheduler.list()[0]
    # Simulate the crash: the job exists but next_run was never advanced.
    first = queue.enqueue("demo", "ping", {}, idempotency_key=f"schedule:hb:{row['next_run']}")
    assert scheduler.tick(T0 + timedelta(seconds=61)) == [first]
    assert len(queue.list(module="demo")) == 1


def test_unchanged_definition_keeps_its_next_run(parts) -> None:
    _, scheduler = parts
    definition = ScheduleDef("demo", "hb", "ping", "interval", "60")
    scheduler.upsert(definition, origin="manifest", now=T0)
    scheduler.upsert(definition, origin="manifest", now=T0 + timedelta(seconds=50))
    assert scheduler.list()[0]["next_run"] == "2027-03-01T12:01:00+00:00"
    scheduler.upsert(
        ScheduleDef("demo", "hb", "ping", "interval", "120"), origin="manifest", now=T0
    )
    assert scheduler.list()[0]["next_run"] == "2027-03-01T12:02:00+00:00"


def test_absent_module_keeps_the_schedule_due(parts, tmp_path: Path) -> None:
    _, scheduler = parts
    scheduler.upsert(ScheduleDef("gone", "x", "ping", "interval", "60"), origin="code", now=T0)
    assert scheduler.tick(T0 + timedelta(hours=1)) == []
    assert scheduler.list(module="gone")[0]["next_run"] == "2027-03-01T12:01:00+00:00"


def test_sync_manifest_removes_dropped_schedules_only(parts) -> None:
    _, scheduler = parts
    scheduler.upsert(ScheduleDef("demo", "a", "ping", "interval", "60"), origin="manifest")
    scheduler.upsert(ScheduleDef("demo", "b", "ping", "interval", "60"), origin="manifest")
    scheduler.upsert(ScheduleDef("demo", "dyn", "ping", "interval", "60"), origin="code")
    scheduler.sync_manifest("demo", [ScheduleDef("demo", "a", "ping", "interval", "60")])
    assert sorted(s["id"] for s in scheduler.list()) == ["a", "dyn"]


def test_invalid_definitions(parts) -> None:
    _, scheduler = parts
    with pytest.raises(ScheduleError, match="positive number of seconds"):
        scheduler.upsert(ScheduleDef("demo", "x", "ping", "interval", "0"), origin="code")
    with pytest.raises(ScheduleError, match="no time zone"):
        scheduler.upsert(
            ScheduleDef("demo", "x", "ping", "once", "2027-01-01T00:00"), origin="code"
        )
    with pytest.raises(CronError, match="timezone: 'Mars/Base' is unknown"):
        scheduler.upsert(
            ScheduleDef("demo", "x", "ping", "cron", "* * * * *", "Mars/Base"), origin="code"
        )


# -- manifest and app ---------------------------------------------------

MODULE = """
[module]
id = "{id}"
name = "Ticker"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module with schedules."

[entry]
runtime = "python"
backend = "backend.main:register"

[[jobs]]
id = "tick"

[[schedules]]
id = "{schedule}"
job = "{job}"
{trigger}
"""

BACKEND = """
from datetime import datetime, timedelta, timezone

from skyloft.sdk import APIRouter

router = APIRouter()


def register(ctx):
    @ctx.job("tick")
    def tick(job):
        return job.payload.get("n", 0)

    ctx.schedule_once(
        "soon", "tick", datetime.now(timezone.utc) - timedelta(seconds=1), {"n": 1}
    )
    return router
"""


def manifest(
    module_id: str,
    *,
    schedule: str = "every-minute",
    job: str = "tick",
    trigger: str = "every = 60",
) -> str:
    return MODULE.format(id=module_id, schedule=schedule, job=job, trigger=trigger)


def test_manifest_schedule_and_code_schedule_through_the_app(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "ticker", manifest("ticker"), BACKEND)
    app = create_app(settings_for(tmp_path, root))

    with TestClient(app) as client:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            jobs = client.get("/api/system/jobs", params={"module": "ticker"}).json()["jobs"]
            if jobs and jobs[0]["state"] == DONE:
                break
            time.sleep(0.05)
        assert jobs[0]["result"] == 1  # the one-shot fired and ran
        schedules = {s["id"]: s for s in client.get("/api/system/schedules").json()["schedules"]}
        assert schedules["every-minute"]["origin"] == "manifest"
        assert schedules["every-minute"]["next_run"] is not None
        assert schedules["soon"]["origin"] == "code"
        assert schedules["soon"]["next_run"] is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"job": "nope"}, "runs job 'nope', which is not in [[jobs]]"),
        ({"trigger": ""}, "needs exactly one of cron or every"),
        ({"trigger": 'cron = "0 3 * *"'}, "expected 5"),
    ],
)
def test_manifest_schedule_errors(tmp_path: Path, kwargs: dict, message: str) -> None:
    path = write_module(modules_root(tmp_path), "bad", manifest("bad", **kwargs), BACKEND)
    with pytest.raises(Exception, match=message.replace("[", r"\[").replace("]", r"\]")):
        load_manifest(path / "module.toml")
