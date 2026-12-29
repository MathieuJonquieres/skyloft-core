"""``/api/shell/*``: what the shell and the UI SDK need, for the principal asking.

Open to every principal (the shell must render something for a guest); each answer is
computed for that principal.

- ``tabs``: only modules that loaded appear; a failed module's tab is hidden. A tab above
  the principal's role stays listed with ``allowed: false`` and no ``entry`` so the shell
  can show it disabled; the bundle itself is refused to that principal.
- ``badges``: the counts modules put on the tabs this principal may open.
- ``me``: the principal (``usePrincipal``).
- ``permissions``: yes/no per permission name (``usePermission``); the real check stays
  on every route, this only drives what the UI offers.
- ``jobs/{id}``: one job's state (``useJob``) for the principal who queued it or anyone
  holding ``<module>:jobs``; others get the same 404 as a missing job.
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
from skyloft.core.jobs import JobError, principal_id
from skyloft.core.settings import INSTANCE, module_scope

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
        "instance": request.app.state.skyloft.settings_registry.get(INSTANCE)["name"],
        "principal": _describe(principal),
        "tabs": [_for(tab, rank) for tab in request.app.state.skyloft.registry.tabs()],
    }


def _for(tab: dict[str, object], rank: int) -> dict[str, object]:
    allowed = rank >= ROLE_RANK[Role(tab["audience"])]
    # A tab above the role stays listed (shown disabled) but without its bundle URL.
    return {**tab, "allowed": allowed, "entry": tab["entry"] if allowed else None}


@router.get("/badges")
def badges(request: Request) -> dict[str, object]:
    principal = _principal(request)
    runtime = request.app.state.skyloft
    return {"badges": runtime.badges.visible(principal, runtime.registry)}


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


JOB_FIELDS = (
    "id", "module", "kind", "state", "attempts", "max_attempts", "progress",
    "progress_message", "last_error", "run_after", "created_at", "finished_at",
)  # fmt: skip


@router.get("/jobs/{job_id}")
def job(request: Request, job_id: str) -> dict[str, object]:
    principal = _principal(request)
    runtime = request.app.state.skyloft
    missing = ApiError(404, "not_found", f"no job '{job_id}'")
    try:
        row = runtime.jobs.get(job_id)
    except JobError:
        raise missing from None
    mine = principal_id(row.get("principal")) == principal.id
    if not mine and not runtime.authz.check(principal, f"{row['module']}:jobs"):
        raise missing
    return {**{key: row.get(key) for key in JOB_FIELDS}, "result": row["result"]}
