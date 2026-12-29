"""The deployment root: `skyloft <command>` works anywhere inside it, modules/ lives in it."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from skyloft.cli import app
from skyloft.config import Settings, find_home
from tests.helpers import write_module


def test_init_makes_a_root_holding_modules(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SKYLOFT_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    done = CliRunner().invoke(app, ["init", "--hostname", "skyloft.example.org"])
    assert done.exit_code == 0, done.output
    for name in ("skyloft.toml", "machines.toml", "modules", "state"):
        assert (tmp_path / name).exists(), name


def test_commands_find_the_root_from_any_subdirectory(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SKYLOFT_HOME", raising=False)
    monkeypatch.setenv("SKYLOFT_PORT", "1")
    root = tmp_path / "srv"
    monkeypatch.chdir(tmp_path)
    CliRunner().invoke(app, ["init", "--hostname", "skyloft.example.org", "--dir", "srv"])
    write_module(root / "modules", "demo")
    deep = root / "modules" / "demo" / "backend"
    monkeypatch.chdir(deep)
    assert find_home() == root.resolve() and Settings().home == root.resolve()
    listed = json.loads(CliRunner().invoke(app, ["module", "list", "--json"]).stdout)
    assert [m["id"] for m in listed] == ["demo"]
    assert (root / "state" / "core.db").exists()  # state went to the root, not the cwd
    assert not (deep / "state").exists()


def test_outside_any_root_the_current_directory_is_home(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SKYLOFT_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    assert Settings().home == tmp_path.resolve()
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path / "elsewhere"))
    assert Settings().home == tmp_path / "elsewhere"  # the variable always wins
