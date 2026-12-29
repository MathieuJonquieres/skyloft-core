"""P08-07: container modules behind the core. A local server stands in for the container;
Docker itself (start, stop, logs) is driven through a fake runner."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft.app import create_app, probe_containers
from skyloft.cli import app as cli
from skyloft.config import Settings
from skyloft.core.authz import Principal, Role
from skyloft.core.lockfile import lock_current
from skyloft.deploy import init_instance, start_instance
from skyloft.exit_codes import ExitCode
from tests.browser import live_server
from tests.helpers import modules_root

FIXTURE = Path(__file__).parent / "fixtures" / "modules" / "container-fake"
PEOPLE = {
    "owner": Principal(),
    "max": Principal(id="max", name="Max", role=Role.MEMBER, auth="session"),
    "gus": Principal(id="gus", name="Gus", role=Role.GUEST, auth="session"),
}


def container() -> FastAPI:
    """What the module's image would serve."""
    upstream = FastAPI()

    @upstream.get("/")
    def root() -> dict:
        return {"ok": True}

    @upstream.get("/whoami")
    def whoami(request: Request) -> dict:
        return {
            "principal": json.loads(request.headers.get("x-skyloft-principal", "null")),
            "prefix": request.headers.get("x-forwarded-prefix"),
            "request_id": request.headers.get("x-request-id"),
            "query": dict(request.query_params),
        }

    @upstream.post("/echo")
    async def echo(request: Request) -> dict:
        return {"size": len(await request.body())}

    @upstream.get("/stream")
    def stream() -> StreamingResponse:
        return StreamingResponse(
            (f"data: {i}\n\n" for i in range(3)), media_type="text/event-stream"
        )

    return upstream


def core(tmp_path: Path, upstream: str) -> FastAPI:
    root = modules_root(tmp_path)
    shutil.copytree(FIXTURE, root / "container-fake")
    settings = Settings(
        home=tmp_path, modules_dir=root, state_dir=tmp_path / "state", log_level="warning",
        container_upstreams={"container-fake": upstream},
    )  # fmt: skip
    resolver = lambda c: PEOPLE[c.headers.get("x-user", "owner")]  # noqa: E731
    return create_app(settings, principal_resolver=resolver)


def as_(who: str) -> dict[str, str]:
    return {"x-user": who}


def test_requests_reach_the_container_with_the_principal(tmp_path: Path) -> None:
    with live_server(container()) as url:
        client = TestClient(core(tmp_path, url))
        spoof = {**as_("max"), "x-skyloft-principal": '{"id": "owner", "role": "owner"}'}
        seen = client.get("/api/m/container-fake/whoami?q=1", headers=spoof).json()
        assert seen["principal"] == {"id": "max", "name": "Max", "role": "member"}
        assert seen["prefix"] == "/api/m/container-fake" and seen["query"] == {"q": "1"}
        assert seen["request_id"]

        body = b"x" * 300_000
        echoed = client.post("/api/m/container-fake/echo", content=body, headers=as_("max"))
        assert echoed.json() == {"size": len(body)}
        streamed = client.get("/api/m/container-fake/stream", headers=as_("max"))
        assert streamed.text == "data: 0\n\ndata: 1\n\ndata: 2\n\n"
        assert streamed.headers["content-type"].startswith("text/event-stream")

        refused = client.get("/api/m/container-fake/whoami", headers=as_("gus"))
        assert refused.status_code == 403  # the guard runs before the proxy


def test_a_stopped_container_is_a_502_never_a_core_failure(tmp_path: Path) -> None:
    app = core(tmp_path, "http://127.0.0.1:9")  # nothing listens on the discard port
    client = TestClient(app)
    failed = client.get("/api/m/container-fake/whoami", headers=as_("max"))
    assert failed.status_code == 502 and failed.json()["code"] == "module_unavailable"
    assert "skyloft module logs container-fake" in failed.json()["hint"]
    assert client.get("/api/health").status_code == 200
    module = client.get("/api/system/modules").json()["modules"][0]
    assert module["state"] == "ok" and module["health"] == "degraded"
    assert module["last_error"]["where"] == "upstream"


def test_health_probe_marks_and_clears_degraded(tmp_path: Path) -> None:
    app = core(tmp_path, "http://127.0.0.1:9")
    runtime = app.state.skyloft
    asyncio.run(probe_containers(runtime.loader, runtime.registry))
    module = runtime.registry.get("container-fake")
    assert module.health == "degraded" and module.last_error["where"] == "health"

    with live_server(container()) as url:
        proxy = runtime.loader.proxies["container-fake"]
        asyncio.run(proxy.aclose())
        runtime.loader.proxies["container-fake"] = type(proxy)(
            "container-fake", url, runtime.registry.note_error
        )
        asyncio.run(probe_containers(runtime.loader, runtime.registry))
    assert module.health == "ok"


class FakeDocker:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, cwd=None):
        self.calls.append(list(argv))
        out = "27.3.1\n" if argv[:2] == ["docker", "version"] else "app-1 | listening\n"
        return subprocess.CompletedProcess(list(argv), 0, out, "")


@pytest.fixture
def deployed(tmp_path: Path, monkeypatch) -> tuple[Path, FakeDocker]:
    root = tmp_path / "srv"
    init_instance(root, name="home", hostname="skyloft.example.org", proxy="none")
    shutil.copytree(FIXTURE, root / "modules" / "container-fake")
    lock, _ = lock_current(root / "modules")
    lock.save(root / "skyloft.lock")
    docker = FakeDocker()
    monkeypatch.setattr("skyloft.deploy.system_runner", docker)
    start_instance(root, probe=lambda _u: True, uid=1000, gid=1000)
    monkeypatch.setenv("SKYLOFT_HOME", str(root))
    return root, docker


def test_start_stop_and_logs_touch_only_the_module(deployed) -> None:
    _root, docker = deployed
    runner = CliRunner()
    assert runner.invoke(cli, ["module", "stop", "container-fake"]).exit_code == 0
    assert docker.calls[-1][-2:] == ["stop", "mod-container-fake-app"]
    assert runner.invoke(cli, ["module", "start", "container-fake"]).exit_code == 0
    assert docker.calls[-1][-2:] == ["start", "mod-container-fake-app"]
    logs = runner.invoke(cli, ["module", "logs", "container-fake", "--tail", "20"])
    assert logs.exit_code == 0 and "listening" in logs.stdout
    assert docker.calls[-1][-3:] == ["--tail", "20", "mod-container-fake-app"]
    assert all("skyloft" not in call[-1:] for call in docker.calls[-3:])  # core untouched
    not_container = runner.invoke(cli, ["module", "stop", "hello"])
    assert not_container.exit_code == ExitCode.USAGE and "skyloft start" in not_container.output
