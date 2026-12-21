"""Serve the single-page shell from the core, same origin as the API (ADR-013).

No build step at install time: the shell ships as package data. Any unknown non-API
path returns ``index.html`` so browser history routing works; a missing asset stays a
404 so a broken reference is visible instead of silently parsed as HTML.
"""

from __future__ import annotations

import base64
import hashlib
import json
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

# The page's single copy of each shared library: bare specifier → asset stem. Module
# bundles keep these external; the browser resolves them through this map, so React is
# one instance whatever a module imports. ``scripts/vendor_ui.py`` pins the versions.
IMPORT_MAP: dict[str, str] = {
    "react": "react",
    "react/jsx-runtime": "react-jsx-runtime",
    "react-dom": "react-dom",
    "react-dom/client": "react-dom-client",
    "@skyloft/sdk": "skyloft-sdk",
}
IMPORT_MAP_MARKER = "<!-- skyloft:importmap -->"
_ASSET_NAME = re.compile(r"^(?P<stem>[a-z0-9-]+)\.[0-9a-f]{8}\.js$")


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
        return _index(index, assets)

    @app.get(f"/{ASSETS_DIRNAME}/{{path:path}}", include_in_schema=False)
    def shell_asset(path: str) -> Response:
        return serve_asset(assets, path)

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def shell_manifest() -> Response:
        target = directory / "manifest.webmanifest"
        if not target.is_file():
            return _not_found()
        return FileResponse(
            target, media_type="application/manifest+json", headers={"Cache-Control": _REVALIDATE}
        )

    @app.get("/sw.js", include_in_schema=False)
    def shell_worker() -> Response:
        template = directory / "sw.js"
        if not template.is_file():
            return _not_found()
        return Response(
            service_worker(template, index, assets),
            media_type="text/javascript",
            headers={"Cache-Control": _REVALIDATE},
        )

    @app.get("/{path:path}", include_in_schema=False)
    def shell_fallback(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return _not_found()
        # An extension means a file (asset, favicon, manifest), not a UI route.
        if "." in path.rsplit("/", 1)[-1]:
            return _not_found()
        return _index(index, assets)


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


def import_map(assets: Path) -> dict[str, dict[str, str]]:
    """Generated from the hashed files on disk, never hand-edited."""
    found = {}
    if assets.is_dir():
        for path in assets.iterdir():
            match = _ASSET_NAME.match(path.name)
            if match:
                found[match["stem"]] = f"/{ASSETS_DIRNAME}/{path.name}"
    return {"imports": {spec: found[stem] for spec, stem in IMPORT_MAP.items() if stem in found}}


def service_worker(template: Path, index: Path, assets: Path) -> str:
    """The worker, stamped with the build: any shell change makes a new, waiting worker."""
    html, _ = _render_index(index, assets)
    names = sorted(p.name for p in assets.iterdir() if p.is_file()) if assets.is_dir() else []
    build = hashlib.sha256("\n".join([html, *names]).encode()).hexdigest()[:12]
    precache = ["/", *(f"/{ASSETS_DIRNAME}/{name}" for name in names)]
    return (
        template.read_text(encoding="utf-8")
        .replace("__BUILD__", build)
        .replace("__PRECACHE__", json.dumps(precache))
    )


def _index(path: Path, assets: Path) -> Response:
    html, csp = _render_index(path, assets)
    return Response(
        html,
        media_type="text/html",
        headers={"Cache-Control": _REVALIDATE, "Content-Security-Policy": csp},
    )


def _render_index(path: Path, assets: Path) -> tuple[str, str]:
    html = path.read_text(encoding="utf-8")
    csp = SHELL_CSP
    if IMPORT_MAP_MARKER in html:
        script = json.dumps(import_map(assets), indent=2, sort_keys=True)
        html = html.replace(IMPORT_MAP_MARKER, f'<script type="importmap">{script}</script>')
        # An inline script: allowed by its hash, never by 'unsafe-inline'.
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        csp = csp.replace("script-src 'self'", f"script-src 'self' 'sha256-{digest}'")
    return html, csp


def _not_found() -> Response:
    # Rendered by the core's error envelope: {code, message, request_id}.
    raise HTTPException(
        status_code=404, detail={"code": "not_found", "message": "no such route or file"}
    )


def _safe_join(root: Path, relative: str) -> Path | None:
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) else None
