"""Print the changelog section of a tag; fail unless tag, package and code agree.

uv run python scripts/release_notes.py v1.0.0
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BLOB = "https://github.com/MathieuJonquieres/skyloft-core/blob"


def notes(tag: str, repo: Path = REPO) -> str:
    version = tag.removeprefix("v")
    package = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    code = re.search(
        r'^__version__ = "(.+)"$', (repo / "skyloft/__init__.py").read_text(encoding="utf-8"), re.M
    )
    for where, found in (
        ("pyproject.toml: version", package["project"]["version"]),
        ("skyloft/__init__.py: __version__", code[1] if code else None),
    ):
        if tag != f"v{version}" or found != version:
            raise SystemExit(f"{where}: is {found}, the tag is {tag}\n  hint: bump it, then tag")
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    section = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not section or not section[1].strip():
        raise SystemExit(f"CHANGELOG.md: no section '## {version}'\n  hint: describe the version")
    # A release page is not in the repository: its relative links would be broken.
    return re.sub(r"\]\((?!https?:)", f"]({BLOB}/{tag}/", section[1].strip())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: release_notes.py vX.Y.Z")
    print(notes(sys.argv[1]))
