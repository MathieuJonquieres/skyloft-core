"""P02-07: startup budget and reload semantics of in-process modules."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import BACKEND_OK, MINIMAL, modules_root, settings_for, write_module

BUDGET_S = 2.0  # of processor time: what the core costs, whatever else the machine runs
STALL_S = 10.0  # of wall time: catches a boot that waits instead of working


def module(module_id: str) -> tuple[str, str]:
    manifest = MINIMAL.replace('id = "demo"', f'id = "{module_id}"')
    manifest += f'\n[access]\n"{module_id}:read" = "guest"\n'
    return manifest, BACKEND_OK.replace("demo:read", f"{module_id}:read")


def test_fifty_in_process_modules_boot_within_budget(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    for n in range(50):
        write_module(root, f"m{n:02d}", *module(f"m{n:02d}"))
    create_app(settings_for(tmp_path / "warm", modules_root(tmp_path / "warm")))  # imports

    started, cpu_started = time.perf_counter(), time.process_time()
    app = create_app(settings_for(tmp_path, root))
    elapsed, cpu = time.perf_counter() - started, time.process_time() - cpu_started

    modules = app.state.skyloft.registry.all()
    assert len(modules) == 50 and all(m.state == "ok" for m in modules)
    assert cpu < BUDGET_S, f"50 modules took {cpu:.2f} s of CPU (budget {BUDGET_S} s)"
    assert elapsed < STALL_S, f"50 modules took {elapsed:.2f} s (limit {STALL_S} s)"


def test_in_process_changes_need_a_restart(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "alpha", *module("alpha"))
    with TestClient(create_app(settings_for(tmp_path, root))) as client:
        assert client.get("/api/m/alpha/ping").json() == {"ok": True}
        # Added and edited while running: nothing changes until the core restarts.
        write_module(root, "beta", *module("beta"))
        main = root / "alpha" / "backend" / "main.py"
        main.write_text(main.read_text().replace('{"ok": True}', '{"ok": "edited"}'))
        assert client.get("/api/m/beta/ping").status_code == 404
        assert client.get("/api/m/alpha/ping").json() == {"ok": True}

    with TestClient(create_app(settings_for(tmp_path, root))) as client:  # the restart
        assert client.get("/api/m/beta/ping").json() == {"ok": True}
        assert client.get("/api/m/alpha/ping").json() == {"ok": "edited"}
