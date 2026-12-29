"""P08-06: `skyloft init` and `skyloft start` against a fake Docker (the VM runs the real one)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from skyloft.cli import app
from skyloft.core.doctor import check_docker
from skyloft.core.lockfile import lock_current
from skyloft.deploy import (
    CADDYFILE,
    COMPOSE,
    DeployError,
    init_instance,
    load_config,
    render_compose,
    start_instance,
)
from skyloft.exit_codes import ExitCode

FIXTURES = Path(__file__).parent / "fixtures" / "modules"


class FakeDocker:
    """Records every call; answers like a healthy Docker unless told otherwise."""

    def __init__(self, missing: bool = False, ps: list[dict] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.missing = missing
        self.ps = ps or []

    def __call__(self, argv, *, cwd=None):
        argv = list(argv)
        self.calls.append(argv)
        if self.missing:
            return subprocess.CompletedProcess(argv, 127, "", "docker: not found")
        out = ""
        if argv[:2] == ["docker", "version"]:
            out = "27.3.1\n"
        elif "ps" in argv:
            out = "\n".join(json.dumps(row) for row in self.ps)
        elif "logs" in argv:
            out = "skyloft-1  | Traceback: boom\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    def ran(self, word: str) -> bool:
        return any(word in call for call in self.calls)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "instance"
    init_instance(root, name="home", hostname="skyloft.example.org", proxy="caddy")
    return root


def with_container_module(root: Path) -> None:
    shutil.copytree(FIXTURES / "container-fake", root / "modules" / "container-fake")
    lock, _ = lock_current(root / "modules")
    lock.save(root / "skyloft.lock")


def test_init_writes_the_layout_and_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "instance"
    first = init_instance(root, name="home", hostname="skyloft.example.org", proxy="caddy")
    assert {"skyloft.toml", "machines.toml", "modules/", "state/"} <= set(first.written)
    assert (root / "state").stat().st_mode & 0o777 == 0o700
    assert any("3-2-1" in w for w in first.warnings)
    again = init_instance(root, name="home", hostname="skyloft.example.org", proxy="caddy")
    assert again.written == [] and "skyloft.toml" in again.kept
    config = load_config(root)
    assert config.url == "https://skyloft.example.org" and config.port == 8000


def test_changing_the_hostname_needs_consent(root: Path) -> None:
    with pytest.raises(DeployError) as exc:
        init_instance(root, name="home", hostname="other.example.org", proxy="caddy")
    assert "instance.hostname" in str(exc.value) and "passkeys" in str(exc.value)
    changed = init_instance(root, name="home", hostname="other.example.org", change_hostname=True)
    assert "skyloft.toml" in changed.written and changed.warnings


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"hostname": "Not A Host"}, "instance.hostname"),
        ({"name": "Home"}, "instance.name"),
        ({"proxy": "nginx"}, "server.proxy"),
        ({"port": 70000}, "server.port"),
    ],
)
def test_init_refuses_bad_values_with_a_hint(tmp_path: Path, kwargs, field) -> None:
    args = {"name": "home", "hostname": "skyloft.example.org", **kwargs}
    with pytest.raises(DeployError) as exc:
        init_instance(tmp_path / "x", **args)
    assert field in str(exc.value) and "hint:" in str(exc.value)


def test_compose_publishes_on_loopback_and_hardens_container_modules(root: Path) -> None:
    with_container_module(root)
    doc = yaml.safe_load(render_compose(root, load_config(root), 1000, 1000))
    core = doc["services"]["skyloft"]
    assert core["ports"] == ["127.0.0.1:8000:8000"] and core["user"] == "1000:1000"
    assert core["volumes"] == ["./:/data"] and core["environment"]["SKYLOFT_HOME"] == "/data"
    assert doc["services"]["caddy"]["ports"][:2] == ["127.0.0.1:80:80", "127.0.0.1:443:443"]
    module = doc["services"]["mod-container-fake-app"]
    assert module["image"] == "busybox:1.36" and "ports" not in module
    # The core's identity: it must be able to back up what the module writes.
    assert module["read_only"] is True and module["user"] == "1000:1000"
    assert module["security_opt"] == ["no-new-privileges:true"]
    assert module["volumes"] == [
        "./state/modules/container-fake:/state",
        "./state/cache/modules/container-fake:/cache",
    ]
    as_root = yaml.safe_load(render_compose(root, load_config(root), 0, 0))
    assert as_root["services"]["mod-container-fake-app"]["user"] == "10001:10001"


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        ("    privileged: true\n", "privileged"),
        ("    network_mode: host\n", "network_mode"),
        ('    ports: ["8080:8080"]\n', "ports"),
        ('    volumes: ["/etc:/host-etc"]\n', "volumes"),
        ("    volumes: [{type: bind, source: /, target: /host}]\n", "volumes"),
        ('    volumes: ["${HOME}:/home-of-the-operator"]\n', "volumes"),
        ("    env_file: /etc/environment\n", "env_file"),
        ("    user: root\n", "user"),
        ('    user: "0:0"\n', "user"),
    ],
)
def test_unsafe_fragments_are_refused(root: Path, extra: str, field: str) -> None:
    with_container_module(root)
    fragment = root / "modules" / "container-fake" / "compose.yaml"
    fragment.write_text(fragment.read_text() + extra)
    lock, _ = lock_current(root / "modules")
    lock.save(root / "skyloft.lock")
    with pytest.raises(DeployError) as exc:
        render_compose(root, load_config(root), 1000, 1000)
    assert field in str(exc.value) and "hint:" in str(exc.value)


def test_dry_run_changes_nothing(root: Path) -> None:
    docker = FakeDocker()
    report = start_instance(root, runner=docker, dry_run=True, uid=1000, gid=1000)
    assert not (root / COMPOSE).exists() and not (root / CADDYFILE).exists()
    assert any(step.startswith("would run: docker compose") for step in report.steps)
    assert not docker.ran("up")


def test_make_starts_gates_and_is_idempotent(root: Path) -> None:
    docker = FakeDocker()
    report = start_instance(root, runner=docker, probe=lambda _url: True, uid=1000, gid=1000)
    assert report.changed[:2] == [COMPOSE, CADDYFILE] and report.steps[-1] == "health gate: ok"
    assert "skyloft-updater.path" in report.changed  # the host side of updates
    assert docker.ran("up") and docker.ran("pull")
    assert "reverse_proxy skyloft:8000" in (root / CADDYFILE).read_text()
    again = start_instance(root, runner=FakeDocker(), probe=lambda _url: True, uid=1000, gid=1000)
    assert again.changed == [] and f"{COMPOSE}: unchanged" in again.steps


def test_a_failed_health_gate_shows_the_logs(root: Path) -> None:
    with pytest.raises(DeployError) as exc:
        start_instance(root, runner=FakeDocker(), probe=lambda _url: False, gate_seconds=0,
             sleep=lambda _s: None, uid=1000, gid=1000)  # fmt: skip
    assert "not healthy" in str(exc.value) and "Traceback: boom" in str(exc.value)


def test_preflight_shows_the_docker_plan_and_lock_drift(root: Path) -> None:
    with pytest.raises(DeployError) as exc:
        start_instance(root, runner=FakeDocker(missing=True))
    assert "sudo apt-get install -y docker.io" in str(exc.value)
    with_container_module(root)
    (root / "modules" / "container-fake" / "compose.yaml").write_text("services: {}\n")
    with pytest.raises(DeployError) as exc:
        start_instance(root, runner=FakeDocker())
    assert "lock drift: container-fake" in str(exc.value)


def test_doctor_reads_the_containers() -> None:
    healthy = FakeDocker(ps=[{"Service": "skyloft", "State": "running", "Health": "healthy"}])
    checks = check_docker(Path("."), healthy)
    assert [(c.name, c.level) for c in checks] == [("docker", "ok"), ("compose", "ok")]
    down = FakeDocker(ps=[{"Service": "caddy", "State": "exited", "Health": ""}])
    assert check_docker(Path("."), down)[-1].details == ["caddy: exited"]
    assert check_docker(Path("."), FakeDocker(missing=True))[0].level == "error"


def test_cli_init_then_make_dry_run(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "srv"
    runner = CliRunner()
    made = runner.invoke(app, ["init", "--hostname", "skyloft.example.org", "--dir", str(root)])
    assert made.exit_code == 0 and "wrote skyloft.toml" in made.output
    bad = runner.invoke(app, ["init", "--hostname", "x.example.org", "--dir", str(root)])
    assert bad.exit_code == ExitCode.USAGE and "--change-hostname" in bad.output
    docker = FakeDocker()
    monkeypatch.setattr("skyloft.deploy.system_runner", docker)  # never the host's Docker
    plan = runner.invoke(app, ["start", "--dry-run", "--dir", str(root)])
    assert plan.exit_code == 0, plan.output
    assert "dry run: nothing written or started" in plan.output
    assert docker.calls and not (root / COMPOSE).exists()
