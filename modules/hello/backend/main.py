"""Reference module backend.

Imports come from ``skyloft.sdk`` only: if a module needs something that is not there, the
SDK is incomplete, not the module.
"""

from __future__ import annotations

from typing import Any

from skyloft.sdk import APIRouter, ModuleContext, permission

router = APIRouter()
_ctx: ModuleContext | None = None


@router.get("/greeting")
@permission("hello:read")
def greeting() -> dict[str, str]:
    """Read access: a guest may call this. Shaped by the module's settings."""
    settings = _ctx.settings if _ctx else {}
    text = settings.get("greeting") or "hello from a module"
    if settings.get("shout"):
        text = text.upper()
    return {"message": " ".join([text] * int(settings.get("repeat") or 1))}


@router.post("/echo")
@permission("hello:write")
def echo(payload: dict[str, Any]) -> dict[str, Any]:
    """Write access: requires the member role."""
    return {"echo": payload}


def health() -> None:
    """Called before mounting. Raising here marks the module failed, not the core."""


def register(ctx: ModuleContext) -> APIRouter:
    """Called once at boot. Returns the router the core mounts under /api/m/<id>."""
    global _ctx
    _ctx = ctx
    ctx.logger.info("hello module registered (state dir: %s)", ctx.state_dir)
    return router
