"""P08-13: `skyloft start`, `stop` and `status`, against a fake Docker."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

import skyloft.deploy as deploy
from skyloft.cli import app
from skyloft.core.lockfile import lock_current
from skyloft.deploy import COMPOSE, init_instance, instance_status, start_instance
from skyloft.exit_codes import ExitCode
from tests.helpers import MINIMAL, write_module
from tests.test_deploy import FakeDocker

UP = [{"Service": "skyloft", "State": "running", "Health": "healthy"},
      {"Service": "caddy", "State": "running", "Health": ""}]  # fmt: skip
DOWN = [{**row, "State": "exited", "Health": ""} for row in UP]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "instance"
    init_instance(root, name="home", hostname="sky.example.org", port=8001, proxy="caddy")
    return root


def started(root: Path) -> None:
    start_instance(root, runner=FakeDocker(), probe=lambda _url: True, uid=1000, gid=1000)


def status(root: Path, rows: list[dict], core: str | None = "1.0.0") -> deploy.InstanceStatus:
    return instance_status(root, runner=FakeDocker(ps=rows), version=lambda _url: core)


def test_the_state_says_what_runs(root: Path) -> None:
    assert status(root, UP).state == "not started"  # `start` never ran: Docker is not asked
    started(root)
    assert status(root, UP).state == "running"
    assert status(root, DOWN, core=None).state == "stopped"
    assert status(root, [], core=None).state == "stopped"
    # Another program on the port is not this instance.
    assert status(root, DOWN).state == "stopped"
    assert status(root, UP, core=None).state == "degraded"
    assert status(root, [UP[0], DOWN[1]]).state == "degraded"
    sick = {**UP[1], "Health": "unhealthy"}
    assert status(root, [UP[0], sick]).state == "degraded"


def test_without_docker_the_state_is_unknown(root: Path) -> None:
    started(root)
    found = instance_status(root, runner=FakeDocker(missing=True), version=lambda _url: None)
    assert found.state == "unknown" and found.containers == []


def test_both_json_shapes_of_compose_are_read(root: Path) -> None:
    def older(argv, *, cwd=None):
        return subprocess.CompletedProcess(argv, 0, json.dumps(UP), "")  # one array

    started(root)
    assert [c["service"] for c in instance_status(root, runner=older).containers] == [
        "skyloft", "caddy"
    ]  # fmt: skip


def test_status_lists_what_start_would_apply(root: Path) -> None:
    started(root)
    assert status(root, UP).changes == []
    write_module(root / "modules", "demo", MINIMAL)
    lock, _ = lock_current(root / "modules")
    lock.save(root / "skyloft.lock")
    assert status(root, UP).changes == ["modules: changed since the last start"]
    started(root)
    assert status(root, UP).changes == []


def test_the_commands(root: Path, monkeypatch) -> None:
    runner = CliRunner()
    docker = FakeDocker(ps=UP)
    monkeypatch.setattr(deploy, "system_runner", docker)  # never the host's Docker
    monkeypatch.setattr(deploy, "core_version", lambda _url: "1.0.0")
    at = ["--dir", str(root)]

    early = runner.invoke(app, ["stop", *at])
    assert early.exit_code == ExitCode.FAILED and "never ran" in early.output
    fresh = runner.invoke(app, ["status", *at])
    assert fresh.exit_code == ExitCode.FAILED
    assert "home: not started" in fresh.output and "hint: skyloft start" in fresh.output

    started(root)
    up = runner.invoke(app, ["status", *at])
    assert up.exit_code == 0, up.output
    assert "home: running" in up.output and "https://sky.example.org" in up.output
    assert "version 1.0.0 (127.0.0.1:8001)" in up.output
    assert "skyloft: running (healthy)" in up.output and "hint" not in up.output

    done = runner.invoke(app, ["stop", *at])
    assert done.exit_code == 0 and "the data is kept" in done.output
    assert docker.calls[-1] == ["docker", "compose", "-f", COMPOSE, "stop"]
    assert (root / COMPOSE).is_file() and (root / "state").is_dir()

    docker.ps = DOWN
    down = runner.invoke(app, ["status", "--json", *at])
    assert down.exit_code == ExitCode.FAILED and json.loads(down.output)["state"] == "stopped"


def test_a_refused_stop_is_reported(root: Path, monkeypatch) -> None:
    started(root)

    def refuses(argv, *, cwd=None):
        return subprocess.CompletedProcess(argv, 1, "", "permission denied")

    monkeypatch.setattr(deploy, "system_runner", refuses)
    result = CliRunner().invoke(app, ["stop", "--dir", str(root)])
    assert result.exit_code == ExitCode.FAILED and "permission denied" in result.output


def test_restart_stops_only_what_can_start_again(root: Path) -> None:
    started(root)
    docker = FakeDocker()
    deploy.restart_instance(root, runner=docker, probe=lambda _u: True, uid=1000, gid=1000)
    verbs = [call[4] for call in docker.calls if call[:3] == ["docker", "compose", "-f"]]
    assert verbs == ["stop", "pull", "up"]
    absent = FakeDocker(missing=True)
    with pytest.raises(deploy.DeployError, match="not installed"):
        deploy.restart_instance(root, runner=absent)
    assert not absent.ran("stop")


def test_two_instances_cannot_share_a_name(root: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    deploy.init_instance(other, name="home")

    class Neighbour(FakeDocker):
        at = other

        def __call__(self, argv, *, cwd=None):
            done = super().__call__(argv, cwd=cwd)
            if argv[:2] == ["docker", "ps"]:
                assert "label=com.docker.compose.project=skyloft-home" in argv
                done.stdout = f"{self.at}\n"
            return done

    docker = Neighbour()
    with pytest.raises(deploy.DeployError, match="already called 'home'") as refused:
        deploy.start_instance(root, runner=docker)
    assert str(other) in str(refused.value) and not docker.ran("up")
    deploy.init_instance(tmp_path / "renamed", name="office")
    for harmless in (root, tmp_path / "moved-away", tmp_path / "renamed"):
        docker.at = harmless
        assert deploy.preflight(root, docker) == []


def test_logs_hand_over_to_compose(root: Path, monkeypatch) -> None:
    calls = []

    def run(argv, **_options):
        calls.append(argv[4:])
        return subprocess.CompletedProcess(argv, 0)

    at = ["--dir", str(root)]
    early = CliRunner().invoke(app, ["logs", *at])
    assert early.exit_code == ExitCode.FAILED and "skyloft start" in early.output
    started(root)
    monkeypatch.setattr(deploy.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(deploy.subprocess, "run", run)
    assert CliRunner().invoke(app, ["logs", *at]).exit_code == 0
    assert CliRunner().invoke(app, ["logs", "-f", "--tail", "5", "--all", *at]).exit_code == 0
    assert calls == [["logs", "--tail", "100", "skyloft"], ["logs", "--tail", "5", "--follow"]]


@pytest.mark.parametrize("command", ["start", "stop", "status", "restart"])
def test_outside_an_instance_they_name_init(tmp_path: Path, command: str) -> None:
    result = CliRunner().invoke(app, [command, "--dir", str(tmp_path)])
    assert result.exit_code == ExitCode.FAILED and "skyloft init" in result.output


def test_make_is_gone() -> None:
    assert CliRunner().invoke(app, ["make"]).exit_code == ExitCode.USAGE
