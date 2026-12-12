"""Core API: process health. Public by design, so a probe never needs a principal."""

from __future__ import annotations

from fastapi import APIRouter

from skyloft import __version__

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
