"""Core API: process health. Public by design, so a probe never needs a principal."""

from __future__ import annotations

import sqlite3
from collections import Counter

from fastapi import APIRouter, Request, Response

from skyloft import __version__
from skyloft.core.db import connect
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


@router.get("/api/system/ready")
def ready(request: Request, response: Response) -> dict[str, object]:
    """Readiness for a probe or a load balancer: database, workers, module counts.

    Public like ``/api/health``, so it says how many modules failed, never which.
    A failed module does not make the core unready: the rest keeps serving.
    """
    runtime = request.app.state.skyloft
    checks: dict[str, str] = {}
    try:
        conn = connect(runtime.db_path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        checks["database"] = "ok"
    except sqlite3.Error as exc:
        checks["database"] = f"error: {type(exc).__name__}"
    checks["jobs"] = "ok" if runtime.jobs.running else "stopped"
    checks["scheduler"] = "ok" if runtime.scheduler.running else "stopped"
    states = Counter(str(m.state) for m in runtime.registry.all())
    is_ready = all(value == "ok" for value in checks.values())
    if not is_ready:
        response.status_code = 503
    return {"ready": is_ready, "checks": checks, "modules": dict(states)}
