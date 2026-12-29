"""P04-07: what a module can rebuild stays out of backups and may live on another disk."""

from __future__ import annotations

import tarfile
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.config import Settings
from skyloft.core.backup import restore, snapshot
from skyloft.core.cache import clear, module_cache_dir
from skyloft.core.db import migrate_core
from skyloft.deploy import init_instance, load_config, render_compose, start_instance
from tests.helpers import MINIMAL, modules_root, settings_for, write_module
from tests.test_deploy import FakeDocker, with_container_module

BACKEND = """
from skyloft.sdk import APIRouter

router = APIRouter()


def register(ctx):
    (ctx.cache_dir / "build.bin").write_bytes(b"0" * 1000)
    (ctx.state_dir / "kept.txt").write_text("precious")
    return router
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    write_module(modules_root(tmp_path), "demo", MINIMAL, BACKEND)
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    return tmp_path


def test_a_snapshot_leaves_the_cache_out_and_restores_without_it(home: Path) -> None:
    create_app(settings_for(home, home / "modules"))
    state = home / "state"
    assert (state / "cache" / "modules" / "demo" / "build.bin").is_file()
    snap = snapshot(state, home / "backups")
    with tarfile.open(snap.path) as tar:
        names = tar.getnames()
    assert "state/modules/demo/kept.txt" in names
    assert not any(name.startswith("state/cache") for name in names)
    restore(snap.path, state)
    assert not (state / "cache").exists()
    create_app(settings_for(home, home / "modules"))  # the module rebuilds it
    assert (state / "cache" / "modules" / "demo" / "build.bin").is_file()


def test_a_module_directory_named_cache_is_still_backed_up(tmp_path: Path) -> None:
    state = tmp_path / "state"
    migrate_core(state)
    own = state / "modules" / "demo" / "cache"
    own.mkdir(parents=True)
    (own / "note.txt").write_text("the module's own folder, its own rules")
    with tarfile.open(snapshot(state, tmp_path / "backups").path) as tar:
        assert "state/modules/demo/cache/note.txt" in tar.getnames()


def test_gc_empties_the_cache_only_when_asked(home: Path) -> None:
    create_app(settings_for(home, home / "modules"))
    built = home / "state" / "cache" / "modules" / "demo" / "build.bin"
    runner = CliRunner()
    assert runner.invoke(cli, ["gc"]).exit_code == 0 and built.exists()
    plan = runner.invoke(cli, ["gc", "--cache", "--dry-run"])
    assert "would delete the cache of demo: 1000 bytes" in plan.output and built.exists()
    done = runner.invoke(cli, ["gc", "--cache"])
    assert "deleted the cache of demo: 1000 bytes" in done.output
    # The directory stays: a running container has it mounted.
    assert not built.exists() and built.parent.is_dir()
    assert (home / "state" / "modules" / "demo" / "kept.txt").is_file()


def test_clearing_never_follows_a_link_out(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "photo.jpg").write_bytes(b"1" * 10)
    cache = module_cache_dir(tmp_path / "cache", "demo")
    cache.mkdir(parents=True)
    (cache / "link").symlink_to(outside, target_is_directory=True)
    (tmp_path / "cache" / "modules" / "evil").symlink_to(outside, target_is_directory=True)
    clear(tmp_path / "cache")
    assert (outside / "photo.jpg").is_file() and not (cache / "link").is_symlink()


def test_uninstall_removes_the_cache_and_keeps_the_state(home: Path) -> None:
    create_app(settings_for(home, home / "modules"))
    result = CliRunner().invoke(cli, ["module", "uninstall", "demo"])
    assert result.exit_code == 0, result.output
    assert not (home / "state" / "cache" / "modules" / "demo").exists()
    assert (home / "state" / "modules" / "demo" / "kept.txt").is_file()


def test_the_cache_and_backups_go_to_the_disks_named_in_skyloft_toml(tmp_path: Path) -> None:
    root, slow, usb = tmp_path / "root", tmp_path / "slow", tmp_path / "usb"
    init_instance(root, name="home", hostname="sky.example.org", backups=str(usb), cache=str(slow))
    with_container_module(root)
    config = load_config(root)
    assert config.cache == str(slow)
    services = yaml.safe_load(render_compose(root, config, 1000, 1000))["services"]
    assert f"{slow}:/cache" in services["skyloft"]["volumes"]
    assert services["skyloft"]["environment"]["SKYLOFT_CACHE_DIR"] == "/cache"
    assert f"{slow}/modules/container-fake:/cache" in services["mod-container-fake-app"]["volumes"]
    # A command typed on the host uses the same disks as the running core...
    on_host = Settings(home=root)
    assert on_host.cache_root == slow and on_host.backup_root == usb
    # ...and inside the container the mount points win.
    inside = Settings(home=root, cache_dir="/cache", backup_dir="/backups")
    assert inside.cache_root == Path("/cache") and inside.backup_root == Path("/backups")


def test_backup_now_writes_to_the_configured_disk(tmp_path: Path, monkeypatch) -> None:
    root, usb = tmp_path / "root", tmp_path / "usb"
    init_instance(root, name="home", hostname="sky.example.org", backups=str(usb))
    migrate_core(root / "state")
    monkeypatch.setenv("SKYLOFT_HOME", str(root))
    result = CliRunner().invoke(cli, ["backup", "now"])
    assert result.exit_code == 0, result.output
    assert len(list(usb.glob("skyloft-*.tar.gz"))) == 1 and not (root / "backups").exists()


def test_a_broken_skyloft_toml_falls_back_to_the_defaults(tmp_path: Path) -> None:
    (tmp_path / "skyloft.toml").write_text("not = [toml")
    assert Settings(home=tmp_path).cache_root == tmp_path / "state" / "cache"
    (tmp_path / "skyloft.toml").write_text("server = 3\n")
    assert Settings(home=tmp_path).backup_root == tmp_path / "backups"


def test_make_creates_the_mounted_directories_itself(tmp_path: Path) -> None:
    """Docker would create them as root: neither the core nor the module could write."""
    root = tmp_path / "root"
    init_instance(root, name="home", hostname="sky.example.org")
    with_container_module(root)
    start_instance(root, runner=FakeDocker(), probe=lambda _url: True, uid=1000, gid=1000)
    assert (root / "state" / "modules" / "container-fake").is_dir()
    assert (root / "state" / "cache" / "modules" / "container-fake").is_dir()
