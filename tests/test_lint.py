"""P09-05: every lint rule has a failing example and an actionable message."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.artifacts import Keyring, pack
from skyloft.core.install import Installer, InstallError
from skyloft.lint import MAX_FILE, lint_module
from skyloft.scaffold import CHOICES, new_module

REPO = Path(__file__).resolve().parents[1]


def scaffold(tmp_path: Path, template: str = "tab-job") -> Path:
    return new_module("demo", tmp_path / "demo", template=template).root


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, old
    path.write_text(text.replace(old, new))


def only_error(root: Path) -> str:
    report = lint_module(root)
    assert len(report.errors) == 1, report.render()
    rendered = report.errors[0].render()
    assert "hint:" in rendered
    return rendered


@pytest.mark.parametrize("template", CHOICES)
def test_fresh_templates_are_clean(tmp_path: Path, template: str) -> None:
    report = lint_module(scaffold(tmp_path, template))
    assert report.findings == [], report.render()


def test_repository_modules_are_clean() -> None:
    for root in [REPO / "modules" / "hello", *sorted((REPO / "tests/fixtures/modules").iterdir())]:
        if root.is_dir():
            assert lint_module(root).errors == [], root


def test_invalid_manifest(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    edit(root / "module.toml", 'version     = "0.1.0"', 'version     = "one"')
    assert "module.toml: module.version" in only_error(root)


def test_missing_manifest(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    assert "module.toml: <file>: missing" in only_error(tmp_path / "empty")


def test_sdk_range_excluding_this_core(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    edit(root / "module.toml", 'sdk         = "^1.0"', 'sdk         = "^2.0"')
    out = lint_module(root).render()
    assert "module.sdk" in out and "SDK" in out


def test_sdk_range_without_upper_bound(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    edit(root / "module.toml", 'sdk         = "^1.0"', 'sdk         = ">=1.0"')
    out = only_error(root)
    assert "no upper bound" in out and 'sdk = "^1.0"' in out


def test_unknown_contract(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    edit(
        root / "module.toml", "[access]", '[requires]\ncontracts = ["weather.forecast"]\n\n[access]'
    )
    out = only_error(root)
    assert "requires: unknown contract 'weather.forecast'" in out
    assert "devices.inventory" in out


def test_contract_version_that_does_not_exist(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    edit(
        root / "module.toml",
        "[access]",
        '[requires]\ncontracts = ["devices.inventory@^2.0"]\n\n[access]',
    )
    assert 'require "devices.inventory@^1.0"' in only_error(root)


def test_provided_version_unknown_to_the_core(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    edit(root / "module.toml", "[access]", '[provides]\ncontracts = ["vcs.remote@1.4"]\n\n[access]')
    assert 'provide "vcs.remote@1.0"' in only_error(root)


def test_bundled_react(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    (root / "ui" / "dist" / "vendor.js").write_text(
        "export const x = {__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE: 1};"
    )
    out = only_error(root)
    assert "ui/dist/vendor.js: ui: bundles its own copy of React" in out
    assert "external" in out


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("import dayjs from 'dayjs';", "not in the shell's import map"),
        ("import { x } from 'https://esm.sh/react';", "remote import"),
        ("const m = await import('/api/m/other/ui/index.js');", "reaches outside this module"),
        ("export { y } from 'lodash';", "not in the shell's import map"),
    ],
)
def test_ui_imports_outside_the_import_map(tmp_path: Path, line: str, message: str) -> None:
    root = scaffold(tmp_path)
    index = root / "ui" / "dist" / "index.js"
    index.write_text(line + "\n" + index.read_text())
    assert message in only_error(root)


def test_ui_entry_missing(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    (root / "ui" / "dist" / "index.js").unlink()
    assert "ui.entry: 'ui/dist/index.js' does not exist" in only_error(root)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("from skyloft.core.db import MODULE_DB", "core internals are not part of the SDK"),
        ("import skyloft.app", "core internals"),
        ("from skyloft import config", "core internals"),
        ("from modules.hello.backend import main", "modules never import other modules"),
        ("import skyloft_mod_hello.backend.main", "modules never import other modules"),
        ("from ... import something", "climbs out of the module"),
    ],
)
def test_forbidden_python_imports(tmp_path: Path, line: str, message: str) -> None:
    root = scaffold(tmp_path, "minimal")
    main = root / "backend" / "main.py"
    main.write_text(line + "\n" + main.read_text())
    out = only_error(root)
    assert "backend/main.py: line 1" in out and message in out


def test_allowed_python_imports(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    main = root / "backend" / "main.py"
    main.write_text(
        "from skyloft import sdk\nfrom skyloft.contracts import devices\nfrom . import x\n"
        + main.read_text()
    )
    assert lint_module(root).errors == []


def test_tests_are_not_linted_for_imports(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    (root / "tests" / "test_x.py").write_text("from skyloft.core.db import MODULE_DB\n")
    assert lint_module(root).errors == []


def test_syntax_error(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    (root / "backend" / "broken.py").write_text("def (:\n")
    assert "syntax error" in only_error(root)


def test_oversized_file(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    (root / "data.bin").write_bytes(b"\0" * (MAX_FILE + 1))
    assert "data.bin: size:" in only_error(root)


def test_cli_exit_codes(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    runner = CliRunner()
    ok = runner.invoke(cli, ["module", "lint", str(root)])
    assert ok.exit_code == 0 and "ok (0 error(s)" in ok.output
    edit(root / "module.toml", 'sdk         = "^1.0"', 'sdk         = ">=1.0"')
    bad = runner.invoke(cli, ["module", "lint", str(root)])
    assert bad.exit_code == 1
    assert "error: module.toml: module.sdk" in bad.output and "1 error(s)" in bad.output


def test_install_refuses_an_artifact_that_fails_lint(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    main = root / "backend" / "main.py"
    main.write_text("from skyloft.core import db  # noqa: F401\n" + main.read_text())
    key = Ed25519PrivateKey.generate()
    artifact = pack(root, tmp_path / "dist", key)
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    home = tmp_path / "home"
    inst = Installer(
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        keyring=ring,
    )
    with pytest.raises(InstallError) as exc:
        inst.install(str(artifact))
    assert exc.value.step == "validate"
    assert "core internals" in str(exc.value)
    assert not (home / "modules" / "demo").exists()


def test_permission_without_a_floor_is_a_warning(tmp_path: Path) -> None:
    root = scaffold(tmp_path, "minimal")
    edit(root / "backend" / "main.py", '@permission("demo:read")', '@permission("demo:admin")')
    report = lint_module(root)
    assert report.errors == []
    assert len(report.warnings) == 1
    out = report.warnings[0].render()
    assert out.startswith("warning: backend/main.py: line")
    assert "'demo:admin' is not in [access]" in out and '"demo:admin" = "member"' in out
    strict = CliRunner().invoke(cli, ["module", "lint", str(root), "--strict"])
    assert strict.exit_code == 1
