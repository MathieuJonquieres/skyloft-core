"""``/api/shell/*``: what the shell and the UI SDK need, for the principal asking.

Open to every principal (the shell must render something for a guest); each answer is
computed for that principal.

- ``tabs``: only modules that loaded appear; a failed module's tab is hidden. A tab above
  the principal's role stays listed with ``allowed: false`` so the shell can show it
  disabled instead of pretending the feature does not exist.
- ``me``: the principal (``usePrincipal``).
- ``permissions``: yes/no per permission name (``usePermission``); the real check stays
  on every route, this only drives what the UI offers.
- ``settings/{module}``: current values of a loaded module's settings (``useSettings``),
  secret-format fields left out.
  Reading is open, as the module's own UI needs them; writing stays operator-only through
  ``PUT /api/system/settings/{scope}``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from skyloft.core.authz import ROLE_RANK, Principal, Role
from skyloft.core.current import principal_var
from skyloft.core.errors import ApiError
from skyloft.core.settings import module_scope

router = APIRouter(prefix="/api/shell", tags=["shell"])


def _principal(request: Request) -> Principal:
    principal = request.app.state.skyloft.resolver(request)
    request.state.principal = principal
    principal_var.set(principal)
    return principal


def _describe(principal: Principal) -> dict[str, object]:
    return {"id": principal.id, "name": principal.name, "role": principal.role}


@router.get("/tabs")
def tabs(request: Request) -> dict[str, object]:
    principal = _principal(request)
    rank = ROLE_RANK[principal.role]
    return {
        "principal": _describe(principal),
        "tabs": [
            {**tab, "allowed": rank >= ROLE_RANK[Role(tab["audience"])]}
            for tab in request.app.state.skyloft.registry.tabs()
        ],
    }


@router.get("/me")
def me(request: Request) -> dict[str, object]:
    return _describe(_principal(request))


@router.get("/permissions")
def permissions(
    request: Request, name: Annotated[list[str] | None, Query()] = None
) -> dict[str, bool]:
    principal = _principal(request)
    authz = request.app.state.skyloft.authz
    return {item: authz.check(principal, item) for item in name or []}


@router.get("/settings/{module_id}")
def settings(request: Request, module_id: str) -> dict[str, object]:
    _principal(request)
    runtime = request.app.state.skyloft
    scope = module_scope(module_id)
    if module_id not in {module.module_id for module in runtime.registry.ok()} or (
        scope not in runtime.settings_registry.scopes()
    ):
        raise ApiError(
            404, "not_found", f"module '{module_id}' has no settings",
            hint="declare [settings] schema in module.toml",
        )  # fmt: skip
    # A secret-format field never leaves the server through this open route.
    fields = runtime.settings_registry.describe(scope)["fields"]
    return {
        "module": module_id,
        "values": {field["key"]: field["value"] for field in fields if not field["secret"]},
    }
