"""P08-09: CLI completeness — --json, completion, exit codes, module info/audit, doctor."""

from __future__ import annotations

import ast
import json
import re
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from skyloft.cli import app
from skyloft.core.audit import AuditLog
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.doctor import (
    check_backups,
    check_clock,
    check_disk,
    check_modules,
    check_permissions,
    check_port,
)
from skyloft.exit_codes import ExitCode
from tests.helpers import modules_root, write_module

REPO = Path(__file__).resolve().parents[1]
BROKEN = """
[module]
id = "broken"
name = "Broken"
version = "0.1.0"
api = "1"
sdk = "^1.0"

[entry]
runtime = "python"
backend = "backend.main:register"

[requires]
contracts = ["nothing.here"]
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    monkeypatch.setenv("SKYLOFT_PORT", "1")  # nothing listens: the core is "stopped"
    monkeypatch.delenv("SKYLOFT_DEV", raising=False)
    root = modules_root(tmp_path)
    write_module(root, "demo")
    return tmp_path


def run(*args: str):
    return CliRunner().invoke(app, list(args))


@pytest.mark.parametrize(
    "argv",
    [
        ["module", "list"],
        ["module", "info", "demo"],
        ["module", "audit", "demo"],
        ["secret", "list"],
        ["backup", "list"],
        ["lock", "--check"],
        ["trust", "list"],
        ["version"],
        ["doctor"],
    ],
)
def test_every_read_command_speaks_json(home: Path, argv: list[str]) -> None:
    if argv[0] == "lock":
        assert run("lock").exit_code == 0
    result = CliRunner().invoke(app, [*argv, "--json"])
    json.loads(result.stdout)  # one document on stdout, whatever the exit code


def test_module_lint_speaks_json(home: Path) -> None:
    result = run("module", "lint", str(home / "modules" / "demo"), "--json")
    assert "findings" in json.loads(result.stdout)


def test_module_info_and_audit(home: Path) -> None:
    info = json.loads(run("module", "info", "demo", "--json").stdout)
    assert info["id"] == "demo" and info["state"] == "ok" and info["health"] == "ok"
    assert "lock" in info and "state_bytes" in info
    assert "demo" in run("module", "info", "demo").stdout
    missing = run("module", "info", "nope")
    assert missing.exit_code == ExitCode.USAGE and "skyloft module list" in missing.output

    migrate_core(home / "state")
    log = AuditLog(core_db_path(home / "state"))
    log.record(principal="owner", module="demo", action="secret.read", outcome="ok", target="pat")
    log.record(principal="owner", module="other", action="secret.read", outcome="ok")
    rows = json.loads(run("module", "audit", "demo", "--json").stdout)
    assert [(r["module"], r["action"]) for r in rows] == [("demo", "secret.read")]
    assert "secret.read" in run("module", "audit", "demo").stdout


def test_completion_script(home: Path) -> None:
    result = CliRunner().invoke(app, ["--show-completion", "bash"], prog_name="skyloft")
    assert result.exit_code == 0 and "_SKYLOFT_COMPLETE=complete_bash" in result.stdout


def test_reload_is_dev_only(home: Path, monkeypatch) -> None:
    refused = run("serve", "--reload")
    assert refused.exit_code == ExitCode.USAGE and "SKYLOFT_DEV=1" in refused.output


def test_exit_codes_table_matches_the_code() -> None:
    text = (REPO / "docs" / "guides" / "cli.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| (\d+) \| `([A-Z_]+)` \|", text, flags=re.M)
    assert {(int(code), name) for code, name in rows} == {(c.value, c.name) for c in ExitCode}


def test_the_cli_only_exits_with_named_codes() -> None:
    tree = ast.parse((REPO / "skyloft" / "cli.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        if name == "typer.Exit":
            args = node.args
        elif name == "_fail":
            args = node.args[1:]
        else:
            continue
        for arg in args:
            text = ast.unparse(arg)
            assert text.startswith("ExitCode.") or text in ("code",) or " if " in text, (
                f"cli.py:{node.lineno}: exit with {text}; use ExitCode"
            )


def test_doctor_explains_a_failed_module_with_the_fix(home: Path) -> None:
    write_module(home / "modules", "broken", BROKEN)
    assert run("module", "list").exit_code == 0  # the instance booted once: state exists
    result = run("doctor", "--json")
    report = json.loads(result.stdout)
    modules = next(c for c in report["checks"] if c["name"] == "modules")
    assert modules["level"] == "error" and result.exit_code == 2
    (line,) = modules["details"]
    assert line.startswith("broken: ") and "→ " in line and "skyloft" in line.split("→ ")[1]


def test_port_check_tells_free_from_taken() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert check_port("127.0.0.1", port, serving=False).level == "error"
    assert check_port("127.0.0.1", port, serving=False).level == "warn"  # free: not running
    assert check_port("127.0.0.1", port, serving=True).level == "ok"


def test_permissions_check(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    assert check_permissions(state).level == "ok"
    state.chmod(0o770)
    assert check_permissions(state).level == "warn"
    state.chmod(0o700)
    key = state / "secrets.key"
    key.write_text("k")
    key.chmod(0o644)
    failed = check_permissions(state)
    assert failed.level == "error" and failed.hint == f"chmod 600 {key}"


def test_clock_disk_and_backup_checks(tmp_path: Path) -> None:
    assert check_clock(datetime(2020, 1, 1, tzinfo=UTC)).level == "error"
    assert check_clock().level == "ok"

    def usage(free: int):
        return lambda _path: SimpleNamespace(free=free)

    assert check_disk(tmp_path, usage(100 * 1024**2)).level == "error"
    assert check_disk(tmp_path, usage(600 * 1024**2)).level == "warn"
    assert check_disk(tmp_path, usage(50 * 1024**3)).level == "ok"

    backups = tmp_path / "backups"
    assert check_backups(backups).level == "warn"  # none yet
    backups.mkdir()
    snap = backups / "skyloft-20261201T000000Z.tar.gz"
    snap.write_bytes(b"x")
    fresh = datetime.fromtimestamp(snap.stat().st_mtime, UTC)
    assert check_backups(backups, fresh + timedelta(days=1)).level == "ok"
    assert check_backups(backups, fresh + timedelta(days=9)).level == "warn"


def test_check_modules_suggests_update_for_unsupported() -> None:
    check = check_modules(
        [
            {"id": "ok", "state": "ok"},
            {"id": "old", "state": "unsupported", "error": "module.api: 0 is not supported"},
        ]
    )
    assert check.level == "error"
    assert check.details == ["old: module.api: 0 is not supported → skyloft module update old"]
