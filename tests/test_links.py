"""Every relative link in the documentation must resolve.

The plan is the resume point for a session with no memory: a link that points at a renamed
or deleted file silently sends the next agent to an empty page.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\]\((?P<target>[^)\s]+)\)")
SKIP_PREFIXES = ("http://", "https://", "mailto:", "#")


def markdown_files() -> list[Path]:
    return [path for path in ROOT.rglob("*.md") if ".venv" not in path.parts]


def broken_links() -> list[str]:
    problems: list[str] = []
    for path in markdown_files():
        for target in LINK.findall(path.read_text(encoding="utf-8")):
            if target.startswith(SKIP_PREFIXES):
                continue
            clean = target.split("#", 1)[0]
            if not clean:
                continue
            resolved = (path.parent / clean).resolve()
            if not resolved.exists():
                problems.append(f"{path.relative_to(ROOT)}: {target}")
    return problems


def test_no_broken_relative_links():
    problems = broken_links()

    assert not problems, "broken documentation links:\n" + "\n".join(problems)


def test_the_agent_entry_point_points_at_existing_files():
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert "docs/plan/STATUS.md" in agents
    assert "docs/planning/environments.md" in agents
