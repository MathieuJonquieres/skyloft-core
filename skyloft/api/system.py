"""Core API: what the core knows about itself and the installed modules."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from skyloft import MODULE_API, SDK_VERSION, __version__

router = APIRouter(tags=["system"])


@router.get("/modules")
def list_modules(request: Request) -> dict[str, object]:
    runtime = request.app.state.skyloft
    return {
        "modules": [module.to_dict() for module in runtime.registry.all()],
        "tabs": runtime.registry.tabs(),
        "contracts": runtime.contracts.available(),
    }


@router.get("/info")
def info(request: Request) -> dict[str, object]:
    settings = request.app.state.skyloft.settings
    return {
        "version": __version__,
        "sdk_version": SDK_VERSION,
        "module_api": MODULE_API,
        "home": str(settings.home),
        "modules_root": str(settings.modules_root),
        "state_root": str(settings.state_root),
        "dev": settings.dev,
    }


@router.get("/jobs")
def list_jobs(
    request: Request, module: str | None = None, state: str | None = None, limit: int = 100
) -> dict[str, object]:
    queue = request.app.state.skyloft.jobs
    return {"jobs": queue.list(module=module, state=state, limit=min(max(limit, 1), 500))}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str) -> dict[str, object]:
    from skyloft.core.jobs import JobError

    try:
        return request.app.state.skyloft.jobs.cancel(job_id)
    except JobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/schedules")
def list_schedules(request: Request, module: str | None = None) -> dict[str, object]:
    return {"schedules": request.app.state.skyloft.scheduler.list(module)}


@router.get("/settings")
def list_settings(request: Request) -> dict[str, object]:
    registry = request.app.state.skyloft.settings_registry
    return {"scopes": [registry.describe(scope) for scope in registry.scopes()]}


@router.get("/settings/{scope}")
def get_settings(request: Request, scope: str) -> dict[str, object]:
    from skyloft.core.settings import SettingsError

    try:
        return request.app.state.skyloft.settings_registry.describe(scope)
    except SettingsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.put("/settings/{scope}")
def put_settings(request: Request, scope: str, values: dict[str, object]) -> dict[str, object]:
    from skyloft.core.settings import SettingsError

    registry = request.app.state.skyloft.settings_registry
    try:
        registry.schema(scope)
    except SettingsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    try:
        registry.set(scope, values)
    except SettingsError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_setting",
                "field": exc.field,
                "message": exc.message,
                "hint": exc.hint,
            },
        ) from None
    return registry.describe(scope)


@router.get("/audit")
def query_audit(
    request: Request,
    principal: str | None = None,
    module: str | None = None,
    action: str | None = None,
    outcome: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> dict[str, object]:
    rows = request.app.state.skyloft.audit.query(
        principal=principal, module=module, action=action, outcome=outcome,
        since=since, until=until, limit=min(max(limit, 1), 1000),
    )  # fmt: skip
    return {"entries": rows}


@router.get("/audit/export")
def export_audit(
    request: Request, since: str | None = None, until: str | None = None
) -> JSONResponse:
    rows = request.app.state.skyloft.audit.query(since=since, until=until, limit=1_000_000)
    rows.reverse()  # oldest first in an export
    return JSONResponse(
        rows, headers={"Content-Disposition": 'attachment; filename="skyloft-audit.json"'}
    )
