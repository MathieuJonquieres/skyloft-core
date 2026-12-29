"""P08-10: an admin updates the instance from the shell; the host runs the transaction."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skyloft import __version__
from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.authz import Principal, Role
from skyloft.core.db import migrate_core
from skyloft.deploy import (
    COMPOSE,
    REQUEST,
    STATUS,
    image_for,
    init_instance,
    load_config,
    render_updater_units,
    run_update,
)
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import settings_for

PEOPLE = {
    "owner": Principal(),
    "ada": Principal(id="ada", name="Ada", role=Role.ADMIN, auth="session"),
    "max": Principal(id="max", name="Max", role=Role.MEMBER, auth="session"),
}


def resolver(connection):
    return PEOPLE[connection.headers.get("x-user", "owner")]


class FakeDocker:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, cwd=None):
        self.calls.append(list(argv))
        out = "27.3.1\n" if argv[:2] == ["docker", "version"] else ""
        return subprocess.CompletedProcess(list(argv), 0, out, "")


@pytest.fixture
def deployed(tmp_path: Path) -> Path:
    init_instance(tmp_path, name="home", hostname="skyloft.example.org", proxy="none")
    (tmp_path / COMPOSE).write_text("services: {}\n")
    migrate_core(tmp_path / "state")  # the core ran once: snapshots need its schema
    (tmp_path / "state" / "notes.txt").write_text("before\n")
    return tmp_path


def client_for(home: Path) -> TestClient:
    (home / "modules").mkdir(exist_ok=True)
    return TestClient(create_app(settings_for(home, home / "modules"), principal_resolver=resolver))


def test_an_admin_requests_an_update_and_nothing_runs_in_the_core(deployed: Path) -> None:
    client = client_for(deployed)
    assert client.get("/api/system/update").json()["state"] == "idle"
    assert client.post("/api/system/update", json={"version": "9.9.9"},
                       headers={"x-user": "max"}).status_code == 403  # fmt: skip
    queued = client.post("/api/system/update", json={"version": "9.9.9"}, headers={"x-user": "ada"})
    assert queued.status_code == 202 and queued.json()["requested_by"] == "ada"
    assert json.loads((deployed / REQUEST).read_text())["version"] == "9.9.9"
    again = client.post("/api/system/update", json={"version": "9.9.10"})
    assert again.status_code == 409 and "already pending" in again.json()["message"]
    assert client.get("/api/system/update").json()["state"] == "pending"


@pytest.mark.parametrize("version", ["abc", "0.0.1", __version__])
def test_bad_or_older_versions_are_refused(deployed: Path, version: str) -> None:
    refused = client_for(deployed).post("/api/system/update", json={"version": version})
    assert refused.status_code == 422 and refused.json()["hint"]


def test_an_instance_not_made_by_make_cannot_update_from_the_shell(tmp_path: Path) -> None:
    refused = client_for(tmp_path).post("/api/system/update", json={"version": "9.9.9"})
    assert refused.status_code == 409 and "skyloft start" in refused.json()["message"]


def test_update_switches_the_image_after_a_snapshot(deployed: Path) -> None:
    status = run_update(deployed, "9.9.9", runner=FakeDocker(), probe=lambda _u: True,
                        uid=1000, gid=1000)  # fmt: skip
    assert status["state"] == "done" and status["to"].endswith(":v9.9.9")
    assert load_config(deployed).image == image_for(status["from"], "9.9.9")
    assert any(step.startswith("snapshot ") for step in status["steps"])
    assert json.loads((deployed / STATUS).read_text())["state"] == "done"
    assert list((deployed / "backups").glob("skyloft-*.tar.gz"))


def test_a_failed_health_gate_rolls_everything_back(deployed: Path) -> None:
    old = load_config(deployed).image
    answers = iter([False] + [True] * 10)  # the new image never answers, the old one does

    def probe(_url: str) -> bool:
        healthy = next(answers)
        if not healthy:  # the new version already touched the state before failing
            (deployed / "state" / "notes.txt").write_text("migrated by 9.9.9\n")
        return healthy

    docker = FakeDocker()
    (deployed / "state" / "notes.txt").write_text("before\n")
    status = run_update(deployed, "9.9.9", runner=docker, probe=probe, gate_seconds=0,
                        sleep=lambda _s: None, uid=1000, gid=1000)  # fmt: skip
    assert status["state"] == "rolled_back" and "not healthy" in status["error"]
    assert load_config(deployed).image == old
    assert ["docker", "compose", "-f", COMPOSE, "stop"] in docker.calls
    assert (deployed / "state" / "notes.txt").read_text() == "before\n"


def denied(argv, *, cwd=None):
    """The user is not in the docker group, or its session is older than that."""
    return subprocess.CompletedProcess(argv, 1, "", "permission denied on docker.sock")


def test_without_docker_nothing_is_touched(deployed: Path) -> None:
    config = (deployed / "skyloft.toml").read_text()
    inode = (deployed / "state").stat().st_ino
    status = run_update(deployed, "9.9.9", runner=denied, probe=lambda _u: True)
    assert status["state"] == "failed" and "permission denied" in status["error"]
    assert any("restart the machine" in step for step in status["steps"])
    assert "nothing was changed" in status["steps"][-1]
    assert (deployed / "skyloft.toml").read_text() == config
    assert (deployed / "state").stat().st_ino == inode
    assert not list((deployed / "backups").glob("skyloft-*.tar.gz"))


def test_the_state_is_not_swapped_under_running_containers(deployed: Path) -> None:
    class Stuck(FakeDocker):
        def __call__(self, argv, *, cwd=None):
            done = super().__call__(argv, cwd=cwd)
            return denied(argv) if argv[-1] == "stop" else done

    inode = (deployed / "state").stat().st_ino
    status = run_update(deployed, "9.9.9", runner=Stuck(), probe=lambda _u: False,
                        gate_seconds=0, sleep=lambda _s: None, uid=1000, gid=1000)  # fmt: skip
    assert status["state"] == "failed" and "skyloft restore skyloft-" in status["steps"][-1]
    assert (deployed / "state").stat().st_ino == inode


def test_the_host_updater_consumes_the_request(deployed: Path, monkeypatch) -> None:
    (deployed / REQUEST).write_text(json.dumps({"version": "9.9.9"}))
    monkeypatch.setattr("skyloft.deploy.system_runner", FakeDocker())
    import skyloft.deploy as deploy

    original = deploy.run_update
    monkeypatch.setattr(
        deploy,
        "run_update",
        lambda root, version, **kw: original(root, version, probe=lambda _u: True, **kw),
    )
    result = CliRunner().invoke(cli, ["update", "--from-request", "--dir", str(deployed)])
    assert result.exit_code == 0, result.output
    assert not (deployed / REQUEST).exists() and "running ghcr.io" in result.output
    assert CliRunner().invoke(cli, ["update", "--from-request", "--dir", str(deployed)]).output == (
        "no update requested\n"
    )


def test_updater_units_watch_the_request_file(tmp_path: Path) -> None:
    units = render_updater_units(tmp_path, "/usr/local/bin/skyloft")
    assert f"PathExists={tmp_path / REQUEST}" in units["skyloft-updater.path"]
    assert (
        "ExecStart=/usr/local/bin/skyloft update --from-request"
        in (units["skyloft-updater.service"])
    )


def test_the_system_page_offers_the_update(deployed: Path) -> None:
    (deployed / "modules").mkdir(exist_ok=True)
    app = create_app(settings_for(deployed, deployed / "modules"))
    with live_server(app) as url, browser_page() as page:
        page.goto(url + "/#/system")
        expect = page_expect()
        expect(page.locator("[data-instance='idle']")).to_be_visible()
        page.fill("#update-version", "9.9.9")
        page.click("[data-instance] button[data-kind='primary']")
        page.click("dialog button[value='yes']")
        expect(page.locator("[data-instance='pending']")).to_contain_text("9.9.9")
    assert (deployed / REQUEST).is_file()


# -- `skyloft update` alone: the latest release -------------------------------------------


@pytest.fixture
def latest(monkeypatch):
    """GitHub, the core's answer and this command's upgrade, all replaced."""
    import skyloft.cli as cli_module
    import skyloft.deploy as deploy
    import skyloft.release as release

    seen = {"core": "1.0.0", "command": "1.0.0", "tag": "v1.2.0", "updated": [], "upgraded": []}
    body = "- **New**: something\r\n- more"
    monkeypatch.setattr(
        release, "_fetch", lambda _url: json.dumps({"tag_name": seen["tag"], "body": body}).encode()
    )
    monkeypatch.setattr(deploy, "core_version", lambda _url: seen["core"])
    monkeypatch.setattr(deploy, "system_runner", FakeDocker())

    def update(root, version, **_kw):
        seen["updated"].append(version)
        return {"state": seen.get("state", "done"), "steps": [f"running {version}"]}

    monkeypatch.setattr(deploy, "run_update", update)
    monkeypatch.setattr(release, "upgrade_command", lambda v: seen["upgraded"].append(v))

    def run(root: Path, *args: str, answer: str = ""):
        monkeypatch.setattr(cli_module, "__version__", seen["command"])
        return CliRunner().invoke(cli, ["update", *args, "--dir", str(root)], input=answer)

    seen["run"] = run
    return seen


def test_update_alone_gets_the_latest_release(deployed: Path, latest) -> None:
    done = latest["run"](deployed, answer="y\n")
    assert done.exit_code == 0, done.output
    assert "Skyloft 1.2.0 is available; this instance runs 1.0.0" in done.output
    assert "**New**: something" in done.output and "/releases/tag/v1.2.0" in done.output
    assert latest["updated"] == latest["upgraded"] == ["1.2.0"]


def test_nothing_changes_without_a_yes(deployed: Path, latest) -> None:
    refused = latest["run"](deployed, answer="n\n")
    assert refused.exit_code == 1 and "nothing was changed" in refused.output
    silent = latest["run"](deployed)
    assert silent.exit_code == 1 and "hint: skyloft update --yes" in silent.output
    assert latest["updated"] == latest["upgraded"] == []
    assert latest["run"](deployed, "--yes").exit_code == 0 and latest["updated"] == ["1.2.0"]


def test_already_on_the_latest(deployed: Path, latest) -> None:
    latest["tag"] = "v1.0.0"
    done = latest["run"](deployed)
    assert done.exit_code == 0 and done.output == "Skyloft 1.0.0 is the latest version\n"


def test_only_the_command_is_behind(deployed: Path, latest) -> None:
    latest["core"] = "1.2.0"
    assert latest["run"](deployed, "--yes").exit_code == 0
    assert latest["updated"] == [] and latest["upgraded"] == ["1.2.0"]


def test_a_rolled_back_core_keeps_the_command(deployed: Path, latest) -> None:
    latest["state"] = "rolled_back"
    assert latest["run"](deployed, "--yes").exit_code == 1 and latest["upgraded"] == []


def test_offline_the_message_says_what_to_do(deployed: Path, latest, monkeypatch) -> None:
    import skyloft.release as release

    def offline(_url):
        raise OSError("no route to host")

    monkeypatch.setattr(release, "_fetch", offline)
    done = latest["run"](deployed, "--yes")
    assert done.exit_code == 1 and "no route to host" in done.output
    assert "hint: check the network" in done.output and latest["updated"] == []


def test_an_image_built_from_a_clone_moves_to_the_published_one(deployed: Path, latest) -> None:
    init_instance(deployed, name="home", hostname="skyloft.example.org", image="skyloft:local")
    assert "published one" in latest["run"](deployed, "--yes").output
    assert image_for("skyloft:local", "1.2.0") == "ghcr.io/mathieujonquieres/skyloft:v1.2.0"


def test_the_published_image_is_refused_on_another_processor(deployed: Path, monkeypatch) -> None:
    monkeypatch.setattr("skyloft.deploy.platform.machine", lambda: "aarch64")
    before = (deployed / "skyloft.toml").read_text()
    status = run_update(deployed, "9.9.9", runner=FakeDocker(), probe=lambda _u: True)
    assert status["state"] == "failed" and "git pull" in " ".join(status["steps"])
    assert (deployed / "skyloft.toml").read_text() == before


def test_the_command_is_replaced_only_when_uv_installed_it(tmp_path: Path, monkeypatch) -> None:
    from skyloft.deploy import DeployError
    from skyloft.release import upgrade_command

    calls = []
    code = 0

    def run(argv, **_kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, code, "", "no space")

    monkeypatch.setattr("skyloft.release.shutil.which", lambda *_a, **_k: "/usr/bin/uv")
    assert upgrade_command("1.2.0", prefix=tmp_path, run=run) is None and calls == []
    (tmp_path / "uv-receipt.toml").write_text("")
    assert upgrade_command("1.2.0", prefix=tmp_path, run=run) == tmp_path / "bin" / "skyloft"
    assert calls[0][-1].endswith("/v1.2.0/skyloft-1.2.0-py3-none-any.whl")
    code = 1
    with pytest.raises(DeployError, match="no space"):
        upgrade_command("1.2.0", prefix=tmp_path, run=run)
