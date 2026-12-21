"""``GET /api/shell/tabs``: what the shell draws, for the principal asking.

Open to every principal (the shell must render something for a guest). Only modules that
loaded appear; a failed module's tab is hidden. A tab above the principal's role stays in
the list, ``allowed: false``, so the shell can show it disabled instead of pretending
the feature does not exist.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from skyloft.core.authz import ROLE_RANK, Role

router = APIRouter(tags=["shell"])


@router.get("/api/shell/tabs")
def tabs(request: Request) -> dict[str, object]:
    runtime = request.app.state.skyloft
    principal = runtime.resolver(request)
    rank = ROLE_RANK[principal.role]
    return {
        "principal": {"id": principal.id, "name": principal.name, "role": principal.role},
        "tabs": [
            {**tab, "allowed": rank >= ROLE_RANK[Role(tab["audience"])]}
            for tab in runtime.registry.tabs()
        ],
    }
