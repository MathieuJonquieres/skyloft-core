"""Vendor the icons a tab may name in its manifest (``icon = "server"``), as one ES module.

Lucide, pinned here and nowhere else. Only the names below ship: a tab that names another
gets the ``puzzle`` icon. After editing the list::

    uv run python scripts/vendor_icons.py      # download, then: scripts/hash_assets.py
"""

from __future__ import annotations

import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "1.96.0"
TARBALL = f"https://registry.npmjs.org/lucide-static/-/lucide-static-{VERSION}.tgz"
ASSETS = Path(__file__).resolve().parents[1] / "skyloft" / "web" / "assets"

NAMES = [
    "activity",
    "archive",
    "arrow-left",
    "arrow-right",
    "bell",
    "book-marked",
    "bot",
    "bug",
    "calendar",
    "camera",
    "chart-line",
    "check",
    "chevron-right",
    "circle-alert",
    "circle-play",
    "clipboard-list",
    "clock",
    "cloud",
    "code",
    "container",
    "cpu",
    "credit-card",
    "database",
    "download",
    "external-link",
    "file",
    "file-text",
    "film",
    "folder",
    "folder-git-2",
    "gamepad-2",
    "gauge",
    "git-branch",
    "globe",
    "hard-drive",
    "heart",
    "history",
    "home",
    "image",
    "inbox",
    "info",
    "key-round",
    "layout-dashboard",
    "lightbulb",
    "link",
    "list",
    "list-checks",
    "lock",
    "mail",
    "map-pin",
    "menu",
    "message-square",
    "messages-square",
    "mic",
    "monitor",
    "monitor-cog",
    "moon",
    "music",
    "network",
    "package",
    "panel-left",
    "pencil",
    "phone",
    "plug",
    "plus",
    "power",
    "printer",
    "puzzle",
    "qr-code",
    "radio",
    "refresh-cw",
    "rocket",
    "router",
    "rss",
    "save",
    "scroll-text",
    "search",
    "send",
    "server",
    "settings",
    "share-2",
    "shield",
    "shopping-cart",
    "smartphone",
    "sparkles",
    "square-terminal",
    "star",
    "sun",
    "tag",
    "terminal",
    "thermometer",
    "ticket",
    "timer",
    "trash-2",
    "trending-up",
    "truck",
    "tv",
    "upload",
    "user",
    "users",
    "utensils",
    "video",
    "wallet",
    "waypoints",
    "wifi",
    "wrench",
    "zap",
]


def shapes(svg: str) -> str:
    """What is inside ``<svg>``: the shell draws the frame."""
    inner = re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S)
    if inner is None or re.search(
        r"<(?!/|path|circle|rect|line|polyline|polygon|ellipse)", inner[1]
    ):
        raise ValueError("unexpected content")
    return re.sub(r"\s+", " ", inner[1]).replace("> <", "><").replace(" />", "/>").strip()


def collect(package: tarfile.TarFile) -> tuple[dict[str, str], str]:
    def read(name: str) -> str:
        try:
            handle = package.extractfile(f"package/{name}")
        except KeyError:
            handle = None
        if handle is None:
            raise SystemExit(f"{name}: not in lucide {VERSION}\nhint: https://lucide.dev/icons")
        return handle.read().decode("utf-8")

    icons = {name: shapes(read(f"icons/{name}.svg")) for name in sorted(NAMES)}
    return icons, read("LICENSE")


def main() -> int:
    with urllib.request.urlopen(TARBALL, timeout=60) as response:  # pinned, run by hand
        archive = io.BytesIO(response.read())
    with tarfile.open(fileobj=archive, mode="r:gz") as package:
        icons, licence = collect(package)
    text = f"/* lucide {VERSION} — vendored by scripts/vendor_icons.py\n\n{licence.strip()}\n*/\n"
    text += f"export const ICONS = {json.dumps(icons, indent=2)};\n"
    for old in ASSETS.glob("icons.*.js"):
        old.unlink()
        for user in ASSETS.glob("*.js"):  # hash_assets.py follows this name, not a lost one
            content = user.read_text(encoding="utf-8")
            if old.name in content:
                user.write_text(content.replace(old.name, "icons.00000000.js"), encoding="utf-8")
    (ASSETS / "icons.00000000.js").write_text(text, encoding="utf-8")
    print(f"{len(icons)} icons, {len(text) // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
