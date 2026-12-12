"""Test helpers: build throwaway instances without touching the repository."""

from __future__ import annotations

import textwrap
from pathlib import Path

from skyloft.config import Settings

REPO = Path(__file__).resolve().parents[1]

MINIMAL = """
[module]
id = "demo"
name = "Demo"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module."

[entry]
runtime = "python"
backend = "backend.main:register"
"""

BACKEND_OK = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()


@router.get("/ping")
@permission("demo:read")
def ping():
    return {"ok": True}


def register(ctx):
    return router
"""


def modules_root(tmp_path: Path) -> Path:
    root = tmp_path / "modules"
    root.mkdir(parents=True, exist_ok=True)
    return root


def write_module(
    root: Path,
    module_id: str,
    manifest: str = MINIMAL,
    backend: str | None = BACKEND_OK,
) -> Path:
    path = root / module_id
    (path / "backend").mkdir(parents=True, exist_ok=True)
    (path / "backend" / "__init__.py").write_text("", encoding="utf-8")
    if backend is not None:
        (path / "backend" / "main.py").write_text(textwrap.dedent(backend), encoding="utf-8")
    (path / "module.toml").write_text(textwrap.dedent(manifest), encoding="utf-8")
    return path


def settings_for(tmp_path: Path, modules_dir: Path) -> Settings:
    return Settings(
        home=tmp_path,
        modules_dir=modules_dir,
        state_dir=tmp_path / "state",
        log_level="warning",
    )
