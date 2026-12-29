"""``<cache>/modules/<id>/``: data a module can rebuild (builds, thumbnails, downloads).

Kept apart from the state because it follows other rules: never in a backup, emptied at any
time by ``skyloft gc --cache``, removed with the module, and free to live on a slower disk
(``[server] cache`` in skyloft.toml). A module must work when it finds it empty.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def module_cache_dir(cache_root: Path, module_id: str) -> Path:
    return cache_root / "modules" / module_id


def _bytes(path: Path) -> int:
    if path.is_symlink() or not path.is_dir():
        return path.lstat().st_size
    return sum(f.lstat().st_size for f in path.rglob("*") if f.is_symlink() or f.is_file())


def clear(cache_root: Path, module_id: str | None = None, *, dry_run: bool = False) -> dict:
    """Empty the modules' caches; returns the bytes released per module.

    Only the content goes: the directory itself may be mounted in a running container. What
    cannot be deleted is left there and not counted.
    """
    root = cache_root / "modules"
    released: dict[str, int] = {}
    if not root.is_dir():
        return released
    for directory in sorted(root.iterdir()):
        if directory.is_symlink() or not directory.is_dir():
            continue
        if module_id is not None and directory.name != module_id:
            continue
        total = 0
        for item in directory.iterdir():
            try:
                size = _bytes(item)
                if not dry_run:
                    if item.is_dir() and not item.is_symlink():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
            except OSError:  # in use, vanished, or owned by somebody else
                continue
            total += size
        released[directory.name] = total
    return released
