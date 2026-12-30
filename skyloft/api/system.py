"""Core API: what the core knows about itself and the installed modules."""

from __future__ import annotations

import threading
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from skyloft import MODULE_API, SDK_VERSION, __version__
from skyloft.core.authz import permission
from skyloft.core.errors import ApiError, SkyloftError
from skyloft.core.manifest import KEBAB

router = APIRouter(tags=["system"])


@router.get("/modules")
def list_modules(request: Request) -> dict[str, object]:
    runtime = request.app.state.skyloft
    return {
        "modules": [
            {**module.to_dict(), "background": runtime.background.describe(module.module_id)}
            for module in runtime.registry.all()
        ],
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
        "restart_required": request.app.state.skyloft.restart_required,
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


class UpdateRequest(BaseModel):
    version: str | None = None
    trust: Literal["official", "community"] = "official"


def _installer(request: Request):
    from skyloft.core.artifacts import Keyring, RegistryClient
    from skyloft.core.install import Installer

    settings = request.app.state.skyloft.settings
    return Installer(
        modules_root=settings.modules_root,
        state_root=settings.state_root,
        lock_path=settings.lock_path,
        keyring=Keyring.load(settings.trust_path),
        registry=RegistryClient(settings.registry_url, settings.cache_root / "registry"),
    )


# Two changes at once would race on the lock file. The restart waits for both: the server
# finishes the requests it is answering before it stops.
_changing = threading.Lock()


def _lifecycle(request: Request, action, what: str) -> dict[str, object]:
    from skyloft.core.errors import ApiError, SkyloftError
    from skyloft.core.restart import request_restart

    try:
        with _changing:
            report = action(_installer(request))
    except SkyloftError as exc:
        message, _, hint = str(exc).partition("\n  hint: ")
        raise ApiError(409, "lifecycle_failed", message, hint=hint or None) from None
    restart = request_restart(request.app.state.skyloft, f"{what} {report.module} {report.version}")
    return {"module": report.module, "version": report.version, "steps": report.steps,
            "restart": restart}  # fmt: skip


# The health gate is inside the transaction: nothing is swapped unless the new code
# imported and passed its healthcheck. No shell command is ever reachable from here.
@router.post("/modules/{module_id}/update")
@permission("core:modules.update")
def update_module(request: Request, module_id: str, body: UpdateRequest) -> dict[str, object]:
    allow = frozenset({"official"} if body.trust == "official" else {"official", "community"})
    return _lifecycle(
        request,
        lambda inst: inst.update(module_id, version=body.version, allow=allow),
        "updated",
    )


def _known_id(module_id: str) -> str:
    # The installer also takes file paths; from the browser, only a registry id.
    if not KEBAB.fullmatch(module_id):
        raise ApiError(422, "invalid_module", f"'{module_id[:80]}' is not a module id")
    return module_id


@router.get("/registry")
@permission("core:modules.install")
def list_registry(request: Request) -> dict[str, object]:
    """What is installed and what the registry offers this core, in one list."""
    from packaging.version import Version

    runtime = request.app.state.skyloft
    installer = _installer(request)
    problem = None
    try:
        catalog = installer.registry.catalog()
    except (SkyloftError, OSError) as exc:  # what is installed can still be managed
        catalog, problem = [], str(exc).partition("\n  hint: ")[0]
    installed = {m.module_id: m for m in runtime.registry.all()}
    offered = {item["id"] for item in catalog}
    provided = installer.installed_provides()
    levels = {kid: level for kid, (_, level, _name) in installer.keyring.keys.items()}
    modules = []
    for item in catalog:
        current = installed[item["id"]].version if item["id"] in installed else None
        modules.append(
            {
                **{key: item[key] for key in ("id", "name", "description", "version", "signer")},
                "installed": current,
                "update": bool(current) and Version(item["version"]) > Version(current),
                # None: unsigned, by a key this server does not know, or the index is silent.
                "trust": levels.get(item["signer"]),
                # A contract nothing installed provides → the modules that would.
                "needs": {
                    contract: [m["id"] for m in catalog if contract in m["provides"]]
                    for contract in item["requires"]
                    if contract not in provided
                },
                # Only one module may do a job: the installed ones to remove first.
                "conflicts": sorted(
                    {provided[c][0] for c in item["provides"] if c in provided} - {item["id"]}
                ),
            }
        )
    for module_id, module in installed.items():
        if module_id not in offered:
            about = module.manifest.module if module.manifest else None
            modules.append(
                {
                    "id": module_id,
                    "name": about.name if about else module_id,
                    "description": about.description if about else "",
                    "version": None,
                    "signer": None,
                    "installed": module.version or "?",
                    "update": False,
                    "trust": None,
                    "needs": {},
                    "conflicts": [],
                }
            )
    for item in modules:
        module = installed.get(item["id"])
        item["health"] = module.health if module else None
        item["previous"] = module is not None and installer.has_previous(item["id"])
    return {
        "url": installer.registry.url,
        "problem": problem,
        "restart_required": runtime.restart_required,
        "modules": sorted(modules, key=lambda m: m["id"]),
    }


@router.post("/modules/{module_id}/install", status_code=201)
@permission("core:modules.install")
def install_module(request: Request, module_id: str, body: UpdateRequest) -> dict[str, object]:
    """Install from the registry. Trusting a new key stays on the server (`trust add`)."""
    _known_id(module_id)
    allow = frozenset({"official"} if body.trust == "official" else {"official", "community"})
    return _lifecycle(
        request,
        lambda inst: inst.install(module_id, version=body.version, allow=allow, signed=True),
        "installed",
    )


@router.delete("/modules/{module_id}")
@permission("core:modules.install")
def uninstall_module(request: Request, module_id: str) -> dict[str, object]:
    """Remove the code; the data stays. Deleting it too stays on the server (`--purge`)."""
    from skyloft.core.install import uninstall
    from skyloft.core.restart import request_restart

    _known_id(module_id)
    settings = request.app.state.skyloft.settings
    try:
        with _changing:
            report = uninstall(
                module_id,
                modules_root=settings.modules_root,
                state_root=settings.state_root,
                lock_path=settings.lock_path,
                cache_root=settings.cache_root,
            )
    except SkyloftError as exc:
        message, _, hint = str(exc).partition("\n  hint: ")
        raise ApiError(409, "lifecycle_failed", message, hint=hint or None) from None
    restart = request_restart(request.app.state.skyloft, f"removed {module_id}")
    return {"module": module_id, "kept_bytes": report.kept_bytes, "restart": restart}


@router.post("/modules/{module_id}/rollback")
@permission("core:modules.update")
def rollback_module(request: Request, module_id: str) -> dict[str, object]:
    return _lifecycle(request, lambda inst: inst.rollback(module_id), "rolled back")


class InstanceUpdate(BaseModel):
    version: str


# The browser only leaves a request file; the host's updater (a systemd path unit that
# `skyloft start` writes) runs the transaction. Nothing here can run a command.
@router.get("/update")
@permission("core:instance.update")
def instance_update_status(request: Request) -> dict[str, object]:
    from skyloft.deploy import deployment_state, update_status

    runtime = request.app.state.skyloft
    home = runtime.settings.home
    state = deployment_state(home)
    if state is not None and runtime.modules_changed():
        state.changes.append("modules: changed since the core started")
    return {
        "current": __version__,
        "deployed": state is not None,
        "deployment": state.to_dict() if state is not None else None,
        **update_status(home),
    }


@router.post("/update", status_code=202)
@permission("core:instance.update")
def instance_update(request: Request, body: InstanceUpdate) -> dict[str, object]:
    from skyloft.core.current import principal_var
    from skyloft.deploy import DeployError, request_update

    principal = principal_var.get()
    try:
        return request_update(
            request.app.state.skyloft.settings.home, body.version.strip(),
            principal.id if principal else "unknown", __version__,
        )  # fmt: skip
    except DeployError as exc:
        message, _, hint = str(exc).partition("\n  hint: ")
        status = 422 if "version:" in message else 409
        raise ApiError(status, "update_refused", message, hint=hint or None) from None


@router.get("/metrics", include_in_schema=False)
def metrics(request: Request) -> Response:
    """Prometheus text, only when ``SKYLOFT_METRICS=true``; 404 otherwise."""
    runtime = request.app.state.skyloft
    if runtime.metrics is None:
        raise ApiError(404, "not_found", "metrics are off", hint="set SKYLOFT_METRICS=true")
    return Response(runtime.metrics.render(runtime), media_type="text/plain; version=0.0.4")


@router.get("/services")
def list_services(request: Request) -> dict[str, object]:
    """Machines and service bindings from machines.toml; orphans are listed, not hidden."""
    services = request.app.state.skyloft.services
    try:
        machines = services.machines()
        bindings = services.bindings()
    except SkyloftError as exc:
        raise ApiError(
            422, "invalid_config", str(exc).splitlines()[0], hint="fix machines.toml"
        ) from None
    return {
        "machines": [
            {
                "id": m.id,
                "label": m.label,
                "capabilities": m.capabilities,
                "addresses": [{"kind": a.kind, "value": a.value} for a in m.addresses],
            }
            for m in machines.values()
        ],
        "bindings": bindings,
    }
