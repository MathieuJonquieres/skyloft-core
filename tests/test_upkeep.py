"""P04-08: what the core does on its own — a daily backup, reminders, settings that act."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import skyloft.app as app_module
import skyloft.core.upkeep as upkeep_module
from skyloft.app import create_app
from skyloft.core import backup
from skyloft.core.doctor import check_secrets
from skyloft.core.settings import INSTANCE
from skyloft.core.upkeep import Upkeep
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import modules_root, settings_for

DAY = timedelta(days=1)


@pytest.fixture
def core(tmp_path: Path):
    app = create_app(settings_for(tmp_path, modules_root(tmp_path)))
    runtime = app.state.skyloft
    upkeep = Upkeep(
        runtime.settings.state_root, tmp_path / "copies", runtime.settings_registry,
        runtime.notifications,
    )  # fmt: skip
    return app, runtime, upkeep


def titles(runtime) -> list[str]:
    return [m["title"] for m in runtime.notifications.inbox("owner")]


def test_one_backup_a_day_and_only_the_automatic_ones_are_pruned(core) -> None:
    _, runtime, upkeep = core
    runtime.settings_registry.set(INSTANCE, {"backup_keep": 2})
    state, copies = upkeep.state_root, upkeep.backup_root
    by_hand = backup.snapshot(state, copies).path
    before_update = backup.snapshot(state, copies, reason="pre-upgrade 0010→0011").path
    now = datetime.now(UTC)
    upkeep.run(now)
    assert len(backup.list_snapshots(copies)) == 2  # one is recent enough
    made = []
    for day in range(1, 5):
        backup.meta_set(state, backup.LAST_SNAPSHOT, (now + (day - 1) * DAY).isoformat())
        upkeep.run(now + day * DAY)
        made.append(backup.list_snapshots(copies)[-1])
    assert backup.list_snapshots(copies) == [by_hand, before_update, *made[-2:]]
    assert backup.verify(made[-1])["reason"] == "automatic"
    assert titles(runtime) == []


def test_the_newest_snapshot_goes_to_the_backup_target(core) -> None:
    _, runtime, upkeep = core
    taken: list[str] = []

    class Target:
        broken = True

        def put(self, archive: Path) -> None:
            if self.broken:
                raise RuntimeError("no network")
            taken.append(archive.name)

    target, now = Target(), datetime.now(UTC)
    upkeep.contracts = runtime.contracts
    upkeep.run(now)  # nothing provides it: nothing to do, nothing to say
    assert titles(runtime) == []
    runtime.contracts.provide("backup.target", target, source="usb")
    upkeep.run(now)
    upkeep.run(now + timedelta(hours=2))
    assert titles(runtime) == ["The backup was not copied off this machine"]
    target.broken = False
    upkeep.run(now + timedelta(hours=2, minutes=15))  # an hour between two tries
    assert taken == []
    upkeep.run(now + timedelta(hours=4))
    upkeep.run(now + timedelta(hours=5))
    assert taken == [backup.list_snapshots(upkeep.backup_root)[-1].name]


def test_zero_stops_the_daily_backup(core) -> None:
    _, runtime, upkeep = core
    runtime.settings_registry.set(INSTANCE, {"backup_keep": 0})
    upkeep.run()
    assert backup.list_snapshots(upkeep.backup_root) == []


def test_a_failed_backup_is_told_once_a_week_and_leaves_nothing_behind(core, monkeypatch) -> None:
    _, runtime, upkeep = core

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup.tarfile, "open", full)
    now = datetime.now(UTC)
    for minutes in (0, 15, 30):
        upkeep.run(now + timedelta(minutes=minutes))
    assert titles(runtime) == ["The daily backup failed"]
    assert list(upkeep.backup_root.iterdir()) == []
    upkeep.run(now + timedelta(days=8))
    assert titles(runtime).count("The daily backup failed") == 2
    monkeypatch.undo()
    upkeep.run(now + timedelta(days=8, minutes=15))
    assert len(backup.list_snapshots(upkeep.backup_root)) == 1


def test_a_file_that_moves_during_the_copy_does_not_stop_it(core, monkeypatch) -> None:
    _, _, upkeep = core
    (upkeep.state_root / "uploads").mkdir(exist_ok=True)
    (upkeep.state_root / "uploads" / "part").write_text("x")
    copy = backup.shutil.copy2

    def moved(source, target):
        if Path(source).name == "part":
            raise FileNotFoundError(source)
        return copy(source, target)

    monkeypatch.setattr(backup.shutil, "copy2", moved)
    made = backup.snapshot(upkeep.state_root, upkeep.backup_root)
    assert "uploads/part" not in backup.verify(made.path)["files"]


def test_the_restore_reminder_follows_its_setting(core) -> None:
    _, runtime, upkeep = core
    now = datetime.now(UTC)
    runtime.settings_registry.set(INSTANCE, {"restore_test_days": 10})
    upkeep.run(now)
    assert titles(runtime) == []  # a new instance is not nagged
    upkeep.run(now + 11 * DAY)
    assert titles(runtime) == ["Check that a backup can be restored"]
    backup.meta_set(upkeep.state_root, backup.LAST_RESTORE_TEST, (now + 11 * DAY).isoformat())
    upkeep.run(now + 20 * DAY)
    assert len(titles(runtime)) == 1


def test_a_secret_is_announced_within_the_chosen_delay(core) -> None:
    _, runtime, upkeep = core
    now = datetime.now(UTC)
    runtime.secrets.set("instance", "token", "x", expires_at=now + 20 * DAY)
    upkeep.run(now)
    assert titles(runtime) == [] and check_secrets(upkeep.state_root).level == "ok"
    runtime.settings_registry.set(INSTANCE, {"secret_expiry_warning_days": 30})
    upkeep.run(now)
    upkeep.run(now)
    assert titles(runtime) == ["Secret token expires soon"]
    assert check_secrets(upkeep.state_root).level == "warn"


def test_the_core_runs_it_and_survives_its_failures(tmp_path: Path, monkeypatch) -> None:
    passes = []

    def broken(self, now=None):
        passes.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(upkeep_module.Upkeep, "run", broken)
    loop = app_module._upkeep_loop
    monkeypatch.setattr(app_module, "_upkeep_loop", lambda upkeep: loop(upkeep, every=0.01))
    with TestClient(create_app(settings_for(tmp_path, modules_root(tmp_path)))) as client:
        for _ in range(200):
            if len(passes) > 1:
                break
            asyncio.run(asyncio.sleep(0.01))
        assert len(passes) > 1 and client.get("/api/health").status_code == 200


def test_the_instance_name_shows_in_the_shell(core) -> None:
    app, runtime, _ = core
    runtime.settings_registry.set(INSTANCE, {"name": "Attic"})
    with live_server(app) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        expect(page.locator(".sky-brand")).to_have_text("Attic")
        expect(page.locator("h1:visible")).to_have_text("Attic")
        expect(page).to_have_title("Attic")
