"""Core API: what the core knows about itself and the installed modules."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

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


def _lifecycle(request: Request, action, what: str) -> dict[str, object]:
    from skyloft.core.errors import SkyloftError
    from skyloft.core.restart import changing, request_restart

    try:
        with changing:
            report = action(_installer(request))
    except SkyloftError as exc:
        raise _refused(exc) from None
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


def _brief(offer) -> dict[str, object]:
    return {
        "id": offer.id,
        "name": offer.name,
        "description": offer.description,
        "version": offer.version,
        "installed": offer.installed,
        # None: unsigned, by a key this server does not know, or the index is silent.
        "trust": offer.trust,
        "signer": offer.signer,
    }


def _summary(runtime, installer, offer, plan) -> dict[str, object]:
    from packaging.version import Version

    from skyloft.core.install import UNREADABLE

    loaded = runtime.registry.get(offer.id)
    return {
        **_brief(offer),
        "update": bool(offer.version and offer.installed)
        and offer.installed != UNREADABLE
        and Version(offer.version) > Version(offer.installed),
        "health": loaded.health if loaded and offer.installed else None,
        "previous": bool(offer.installed) and installer.has_previous(offer.id),
        "also": [m for m in plan.install if m != offer.id],  # what installing it brings
        "problems": plan.problems,
    }


@router.get("/registry")
@permission("core:modules.install")
def list_registry(request: Request) -> dict[str, object]:
    """What is installed and what the registry offers this core, in one list."""
    from skyloft.core.shelf import plan

    runtime = request.app.state.skyloft
    installer = _installer(request)
    offers, problem = installer.offers()
    provided = installer.installed_provides()
    return {
        "url": installer.registry.url,
        "problem": problem,
        "restart_required": runtime.restart_required,
        "modules": [
            _summary(runtime, installer, offers[m], plan([m], offers, provided))
            for m in sorted(offers)
        ],
    }


@router.get("/registry/{module_id}")
@permission("core:modules.install")
def show_module(request: Request, module_id: str) -> dict[str, object]:
    """One module: its README, what it requires and what requires it."""
    from skyloft.core.shelf import plan

    _known_id(module_id)
    installer = _installer(request)
    offers, _ = installer.offers()
    offer = offers.get(module_id)
    if offer is None:
        raise ApiError(404, "unknown_module", f"no module '{module_id}' here or in the registry")
    found = plan([module_id], offers, installer.installed_provides())
    here = [m for m in found.needed_by if offers[m].installed]
    return {
        **_summary(request.app.state.skyloft, installer, offer, found),
        "license": offer.license,
        "homepage": offer.homepage,
        "size": offer.size,
        "permissions": offer.permissions,
        "readme": installer.readme(module_id),
        # Direct and indirect.
        "requires": [
            {**_brief(offers[m]), "required_by": [offers[by].name for by in found.needed_by[m]],
             "direct": module_id in found.needed_by[m]}
            for m in [*here, *(m for m in found.install if m in found.needed_by)]
        ],
        "required_by": [
            _brief(o) for o in offers.values()
            if o.installed and o.id != module_id and set(o.requires) & set(offer.provides)
        ],
    }  # fmt: skip


Ids = Annotated[list[str], Query(min_length=1, max_length=200)]


def _refused(exc: SkyloftError) -> ApiError:
    message, _, hint = str(exc).partition("\n  hint: ")
    return ApiError(409, "lifecycle_failed", message, hint=hint or None)


# Two steps: the plan says everything that would change, then the change is asked for with
# that same list. A registry that moved in between never adds a module nobody saw.
@router.get("/modules/install")
@permission("core:modules.install")
def plan_install(
    request: Request, module: Ids, prefer: Annotated[list[str] | None, Query()] = None
) -> dict[str, object]:
    """What installing these modules brings, each once, in order.

    ``prefer`` answers ``choices``: which module does a job that several could do.
    """
    try:
        order = _installer(request).order([_known_id(m) for m in module], prefer=prefer or ())
    except SkyloftError as exc:
        raise _refused(exc) from None
    offers, found = order.offers, order.plan
    return {
        "already": [_brief(offers[m]) for m in order.there],
        "modules": [
            {**_brief(offers[m]), "asked": m in order.wanted,
             "required_by": [offers[by].name for by in found.needed_by.get(m, [])]}
            for m in found.install
        ],
        "choices": [
            {"contract": contract, "modules": [_brief(offers[m]) for m in options],
             "chosen": next((m for m in found.install if m in options), None)}
            for contract, options in found.choices.items()
        ],
        "problems": found.problems,
    }  # fmt: skip


class InstallRequest(BaseModel):
    modules: list[str] = Field(min_length=1, max_length=200)  # the whole list, as planned
    trust: Literal["official", "community"] = "official"


@router.post("/modules/install", status_code=201)
@permission("core:modules.install")
def install_modules(request: Request, body: InstallRequest) -> dict[str, object]:
    """Install from the registry: all of the list, or nothing.

    Trusting a new key stays on the server (`skyloft trust add`)."""
    from skyloft.core.install import InstallError

    accepted = [_known_id(m) for m in body.modules]
    allow = frozenset({"official"} if body.trust == "official" else {"official", "community"})

    def action(installer):
        order = installer.order(accepted)
        extra = [order.offers[m].name for m in order.plan.install if m not in accepted]
        if extra and not order.plan.problems:
            raise InstallError(
                "validate", f"this also requires {', '.join(extra)}",
                "look at the list again, then accept it",
            )  # fmt: skip
        if not order.plan.install and not order.plan.problems:
            raise InstallError("validate", "already installed")
        return [r.module for r in installer.install_all(order, allow=allow, signed=True)]

    return _change(request, action, "installed")


def _change(request: Request, action, what: str) -> dict[str, object]:
    from skyloft.core.restart import changing, request_restart

    try:
        with changing:
            modules = action(_installer(request))
    except SkyloftError as exc:
        raise _refused(exc) from None
    restart = request_restart(request.app.state.skyloft, f"{what} {', '.join(modules)}")
    return {"modules": modules, "restart": restart}


@router.get("/modules/remove")
@permission("core:modules.install")
def plan_removal(request: Request, module: Ids) -> dict[str, object]:
    """These modules and the ones that cannot work without them, in the order to remove."""
    from skyloft.core.install import installed_offers
    from skyloft.core.shelf import removal

    asked = {_known_id(m) for m in module}
    offers = installed_offers(request.app.state.skyloft.settings.modules_root)
    return {"modules": [{**_brief(offers[m]), "asked": m in asked} for m in removal(asked, offers)]}


class RemoveRequest(BaseModel):
    modules: list[str] = Field(min_length=1, max_length=200)


@router.post("/modules/remove")
@permission("core:modules.install")
def remove_modules(request: Request, body: RemoveRequest) -> dict[str, object]:
    """Remove the code; the data stays. Deleting it too stays on the server (`--purge`)."""
    from skyloft.core.install import uninstall_all

    modules = [_known_id(m) for m in body.modules]
    settings = request.app.state.skyloft.settings

    def action(_installer):
        reports = uninstall_all(
            modules,
            modules_root=settings.modules_root,
            state_root=settings.state_root,
            lock_path=settings.lock_path,
            cache_root=settings.cache_root,
        )
        return [report.module for report in reports]

    return _change(request, action, "removed")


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
