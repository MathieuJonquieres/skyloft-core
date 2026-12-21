"""Rasterise the shell icon to the PNG sizes an installable app needs (192, 512).

Pure standard library: the icon is three shapes, drawn here with 4x supersampling, and
written with ``zlib``. Run after changing the design, then ``scripts/hash_assets.py``::

    uv run python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "skyloft" / "web" / "assets"
SIZES = (192, 512)
SAMPLES = 4

# Same geometry as icon.svg, on a 64-unit canvas.
BACKGROUND = (0x10, 0x18, 0x28)
TRIANGLE = (0x7D, 0xD3, 0xFC)
DOT = (0xF8, 0xFA, 0xFC)


def _inside_rounded(x: float, y: float, r: float = 14.0) -> bool:
    cx = min(max(x, r), 64 - r)
    cy = min(max(y, r), 64 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _inside_triangle(x: float, y: float) -> bool:
    # M18 40 L32 16 L46 40 Z
    if y > 40 or y < 16:
        return False
    half = (y - 16) * 14 / 24
    return 32 - half <= x <= 32 + half


def colour(x: float, y: float) -> tuple[int, int, int, int]:
    if not _inside_rounded(x, y):
        return (0, 0, 0, 0)
    if (x - 32) ** 2 + (y - 44) ** 2 <= 25:
        return (*DOT, 255)
    if _inside_triangle(x, y):
        return (*TRIANGLE, 255)
    return (*BACKGROUND, 255)


def render(size: int) -> bytes:
    scale = 64 / size
    rows = []
    for py in range(size):
        row = bytearray(b"\x00")  # filter: none
        for px in range(size):
            total = [0, 0, 0, 0]
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    x = (px + (sx + 0.5) / SAMPLES) * scale
                    y = (py + (sy + 0.5) / SAMPLES) * scale
                    for i, value in enumerate(colour(x, y)):
                        total[i] += value
            count = SAMPLES * SAMPLES
            row += bytes(round(value / count) for value in total)
        rows.append(bytes(row))
    return png(size, b"".join(rows))


def png(size: int, raw: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    for size in SIZES:
        for old in ASSETS.glob(f"icon-{size}.*.png"):
            old.unlink()
        target = ASSETS / f"icon-{size}.00000000.png"
        target.write_bytes(render(size))
        print(target.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
