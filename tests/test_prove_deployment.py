"""P08-11: the deployment proof, tried with local processes instead of Docker."""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers import REPO

SCRIPT = REPO / "scripts" / "prove_deployment.py"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def machine(tmp_path: Path) -> dict[str, str]:
    """An environment whose ``docker`` is the shim, and with no systemd session."""
    tools, store = tmp_path / "bin", tmp_path / "store"
    tools.mkdir()
    store.mkdir()
    shim = REPO / "tests" / "docker_shim.py"
    docker = tools / "docker"
    docker.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(shim))} "$@"\n'
    )
    systemctl = tools / "systemctl"
    systemctl.write_text("#!/bin/sh\necho offline\nexit 1\n")
    for tool in (docker, systemctl):
        tool.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "SHIM_STORE": str(store),
        "SHIM_MODULE_PORT": str(free_port()),
        "TMPDIR": str(tmp_path),
    }


def prove(env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *argv], env=env, capture_output=True, text=True, timeout=120
    )


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="the shim reads /proc")
def test_the_whole_path_ends_on_ok(machine, tmp_path: Path) -> None:
    done = prove(machine, "--this-machine-is-disposable", "--port", str(free_port()), "--gate", "8")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.rstrip().endswith("ok: the deployment path works against this Docker")
    for step in (
        "stop and status",
        "container module",
        "isolation",
        "update",
        "rollback",
        "uninstall",
    ):
        assert f"== {step} ..." in done.stdout
    assert "never healthy, back on 9000.0.1" in done.stdout
    assert not list(tmp_path.glob("skyloft-proof-*"))  # nothing left behind


def test_it_refuses_a_machine_in_use(machine) -> None:
    silent = prove(machine)
    assert silent.returncode == 2 and "--this-machine-is-disposable" in silent.stderr
    busy = prove({**machine, "SHIM_OTHERS": "abc\ndef"}, "--this-machine-is-disposable")
    assert busy.returncode == 2 and "2 container(s) already here" in busy.stderr


def test_a_failing_step_stops_with_its_reason(machine, tmp_path: Path) -> None:
    taken = free_port()
    with socket.socket() as other:
        other.bind(("127.0.0.1", taken))
        other.listen()
        done = prove(machine, "--this-machine-is-disposable", "--port", str(taken), "--gate", "2")
    assert done.returncode == 1 and "FAILED:" in done.stderr and "not healthy" in done.stderr
    assert shutil.which("docker", path=machine["PATH"]).startswith(str(tmp_path))
