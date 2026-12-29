"""P09-06: the authoring guide only names commands and SDK names that exist."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from typer.testing import CliRunner

import skyloft.sdk as sdk
import skyloft.testing as testing
from skyloft.cli import app as cli
from skyloft.scaffold import new_module

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "guides" / "authoring.md"
TEXT = GUIDE.read_text(encoding="utf-8")


def commands() -> list[list[str]]:
    found = []
    for block in re.findall(r"```sh\n(.*?)```", TEXT, flags=re.S):
        for line in block.splitlines():
            line = line.split("#", 1)[0].strip()
            line = line.removeprefix("uv run ").strip()
            if line.startswith("skyloft "):
                found.append(shlex.split(line)[1:])
    return found


def test_the_guide_has_the_full_path() -> None:
    names = {" ".join(c[:2]) for c in commands()}
    for step in ("module new", "module lint", "module keygen", "module pack", "module install"):
        assert step in names, step
    for topic in ("No account exists", "Public routes", "Sign and release"):
        assert topic in TEXT


@pytest.mark.parametrize("argv", commands(), ids=lambda argv: " ".join(argv[:2]))
def test_every_command_and_option_exists(argv: list[str]) -> None:
    words = [a for a in argv if not a.startswith("-")]
    path = words[:2] if words[0] in {"module", "trust", "secret", "backup"} else words[:1]
    result = CliRunner().invoke(cli, [*path, "--help"])
    assert result.exit_code == 0, result.output
    text = re.sub(r"\x1b\[[0-9;]*m", "", result.output)  # help is coloured under GitHub Actions
    for option in (a.split("=", 1)[0] for a in argv if a.startswith("--")):
        assert option in text, f"{' '.join(path)}: {option} is not an option"


def test_every_sdk_name_in_python_snippets_exists() -> None:
    for block in re.findall(r"```python\n(.*?)```", TEXT, flags=re.S):
        for module, names in re.findall(r"from (skyloft\.\w+) import ([\w, ]+)", block):
            target = {"skyloft.sdk": sdk, "skyloft.testing": testing}[module]
            for name in (n.strip() for n in names.split(",")):
                assert hasattr(target, name), f"{module}.{name}"


def test_published_topics_carry_the_module_id() -> None:
    topics = re.findall(r"ctx\.publish\(\s*\"([^\"]+)\"", TEXT)
    assert topics and all(topic.startswith("weather.") for topic in topics), topics


def test_the_data_example_works_in_a_scaffolded_module(tmp_path: Path) -> None:
    section = TEXT.split("**Data.**", 1)[1].split("\n## ", 1)[0]
    sql = re.search(r"```sql\n(.*?)```", section, flags=re.S)[1]
    code = re.search(r"```python\n(.*?)```", section, flags=re.S)[1]
    root = new_module("weather", tmp_path / "weather", template="tab-job").root
    name = re.search(r"-- (backend/migrations/\S+)", sql)[1]
    (root / name).parent.mkdir(exist_ok=True)
    (root / name).write_text(sql, encoding="utf-8")
    with (root / "backend" / "main.py").open("a", encoding="utf-8") as main:
        main.write("\n\n" + code)
    with testing.module_client(root, role="member") as client:
        assert client.module.state == "ok", client.module.error
        assert client.post("/api/m/weather/cities", json={"name": "Lyon"}).json() == {"id": 1}
        assert client.get("/api/m/weather/cities").json() == [{"id": 1, "name": "Lyon"}]
