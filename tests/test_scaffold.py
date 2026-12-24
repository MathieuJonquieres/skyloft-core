"""P09-04: `module new` → the module's own tests → pack → install on a clean instance."""

from __future__ import annotations

import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.artifacts import Keyring, pack
from skyloft.core.install import Installer
from skyloft.scaffold import CHOICES, ScaffoldError, new_module
from skyloft.testing import module_client


def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=cwd, capture_output=True, text=True, timeout=120
    )


@pytest.mark.parametrize("template", CHOICES)
def test_a_scaffold_passes_its_own_tests_and_lint(tmp_path: Path, template: str) -> None:
    made = new_module("demo-mod", tmp_path / "demo", template=template)
    assert (made.root / ".github" / "workflows" / "ci.yml").is_file()
    assert (made.root / ".gitignore").is_file()
    assert not list(made.root.rglob("*.tmpl"))
    assert "{{" not in (made.root / "module.toml").read_text()

    tests = run("pytest", "-q", "-p", "no:cacheprovider", cwd=made.root)
    assert tests.returncode == 0, tests.stdout + tests.stderr
    lint = run("ruff", "check", "--no-cache", ".", cwd=made.root)
    assert lint.returncode == 0, lint.stdout
    fmt = run("ruff", "format", "--check", "--no-cache", ".", cwd=made.root)
    assert fmt.returncode == 0, fmt.stdout


@pytest.mark.parametrize("template", CHOICES)
def test_scaffold_pack_install_on_a_clean_instance(tmp_path: Path, template: str) -> None:
    made = new_module("demo-mod", tmp_path / "demo", template=template)
    (made.root / "author.key").write_text("not a real key\n")  # must never ship
    key = Ed25519PrivateKey.generate()
    artifact = pack(made.root, made.root / "dist", key)

    with tarfile.open(artifact) as tar:
        names = set(tar.getnames())
    assert "module.toml" in names and "backend/main.py" in names
    for dev_only in ("tests/test_module.py", "pyproject.toml", ".github/workflows/ci.yml"):
        assert dev_only not in names
    assert "author.key" not in names and ".gitignore" not in names
    if template == "tab-job":
        assert "ui/dist/index.js" in names

    ring = Keyring()
    ring.add(key.public_key(), "community", "author")
    home = tmp_path / "home"
    installer = Installer(
        modules_root=home / "modules",
        state_root=home / "state",
        lock_path=home / "skyloft.lock",
        keyring=ring,
    )
    report = installer.install(str(artifact), allow=frozenset({"official", "community"}))
    assert report.module == "demo-mod" and report.trust == "community"

    installed = home / "modules" / "demo-mod"
    with module_client(installed, role="member") as client:
        assert client.module.state == "ok", client.module.error
        path = "/api/m/demo-mod/ping" if template == "minimal" else "/api/m/demo-mod/status"
        assert client.get(path).status_code == 200


def test_cli_new_then_refuses_to_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / "weather"
    first = runner.invoke(cli, ["module", "new", "weather", "--dir", str(target)])
    assert first.exit_code == 0, first.output
    assert "uv run pytest" in first.output
    assert 'name        = "Weather"' in (target / "module.toml").read_text()

    again = runner.invoke(cli, ["module", "new", "weather", "--dir", str(target)])
    assert again.exit_code == 1
    assert "exists and is not empty" in again.output
    assert "hint:" in again.output


@pytest.mark.parametrize(
    ("module_id", "template", "message"),
    [
        ("Weather", "minimal", "id: must be kebab-case"),
        ("2fa", "minimal", "id: must be kebab-case"),
        ("weather", "full", "template: unknown"),
    ],
)
def test_bad_input_is_refused_with_a_hint(
    tmp_path: Path, module_id: str, template: str, message: str
) -> None:
    with pytest.raises(ScaffoldError) as exc:
        new_module(module_id, tmp_path / "x", template=template)
    assert message in str(exc.value)
    assert "hint:" in str(exc.value)
    assert not (tmp_path / "x").exists()


def test_module_client_reports_a_broken_module(tmp_path: Path) -> None:
    made = new_module("broken", tmp_path / "broken")
    main = made.root / "backend" / "main.py"
    main.write_text(
        main.read_text().replace(
            '"""Called before mounting.', 'raise RuntimeError("boom")\n    """'
        )
    )
    with module_client(made.root) as client:
        assert client.module.state == "failed"
        assert "boom" in (client.module.error or "")
        assert client.get("/api/health").status_code == 200
