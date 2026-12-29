"""P05-08: long-running module tasks, supervised by the core."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.background import BackgroundTasks
from skyloft.core.errors import SkyloftError
from skyloft.core.logs import module_var
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

BACKEND = """
import asyncio

from skyloft.sdk import APIRouter

router = APIRouter()


def register(ctx):
    beats = ctx.state_dir / "beats"

    @ctx.background("sampler")
    async def sampler():
        try:
            while True:
                with beats.open("a") as handle:
                    handle.write("x")
                await asyncio.sleep(0.01)
        finally:
            (ctx.state_dir / "stopped").write_text("cleanly")

    @ctx.background("broken")
    async def broken():
        raise RuntimeError("no sensor")

    return router
"""


def quick(**overrides) -> BackgroundTasks:
    return BackgroundTasks(
        **{"first_delay": 0.01, "max_delay": 0.02, "healthy_after": 0.05} | overrides
    )


def until(check, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


async def eventually(check, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


def test_tasks_live_with_the_core_and_a_crash_only_degrades_the_module(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "demo", MINIMAL, BACKEND)
    app = create_app(settings_for(tmp_path, root))
    state = tmp_path / "state" / "modules" / "demo"
    assert not (state / "beats").exists()  # loading (doctor, gc) starts nothing

    with TestClient(app) as client:

        def module() -> dict:
            return client.get("/api/system/modules").json()["modules"][0]

        until(lambda: (state / "beats").exists() and module()["health"] == "degraded")
        shown = module()
        tasks = {task["name"]: task for task in shown["background"]}
        assert tasks["sampler"]["state"] == "running" and tasks["sampler"]["restarts"] == 0
        assert tasks["broken"]["state"] in ("restarting", "running")
        assert tasks["broken"]["last_error"] == "RuntimeError: no sensor"
        assert shown["last_error"]["where"] == "background"
        assert client.get("/api/health").status_code == 200
    assert (state / "stopped").read_text() == "cleanly"


def test_a_crash_restarts_then_is_forgiven() -> None:
    async def scenario() -> None:
        tasks, runs, failures, recovered = quick(), [], [], []
        tasks.on_failure = lambda module, message: failures.append((module, message))
        tasks.on_recovery = recovered.append

        async def flaky() -> None:
            runs.append(module_var.get())
            if len(runs) < 3:
                raise ValueError(f"try {len(runs)}")
            await asyncio.sleep(60)

        tasks.register("demo", "flaky", flaky)
        tasks.start()
        await eventually(lambda: recovered)
        shown = tasks.describe("demo")[0]
        await tasks.stop()
        assert runs == ["demo"] * 3  # logs and notifications carry the module
        assert failures == [
            ("demo", "flaky: ValueError: try 1"), ("demo", "flaky: ValueError: try 2")
        ]  # fmt: skip
        assert shown["state"] == "running" and shown["restarts"] == 2
        assert shown["last_error"] is None and recovered == ["demo"]
        assert tasks.describe("demo")[0]["state"] == "stopped"

    asyncio.run(scenario())


def test_a_module_recovers_only_when_all_its_tasks_do() -> None:
    async def scenario() -> None:
        tasks, recovered, count = quick(), [], []
        tasks.on_recovery = recovered.append

        async def once() -> None:
            count.append(1)
            if len(count) == 1:
                raise ValueError("first")
            await asyncio.sleep(60)

        async def never() -> None:
            raise ValueError("always")

        tasks.register("demo", "once", once)
        tasks.register("demo", "never", never)
        tasks.start()
        await eventually(lambda: tasks.describe("demo")[0]["restarts"] > 8)
        await tasks.stop()
        assert recovered == []

    asyncio.run(scenario())


def test_a_finished_task_is_not_started_again() -> None:
    async def scenario() -> None:
        tasks, runs = quick(), []

        async def short() -> None:
            runs.append(1)

        tasks.register("demo", "short", short)
        tasks.start()
        await asyncio.sleep(0.1)
        assert runs == [1] and tasks.describe("demo")[0]["state"] == "done"
        await tasks.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [SystemExit(1), asyncio.CancelledError()])
def test_no_exception_escapes_the_supervisor(error: BaseException) -> None:
    async def scenario() -> None:
        tasks = quick()

        async def nasty() -> None:
            raise error

        tasks.register("demo", "nasty", nasty)
        tasks.start()
        await eventually(lambda: tasks.describe("demo")[0]["restarts"] >= 2)
        await tasks.stop()

    asyncio.run(scenario())


def test_a_task_that_ignores_the_shutdown_does_not_hold_it() -> None:
    async def scenario() -> None:
        tasks, release = quick(stop_grace=0.05), asyncio.Event()

        async def stubborn() -> None:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

        tasks.register("demo", "stubborn", stubborn)
        tasks.start()
        await asyncio.sleep(0.02)
        started = time.monotonic()
        await tasks.stop()
        assert time.monotonic() - started < 2
        release.set()
        await asyncio.sleep(0.02)

    asyncio.run(scenario())


def test_bad_declarations_name_the_fix() -> None:
    tasks = quick()

    async def fine() -> None: ...

    def blocking() -> None: ...

    with pytest.raises(SkyloftError, match="async def"):
        tasks.register("demo", "blocking", blocking)
    with pytest.raises(SkyloftError, match="kebab-case"):
        tasks.register("demo", "Not Kebab", fine)
    tasks.register("demo", "fine", fine)
    with pytest.raises(SkyloftError, match="declared twice"):
        tasks.register("demo", "fine", fine)


def test_a_module_that_fails_to_load_leaves_no_task(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    broken = BACKEND.replace("    return router", "    raise RuntimeError('late failure')")
    write_module(root, "demo", MINIMAL, broken)
    app = create_app(settings_for(tmp_path, root))
    assert app.state.skyloft.registry.get("demo").state == "failed"
    assert app.state.skyloft.background.describe("demo") == []
