"""Core API: process health. Public by design, so a probe never needs a principal."""

from __future__ import annotations

from fastapi import APIRouter, Request

from skyloft import __version__
from skyloft.core.edge import secure_context

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health(request: Request) -> dict[str, object]:
    # As the browser sees it, after the trusted proxy's headers: `doctor` compares the two.
    scheme, host = request.url.scheme, request.headers.get("host", "")
    return {
        "status": "ok",
        "version": __version__,
        "scheme": scheme,
        "secure_context": secure_context(scheme, host),
    }
