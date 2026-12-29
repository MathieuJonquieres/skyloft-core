"""Rasterise icon.svg to the PNG sizes an installable app needs (192, 512).

Drawn by the browser of the test suite. Run after changing the design, then
``scripts/hash_assets.py``::

    uv run --extra dev python scripts/make_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "skyloft" / "web" / "assets"
SIZES = (192, 512)


def main() -> int:
    sys.path.insert(0, str(ASSETS.parents[2]))
    from tests.browser import browser_page

    svg = next(ASSETS.glob("icon.*.svg")).read_text(encoding="utf-8")
    for size in SIZES:
        with browser_page(viewport={"width": size, "height": size}) as page:
            page.set_content(f"<style>body{{margin:0}}svg{{display:block}}</style>{svg}")
            target = ASSETS / f"icon-{size}.00000000.png"
            for old in ASSETS.glob(f"icon-{size}.*.png"):
                old.unlink()
                for text in (ASSETS.parent / "index.html", ASSETS.parent / "manifest.webmanifest"):
                    content = text.read_text(encoding="utf-8")
                    text.write_text(content.replace(old.name, target.name), encoding="utf-8")
            page.screenshot(path=target, omit_background=True)
            print(target.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
