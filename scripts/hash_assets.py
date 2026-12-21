"""Rename web shell assets to their content hash and rewrite references.

Run after editing anything in ``skyloft/web/assets``::

    uv run python scripts/hash_assets.py          # rename + rewrite
    uv run python scripts/hash_assets.py --check  # exit 1 if a name does not match

A file is named ``<stem>.<8 hex>.<ext>``; the hash is the first 8 hex digits of the
sha256 of its content, so the shell can serve it with an immutable cache header. Files
referencing other assets are rewritten, and hashed again, until the names are stable.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "skyloft" / "web"
ASSETS = WEB / "assets"
NAME = re.compile(r"^(?P<stem>[a-z0-9-]+)\.(?P<hash>[0-9a-f]{8})\.(?P<ext>[a-z0-9]+)$")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def texts() -> list[Path]:
    return [
        WEB / "index.html",
        WEB / "manifest.webmanifest",
        WEB / "sw.js",
        *(p for p in ASSETS.iterdir() if p.suffix in {".js", ".css", ".html", ".webmanifest"}),
    ]


def mismatches() -> list[tuple[Path, str]]:
    wrong = []
    for path in sorted(ASSETS.iterdir()):
        match = NAME.match(path.name)
        if match is None:
            continue
        actual = digest(path)
        if match["hash"] != actual:
            wrong.append((path, f"{match['stem']}.{actual}.{match['ext']}"))
    return wrong


def main(argv: list[str]) -> int:
    if "--check" in argv:
        wrong = mismatches()
        for path, expected in wrong:
            print(
                f"{path.relative_to(WEB.parent.parent)}: name does not match content (expected {expected})"
            )
            print("  hint: uv run python scripts/hash_assets.py")
        return 1 if wrong else 0
    for _ in range(10):
        wrong = mismatches()
        if not wrong:
            return 0
        for path, new_name in wrong:
            old_name = path.name
            path.rename(path.with_name(new_name))
            for text in texts():
                content = text.read_text(encoding="utf-8")
                if old_name in content:
                    text.write_text(content.replace(old_name, new_name), encoding="utf-8")
    print("asset names did not stabilise (circular references?)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
