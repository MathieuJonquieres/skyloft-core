"""P08-15: `skyloft uninstall` removes what `start` made, and data only when told to."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

import skyloft.deploy as deploy
from skyloft.cli import app
from skyloft.exit_codes import ExitCode
from tests.test_deploy import FakeDocker


def silent(_url: str) -> bool:
    return False


@pytest.fixture
def docker(monkeypatch, tmp_path: Path) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(deploy, "system_runner", fake)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return fake


@pytest.fixture
def root(tmp_path: Path, docker: FakeDocker) -> Path:
    root = tmp_path / "instance"
    # A port nobody listens on: the CLI really asks it.
    deploy.init_instance(root, name="home", hostname="sky.example.org", port=1, proxy="caddy")
    deploy.start_instance(root, probe=lambda _url: True, uid=1000, gid=1000)
    (root / "state" / "notes.txt").write_text("mine\n")
    docker.calls.clear()
    return root


def cli(root: Path, *options: str, answer: str | None = None):
    return CliRunner().invoke(app, ["uninstall", "--dir", str(root), *options], input=answer)


def test_the_data_stays_and_start_brings_it_back(root: Path, docker: FakeDocker) -> None:
    done = cli(root)
    assert done.exit_code == 0, done.output
    assert docker.calls == [
        ["docker", "compose", "-f", "compose.yml", "down", "--remove-orphans"]
    ]  # fmt: skip
    assert sorted(p.name for p in root.iterdir()) == [
        "backups", "machines.toml", "modules", "skyloft.toml", "state"
    ]  # fmt: skip
    assert "`skyloft start` brings it back" in done.output
    assert cli(root).exit_code == 0  # twice is harmless
    deploy.start_instance(root, probe=lambda _url: True, uid=1000, gid=1000)
    assert (root / "state" / "notes.txt").read_text() == "mine\n"


def test_purge_wants_the_name(root: Path, docker: FakeDocker) -> None:
    for answer in ("yes\n", ""):
        assert cli(root, "--purge", answer=answer).exit_code == ExitCode.FAILED
    assert docker.calls == [] and (root / "state" / "notes.txt").exists()


def test_purge_keeps_backups_and_unknown_files(root: Path, docker: FakeDocker) -> None:
    (root / "backups" / "one.tar.gz").write_text("x")
    (root / "photo.jpg").write_text("x")
    (root / "trust.toml").write_text("")  # written by `skyloft trust add`: goes too
    done = cli(root, "--purge", answer="home\n")
    assert done.exit_code == 0, done.output
    assert docker.calls[0][-1] == "--volumes"
    assert sorted(p.name for p in root.iterdir()) == ["backups", "photo.jpg"]
    assert (root / "backups" / "one.tar.gz").exists()
    assert f"left: {root / 'backups'}" in done.output and "photo.jpg" in done.output


def test_purge_after_an_uninstall_removes_the_certificates(root: Path, docker) -> None:
    assert cli(root).exit_code == 0 and cli(root, "--purge", "--yes").exit_code == 0
    volume = ["docker", "volume", "rm", "--force", "skyloft-home_caddy-data"]
    assert docker.calls[-1] == volume and not root.exists()


def test_purge_leaves_nothing_when_nothing_is_yours(root: Path) -> None:
    assert cli(root, "--purge", "--yes").exit_code == 0
    assert not root.exists()


def test_other_disks_are_named_not_emptied(tmp_path: Path, docker: FakeDocker) -> None:
    root, cache, backups = (tmp_path / name for name in ("instance", "cache", "usb"))
    for path in (cache, backups):
        path.mkdir()
        (path / "file").write_text("x")
    deploy.init_instance(root, name="home", cache=str(cache), backups=str(backups))
    report = deploy.uninstall_instance(root, purge=True, probe=silent)
    assert report.left == [cache, backups] and not root.exists()
    assert (cache / "file").exists() and (backups / "file").exists()


def test_a_failure_deletes_nothing(root: Path) -> None:
    def broken(argv, *, cwd=None):
        return subprocess.CompletedProcess(argv, 1, "", "permission denied")

    with pytest.raises(deploy.DeployError, match="nothing was deleted: permission denied"):
        deploy.uninstall_instance(root, purge=True, runner=broken, probe=silent)
    assert (root / "compose.yml").exists() and (root / "state" / "notes.txt").exists()


def test_a_core_that_still_answers_keeps_its_data(root: Path) -> None:
    with pytest.raises(deploy.DeployError, match="still answers"):
        deploy.uninstall_instance(root, purge=True, probe=lambda _url: True)
    assert (root / "state" / "notes.txt").exists()


def test_backups_inside_the_state_stop_a_purge(tmp_path: Path, docker: FakeDocker) -> None:
    root = tmp_path / "instance"
    deploy.init_instance(root, name="home", backups="state/backups")
    with pytest.raises(deploy.DeployError, match="inside what --purge"):
        deploy.uninstall_instance(root, purge=True, probe=silent)
    assert (root / "state").is_dir()


@pytest.mark.parametrize("mine", [True, False])
def test_only_its_own_update_service_is_disabled(
    root: Path, tmp_path: Path, docker: FakeDocker, mine: bool
) -> None:
    units = tmp_path / "config" / "systemd" / "user"
    units.mkdir(parents=True)
    source = root / "systemd" if mine else tmp_path / "another"
    for name in ("skyloft-updater.path", "skyloft-updater.service"):
        (units / name).symlink_to(source / name)
    deploy.uninstall_instance(root, probe=silent)
    disable = ["systemctl", "--user", "disable"]
    expected = [[*disable, "--now", "skyloft-updater.path"], [*disable, "skyloft-updater.service"]]
    assert [call for call in docker.calls if call[0] == "systemctl"] == (expected if mine else [])
