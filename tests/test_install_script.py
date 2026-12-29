"""P08-14: `install.sh`, with every tool replaced by one that only records its call."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from skyloft.deploy import docker_plan
from tests.helpers import REPO

SCRIPT = REPO / "install.sh"
pytestmark = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="a POSIX shell and an ordinary user"
)


class Machine:
    def __init__(self, tmp: Path) -> None:
        self.bin, self.home, self.log = tmp / "bin", tmp / "home", tmp / "calls"
        self.bin.mkdir()
        self.home.mkdir()
        self.log.touch()
        for name in ("sh", "sed", "tr", "grep", "id", "uname", "dirname", "cat", "mkdir"):
            (self.bin / name).symlink_to(shutil.which(name))
        for name in ("sudo", "apt-get", "curl"):
            self.tool(name)
        self.tool("sg", 'shift 2; exec sh -c "$1"')
        self.tool("uv")
        # `init` leaves what the script looks for on the next run.
        self.tool("skyloft", 'case "$1" in init) mkdir -p "$HOME/skyloft"; '
                             ': > "$HOME/skyloft/skyloft.toml" ;; esac')  # fmt: skip

    def tool(self, name: str, then: str = "") -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{then}\n')
        path.chmod(0o755)

    def run(self, *argv: str, script: str | None = None) -> subprocess.CompletedProcess[str]:
        command = ["sh", str(SCRIPT), *argv] if script is None else ["sh", "-s", "--", *argv]
        return subprocess.run(
            command, input=script, env={"PATH": str(self.bin), "HOME": str(self.home)},
            capture_output=True, text=True, timeout=30, start_new_session=True,
        )  # fmt: skip

    @property
    def calls(self) -> str:
        return self.log.read_text()


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def test_from_a_clone_with_docker(machine: Machine) -> None:
    machine.tool("docker")
    done = machine.run("--yes")
    assert done.returncode == 0, done.stderr
    calls = machine.calls
    assert "sudo" not in calls and "sg " not in calls
    root = machine.home / "skyloft"
    assert f"docker build --quiet -t skyloft:local {REPO}" in calls
    assert f"skyloft init --no-ask --dir {root} --image skyloft:local\n" in calls
    assert calls.rstrip().endswith(f"skyloft start --dir {root}")
    assert "Restart this machine" not in done.stdout
    machine.log.write_text("")
    again = machine.run("--yes")
    assert again.returncode == 0 and "its settings are kept" in again.stdout
    assert "skyloft init" not in machine.calls and "skyloft start" in machine.calls


def test_options_reach_init(machine: Machine) -> None:
    machine.tool("docker")
    done = machine.run("--dir", "/srv/it's here", "--", "--listen", "192.168.1.20")
    assert done.returncode == 0, done.stderr
    assert "--dir /srv/it's here --image skyloft:local --listen 192.168.1.20" in machine.calls


def test_docker_is_installed_and_usable_at_once(machine: Machine) -> None:
    # Appears with apt; refuses this session until `sg` (which sets IN_GROUP here).
    refuses = '[ "$1" != info ] || [ -n "${IN_GROUP:-}" ]'
    source = machine.bin / "docker.new"
    machine.tool("docker.new", refuses)
    source.write_text(source.read_text().replace("docker.new", "docker"))
    machine.tool("sudo", f'case "$*" in *install*) while read -r l; do echo "$l"; done < "{source}" '
                         f'> "{machine.bin}/docker"; chmod 755 "{machine.bin}/docker" ;; esac')  # fmt: skip
    (machine.bin / "chmod").symlink_to(shutil.which("chmod"))
    machine.tool("sg", 'shift 2; IN_GROUP=1 exec sh -c "$1"')
    done = machine.run("--yes", "--dir", str(machine.home / "it's here"))
    assert done.returncode == 0, done.stderr + machine.calls
    assert "usermod -aG docker" in machine.calls or "docker" in os.popen("id -nG").read().split()
    assert "'skyloft' 'start' '--dir'" in machine.calls
    assert f"skyloft start --dir {machine.home}/it's here" in machine.calls
    assert "Restart this machine once" in done.stdout


def test_the_packages_are_the_ones_the_core_names(monkeypatch) -> None:
    text = SCRIPT.read_text()
    for plugin in ("docker-compose", "docker-compose-v2"):
        monkeypatch.setattr("skyloft.deploy.compose_package", lambda plugin=plugin: plugin)
        assert f'"{docker_plan()[1].split(" -y ")[1]}"' in text


def test_piped_it_installs_the_release(machine: Machine) -> None:
    machine.tool("docker")
    done = machine.run("--yes", script=SCRIPT.read_text())
    assert done.returncode == 0, done.stderr
    assert "skyloft @ git+https://" in machine.calls and "docker build" not in machine.calls


def test_without_a_terminal_it_does_not_guess(machine: Machine) -> None:
    done = machine.run()
    assert done.returncode == 1 and "add --yes" in done.stderr
    assert "sudo" not in machine.calls


def test_wrong_options_and_places(machine: Machine) -> None:
    machine.tool("docker")
    assert "unknown option: --nope" in machine.run("--nope").stderr
    assert "holds the sources" in machine.run("--dir", str(REPO)).stderr
    assert "skyloft" not in machine.calls
