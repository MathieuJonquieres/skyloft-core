"""P08-12: the core says when `skyloft start` must run again, and what for."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import skyloft.deploy as deploy
from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.config import Settings
from skyloft.core.backup import snapshot
from skyloft.core.db import migrate_core
from skyloft.core.doctor import check_deployment
from skyloft.core.lockfile import lock_current
from skyloft.deploy import (
    COMPOSE,
    compose_package,
    deployment_state,
    docker_plan,
    init_instance,
    render_compose,
    start_instance,
)
from skyloft.exit_codes import ExitCode
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import MINIMAL, settings_for, write_module
from tests.test_deploy import FakeDocker, with_container_module


def run_make(root: Path) -> None:
    start_instance(root, runner=FakeDocker(), probe=lambda _url: True, uid=1000, gid=1000)


def relock(root: Path) -> None:
    lock, _ = lock_current(root / "modules")
    lock.save(root / "skyloft.lock")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "instance"
    init_instance(root, name="home", hostname="sky.example.org", port=8001, proxy="caddy")
    run_make(root)
    return root


def edit(root: Path, old: str, new: str) -> None:
    path = root / "skyloft.toml"
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_a_container_module_waits_for_make(root: Path) -> None:
    assert deployment_state(root).changes == []
    with_container_module(root)
    state = deployment_state(root)
    assert state.changes == ["service mod-container-fake-app: not created yet"]
    assert state.command == f"cd {root} && skyloft start"
    assert check_deployment(root).level == "warn" and check_deployment(root).hint == state.command
    run_make(root)
    assert deployment_state(root).changes == [] and check_deployment(root).level == "ok"

    shutil.rmtree(root / "modules" / "container-fake")
    relock(root)
    assert deployment_state(root).changes == ["service mod-container-fake-app: no longer needed"]


def test_an_edited_setting_is_named(root: Path) -> None:
    edit(root, "port = 8001", "port = 8002")
    assert deployment_state(root).changes == ["service skyloft: ports changed"]
    edit(root, "sky.example.org", "new.example.org")
    assert "Caddyfile: changed" in deployment_state(root).changes


def test_the_command_survives_a_space_in_the_path(tmp_path: Path) -> None:
    root = tmp_path / "my instance"
    init_instance(root, name="home", hostname="sky.example.org", proxy="caddy")
    run_make(root)
    edit(root, "port = 8000", "port = 8002")
    assert deployment_state(root).command == f"cd '{root}' && skyloft start"


def test_a_broken_file_is_reported_not_raised(root: Path) -> None:
    (root / COMPOSE).write_text("services: {}\n")
    assert deployment_state(root).changes == ["compose.yml: not a file `skyloft start` wrote"]
    run_make(root)
    (root / "skyloft.toml").write_text("format = [")
    assert "invalid TOML" in deployment_state(root).changes[0]


def test_an_instance_run_without_make_has_nothing_to_apply(tmp_path: Path) -> None:
    assert deployment_state(tmp_path) is None


def test_the_same_answer_from_inside_the_container(tmp_path: Path, monkeypatch) -> None:
    """There the root is /data, and the disks named in skyloft.toml are elsewhere."""
    root = tmp_path / "instance"
    init_instance(root, name="home", hostname="sky.example.org", cache=str(tmp_path / "hdd"),
                  backups=str(root / "snapshots"))  # fmt: skip
    with_container_module(root)
    run_make(root)
    inside = tmp_path / "data"
    root.rename(inside)  # what the bind mount looks like: other path, same directories
    state = deployment_state(inside)
    assert state.changes == []
    edit(inside, "port = 8000", "port = 8002")
    assert deployment_state(inside).command == f"cd {root} && skyloft start"  # the host's path


def test_an_older_command_on_the_host_is_updated_first(root: Path, monkeypatch) -> None:
    monkeypatch.setattr(deploy, "__version__", "99.0.0")
    edit(root, "port = 8001", "port = 8002")
    assert deployment_state(root).command == (
        f"cd {root} && uv tool upgrade skyloft && skyloft start"
    )


def test_make_recreates_the_core_when_the_modules_change(root: Path) -> None:
    def label() -> str:
        core = yaml.safe_load((root / COMPOSE).read_text())["services"]["skyloft"]
        return core["labels"]["org.skyloft.modules"]

    before = label()
    write_module(root / "modules", "demo", MINIMAL)
    relock(root)
    assert deployment_state(root).changes == []  # the file is right, the core is not restarted
    run_make(root)
    assert label() != before


def test_the_core_knows_its_modules_changed_since_it_started(root: Path) -> None:
    app = create_app(settings_for(root, root / "modules"))
    client = TestClient(app)
    assert client.get("/api/system/update").json()["deployment"] == {
        "changes": [], "command": None
    }  # fmt: skip
    write_module(root / "modules", "demo", MINIMAL)
    relock(root)
    body = client.get("/api/system/update").json()["deployment"]
    assert body["changes"] == ["modules: changed since the core started"]
    assert body["command"].endswith("skyloft start")


def test_the_system_page_shows_what_to_run(root: Path) -> None:
    edit(root, "port = 8001", "port = 8002")
    with (
        live_server(create_app(settings_for(root, root / "modules"))) as url,
        browser_page() as page,
    ):
        page.goto(url + "/#/system")
        notice = page.locator("[data-outdated]")
        page_expect()(notice).to_contain_text("service skyloft: ports changed")
        page_expect()(notice.locator("code")).to_have_text(f"cd {root} && skyloft start")


def test_a_restored_state_recreates_the_containers(root: Path) -> None:
    with_container_module(root)
    config = deploy.load_config(root)
    before = render_compose(root, config, 1000, 1000)
    assert before == render_compose(root, config, 1000, 1000)
    # What a restore does: another directory under the same name.
    (root / "state").rename(root / "state.old")
    (root / "state").mkdir()
    assert render_compose(root, config, 1000, 1000) != before


def test_host_commands_use_the_deployed_port(root: Path, monkeypatch) -> None:
    assert Settings(home=root).port == 8001
    assert Settings(home=root, port=9000).port == 9000
    monkeypatch.setenv("SKYLOFT_PORT", "8000")  # what the image sets in the container
    assert Settings(home=root).port == 8000


def test_restore_refuses_while_the_deployed_core_runs(root: Path, monkeypatch) -> None:
    migrate_core(root / "state")
    snap = snapshot(root / "state", root / "backups")
    edit(root, "port = 8001", "port = 8003")
    monkeypatch.setenv("SKYLOFT_HOME", str(root))
    asked: list[int] = []
    running = iter([True, False])
    monkeypatch.setattr(
        "skyloft.cli._core_running", lambda s: asked.append(s.port) or next(running)
    )
    refused = CliRunner().invoke(cli, ["restore", snap.id, "--yes"])
    assert refused.exit_code == ExitCode.CORE_RUNNING and asked == [8003]
    assert "skyloft stop" in refused.output
    done = CliRunner().invoke(cli, ["restore", snap.id, "--yes"])
    assert done.exit_code == 0 and "start it again: skyloft start" in done.output


@pytest.mark.parametrize(
    ("release", "package"),
    [
        ('NAME="Debian GNU/Linux"\nVERSION_ID="13"\nID=debian\n', "docker-compose"),
        ("NAME=Ubuntu\nID=ubuntu\nID_LIKE=debian\n", "docker-compose-v2"),
        (None, "docker-compose"),
    ],
)
def test_the_compose_package_follows_the_distribution(tmp_path, release, package) -> None:
    path = tmp_path / "os-release"
    if release is not None:
        path.write_text(release)
    assert compose_package(path) == package


def test_the_docker_plan_installs_a_client_on_debian(monkeypatch) -> None:
    monkeypatch.setattr(deploy, "compose_package", lambda: "docker-compose")
    assert docker_plan()[1] == "sudo apt-get install -y docker.io docker-cli docker-compose"
    monkeypatch.setattr(deploy, "compose_package", lambda: "docker-compose-v2")
    assert docker_plan()[1] == "sudo apt-get install -y docker.io docker-compose-v2"


@pytest.mark.parametrize(("extra", "accepted"), [("", True), ("    privileged: true\n", False)])
def test_a_container_module_installs_unless_its_fragment_is_unsafe(
    tmp_path: Path, monkeypatch, extra: str, accepted: bool
) -> None:
    root, source = tmp_path / "root", tmp_path / "container-fake"
    init_instance(root, name="home", hostname="sky.example.org", proxy="caddy")
    shutil.copytree(Path(__file__).parent / "fixtures" / "modules" / "container-fake", source)
    fragment = source / "compose.yaml"
    fragment.write_text(fragment.read_text() + extra)
    monkeypatch.setenv("SKYLOFT_HOME", str(root))
    runner, key = CliRunner(), tmp_path / "author.key"
    public = runner.invoke(cli, ["module", "keygen", "--out", str(key)]).output
    public = public.split("public key:")[1].split()[0]
    assert runner.invoke(cli, ["trust", "add", "author", public]).exit_code == 0
    packed = runner.invoke(
        cli, ["module", "pack", str(source), "--key", str(key), "--out", str(tmp_path)]
    )
    assert packed.exit_code == 0, packed.output
    artifact = next(tmp_path.glob("*.tar.gz"))
    result = runner.invoke(cli, ["module", "install", str(artifact), "--trust", "community"])
    assert (result.exit_code == 0) is accepted, result.output
    assert (root / "modules" / "container-fake").exists() is accepted
    if not accepted:
        assert "privileged: not allowed" in result.output
        assert json.dumps([p.name for p in (root / "modules").iterdir()]) == "[]"
