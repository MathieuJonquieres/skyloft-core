"""Serve the single-page shell from the core, same origin as the API (ADR-013).

No build step at install time: the shell ships as package data. Any unknown non-API
path returns ``index.html`` so browser history routing works; a missing asset stays a
404 so a broken reference is visible instead of silently parsed as HTML.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from skyloft.core.edge import SHELL_CSP

SHELL_DIR = Path(__file__).resolve().parent / "web"
ASSETS_DIRNAME = "assets"

# A content hash in the filename makes the file safe to cache forever; anything else is
# revalidated so a hand-edited shell never serves stale bytes.
_HASHED = re.compile(r"[-.][0-9a-f]{8,}\.")
_IMMUTABLE = "public, max-age=31536000, immutable"
_REVALIDATE = "no-cache"


def mount_shell(app: FastAPI, directory: Path = SHELL_DIR) -> None:
    directory = directory.resolve()
    index = directory / "index.html"
    assets = directory / ASSETS_DIRNAME
    if not index.is_file():
        raise RuntimeError(
            f"{index}: missing shell index\n"
            "hint: reinstall skyloft or build the front-end into skyloft/web"
        )

    @app.get("/", include_in_schema=False)
    def shell_index() -> Response:
        return _index(index)

    @app.get(f"/{ASSETS_DIRNAME}/{{path:path}}", include_in_schema=False)
    def shell_asset(path: str) -> Response:
        return serve_asset(assets, path)

    @app.get("/{path:path}", include_in_schema=False)
    def shell_fallback(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return _not_found()
        # An extension means a file (asset, favicon, manifest), not a UI route.
        if "." in path.rsplit("/", 1)[-1]:
            return _not_found()
        return _index(index)


def asset_response(target: Path) -> Response:
    """A static file: cached forever when its name carries a content hash."""
    cache = _IMMUTABLE if _HASHED.search(target.name) else _REVALIDATE
    return FileResponse(target, headers={"Cache-Control": cache})


def serve_asset(root: Path, relative: str) -> Response:
    """``root/relative`` or the 404 envelope; never a path outside ``root``."""
    target = _safe_join(root.resolve(), relative)
    if target is None or not target.is_file():
        return _not_found()
    return asset_response(target)


def _index(path: Path) -> Response:
    return FileResponse(
        path,
        media_type="text/html",
        headers={"Cache-Control": _REVALIDATE, "Content-Security-Policy": SHELL_CSP},
    )


def _not_found() -> Response:
    # Rendered by the core's error envelope: {code, message, request_id}.
    raise HTTPException(
        status_code=404, detail={"code": "not_found", "message": "no such route or file"}
    )


def _safe_join(root: Path, relative: str) -> Path | None:
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) else None
