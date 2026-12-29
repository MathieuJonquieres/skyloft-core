"""Module discovery, manifest validation, dynamic import and mounting.

Two rules drive this file:

* a broken module never prevents the core from booting;
* every failure carries a message an author can act on.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import ModuleType

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import Response

from skyloft.core.authz import ROLE_RANK, Authorizer, PrincipalResolver, Role
from skyloft.core.background import BackgroundTasks
from skyloft.core.badges import Badges
from skyloft.core.context import ModuleContext
from skyloft.core.contracts import ContractRegistry
from skyloft.core.db import migrate_module, module_state_dir
from skyloft.core.errors import ApiError, ContractUnavailable, ManifestError, SkyloftError
from skyloft.core.events import EventBus
from skyloft.core.guard import SocketRegistry, make_guard, make_public_guard
from skyloft.core.jobs import JobQueue
from skyloft.core.lockfile import LockError, Lockfile, module_drift
from skyloft.core.manifest import ModuleManifest, load_manifest
from skyloft.core.notifications import CoreNotifications
from skyloft.core.proxy import ContainerProxy, proxy_router, upstream_url
from skyloft.core.ratelimit import RateLimiter
from skyloft.core.registry import LoadedModule, ModuleRegistry, ModuleState
from skyloft.core.scheduler import ScheduleDef, Scheduler
from skyloft.core.secrets import SecretStore
from skyloft.core.settings import SettingsError, SettingsRegistry
from skyloft.core.settings import module_scope as settings_scope
from skyloft.core.storage import Storage
from skyloft.core.uploads import Uploads
from skyloft.core.webhooks import ReplayCache

log = logging.getLogger(__name__)


class ModuleLoader:
    def __init__(
        self,
        *,
        modules_root: Path,
        state_root: Path,
        contracts: ContractRegistry,
        authz: Authorizer,
        resolver: PrincipalResolver,
        registry: ModuleRegistry | None = None,
        secrets: SecretStore | None = None,
        jobs: JobQueue | None = None,
        scheduler: Scheduler | None = None,
        events: EventBus | None = None,
        sockets: SocketRegistry | None = None,
        storage: Storage | None = None,
        settings: SettingsRegistry | None = None,
        uploads: Uploads | None = None,
        public_limiter: RateLimiter | None = None,
        principal_limiter: RateLimiter | None = None,
        replay: ReplayCache | None = None,
        lock_path: Path | None = None,
        notifications: CoreNotifications | None = None,
        container_upstreams: dict[str, str] | None = None,
        badges: Badges | None = None,
        background: BackgroundTasks | None = None,
        cache_root: Path | None = None,
    ) -> None:
        self.modules_root = modules_root
        self.state_root = state_root
        self.contracts = contracts
        self.authz = authz
        self.resolver = resolver
        self.registry = registry or ModuleRegistry()
        self.secrets = secrets
        self.jobs = jobs
        self.scheduler = scheduler
        self.events = events
        self.sockets = sockets
        self.storage = storage
        self.settings = settings
        self.uploads = uploads
        self.public_limiter = public_limiter or RateLimiter(30)
        self.principal_limiter = principal_limiter
        self.replay = replay
        self.lock_path = lock_path
        self.notifications = notifications
        self.badges = badges
        self.background = background
        self.cache_root = cache_root or state_root / "cache"
        self.container_upstreams = container_upstreams or {}
        self.proxies: dict[str, ContainerProxy] = {}  # container modules, by id

    # -- discovery -------------------------------------------------------

    def discover(self) -> list[Path]:
        if not self.modules_root.is_dir():
            return []
        return sorted(
            path
            for path in self.modules_root.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (path / "module.toml").is_file()
        )

    def _lock(self) -> Lockfile | None:
        """The lock to check against, or None (no lock yet: a dev tree, nothing to compare)."""
        if self.lock_path is None or not self.lock_path.exists():
            return None
        try:
            return Lockfile.load(self.lock_path)
        except LockError as exc:
            log.error("lockfile refused, modules are not checked against it:\n%s", exc)
            return None

    def load_all(self, app: FastAPI) -> ModuleRegistry:
        pending: list[tuple[Path, ModuleManifest, list[str]]] = []
        lock = self._lock()

        for path in self.discover():
            module = path.name
            try:
                manifest, warnings = load_manifest(path / "module.toml")
            except ManifestError as exc:
                self.registry.add(
                    LoadedModule(
                        module_id=module,
                        path=path,
                        state=ModuleState.FAILED,
                        error=str(exc),
                    )
                )
                log.error("module '%s' rejected:\n%s", module, exc)
                continue

            if manifest.id != module:
                self.registry.add(
                    LoadedModule(
                        module_id=module,
                        path=path,
                        manifest=manifest,
                        state=ModuleState.FAILED,
                        error=(
                            f"{path / 'module.toml'}: module.id: '{manifest.id}' does not match "
                            f"the directory name '{module}'"
                        ),
                    )
                )
                continue

            if lock is not None:
                # Boot keeps serving a drifted module, loudly: `skyloft lock --check` gates CI.
                warnings = [
                    *warnings,
                    *(str(d) for d in module_drift(module, path, lock.modules.get(module))),
                ]
            pending.append((path, manifest, warnings))

        # Fresh code on every boot (see forget_module_code).
        for _, manifest, _ in pending:
            forget_module_code(manifest.id)

        # Providers must register before consumers: load in rounds, then let the rest fail
        # with an error naming the contract that is missing.
        provided = set(self.contracts.available())
        remaining = pending
        while remaining:
            ready = [item for item in remaining if set(item[1].requires.contracts) <= provided]
            if not ready:
                break
            ready_paths = {item[0] for item in ready}
            for path, manifest, warnings in ready:
                provided.update(manifest.provides.contracts)
                self._load_one(app, path, manifest, warnings)
            remaining = [item for item in remaining if item[0] not in ready_paths]

        for path, manifest, warnings in remaining:
            missing = sorted(set(manifest.requires.contracts) - provided)
            self.registry.add(
                LoadedModule(
                    module_id=manifest.id,
                    path=path,
                    manifest=manifest,
                    state=ModuleState.FAILED,
                    warnings=warnings,
                    error="\n".join(
                        str(ContractUnavailable(contract, manifest.id)) for contract in missing
                    ),
                )
            )
            log.error("module '%s' not loaded: missing %s", manifest.id, missing)

        for module in self.registry.all():
            for warning in module.warnings:
                log.warning("module '%s': %s", module.module_id, warning)
        return self.registry

    # -- one module ------------------------------------------------------

    def _load_one(
        self,
        app: FastAPI,
        path: Path,
        manifest: ModuleManifest,
        warnings: list[str],
    ) -> None:
        module_id = manifest.id

        if manifest.is_container:
            self._load_container(app, path, manifest, warnings)
            return

        try:
            for contract in manifest.requires.contracts:
                # Present *and* in the accepted version range, or the module fails here.
                self.contracts.check(
                    contract, manifest.requires.versions.get(contract), required_by=module_id
                )

            target = self._import_target(module_id, path, manifest.entry.backend)
            self._run_health(module_id, path, manifest)

            ctx = ModuleContext(
                module_id=module_id,
                manifest=manifest,
                contracts=self.contracts,
                authz=self.authz,
                state_dir=module_state_dir(self.state_root, module_id),
                logger=logging.getLogger(f"skyloft.modules.{module_id}"),
                secrets=self.secrets,
                jobs=self.jobs,
                scheduler=self.scheduler,
                events=self.events,
                store=self.storage,
                settings_registry=self.settings,
                upload_store=self.uploads,
                replay=self.replay,
                notifications=self.notifications,
                badges=self.badges,
                background_tasks=self.background,
                cache_root=self.cache_root,
            )
            ctx.state_dir.mkdir(parents=True, exist_ok=True)
            # Schema before code: register() may query its own tables.
            applied = migrate_module(module_id, path, ctx.db_path)
            if applied:
                log.info("module '%s' database migrated to %04d", module_id, applied[-1])
            if manifest.settings is not None and self.settings is not None:
                self._register_settings(module_id, path, manifest)

            self._mount_ui(app, module_id, path, manifest)
            router = self._call_register(target, ctx)
            if router is not None:
                router = self._mount_public(app, module_id, router, manifest)
                guard = make_guard(
                    module_id=module_id,
                    authz=self.authz,
                    resolver=self.resolver,
                    sockets=self.sockets,
                    limiter=self.principal_limiter,
                )
                app.include_router(
                    router,
                    prefix=f"/api/m/{module_id}",
                    dependencies=[Depends(guard)],
                    tags=[f"module:{module_id}"],
                )

            provider = None
            for contract in manifest.provides.contracts:
                if provider is None:  # one instance serves every contract of the module
                    provider = _instantiate(
                        self._provider_object(module_id, path, manifest), contract
                    )
                self.contracts.provide(
                    contract,
                    provider,
                    source=module_id,
                    version=manifest.provides.versions.get(contract),
                )

            if self.scheduler is not None:
                self.scheduler.sync_manifest(
                    module_id,
                    [
                        ScheduleDef(
                            module_id,
                            s.id,
                            s.job,
                            "cron" if s.cron else "interval",
                            s.cron or str(s.every),
                            s.tz,
                            s.payload,
                        )
                        for s in manifest.schedules
                    ],
                )

            if manifest.access:
                self.authz.grant(manifest.access)

            self.registry.add(
                LoadedModule(
                    module_id=module_id,
                    path=path,
                    manifest=manifest,
                    state=ModuleState.OK,
                    warnings=warnings,
                )
            )
            log.info("module '%s' v%s loaded", module_id, manifest.version)

        except SkyloftError as exc:
            self.registry.add(
                LoadedModule(
                    module_id=module_id,
                    path=path,
                    manifest=manifest,
                    state=ModuleState.FAILED,
                    warnings=warnings,
                    error=str(exc),
                )
            )
            log.error("module '%s' failed:\n%s", module_id, exc)
            self._forget_background(module_id)

        except Exception as exc:
            self.registry.add(
                LoadedModule(
                    module_id=module_id,
                    path=path,
                    manifest=manifest,
                    state=ModuleState.FAILED,
                    warnings=warnings,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            log.exception("module '%s' crashed during load", module_id)
            self._forget_background(module_id)

    def _forget_background(self, module_id: str) -> None:
        if self.background is not None:
            self.background.forget(module_id)

    def _load_container(
        self, app: FastAPI, path: Path, manifest: ModuleManifest, warnings: list[str]
    ) -> None:
        """Mount a container module: its UI from modules/<id>, its API through the proxy.

        The container runs on its own (``skyloft start``, ``skyloft module start``); the
        core neither starts nor waits for it, so it may come up after the core.
        """
        module_id = manifest.id
        try:
            for contract in manifest.requires.contracts:
                self.contracts.check(
                    contract, manifest.requires.versions.get(contract), required_by=module_id
                )
            base = upstream_url(module_id, manifest.entry.upstream or "", self.container_upstreams)
            proxy = ContainerProxy(module_id, base, self.registry.note_error)
            self.proxies[module_id] = proxy
            module_state_dir(self.state_root, module_id).mkdir(parents=True, exist_ok=True)
            self._mount_ui(app, module_id, path, manifest)
            guard = make_guard(
                module_id=module_id,
                authz=self.authz,
                resolver=self.resolver,
                sockets=self.sockets,
                limiter=self.principal_limiter,
            )
            app.include_router(
                proxy_router(proxy),
                prefix=f"/api/m/{module_id}",
                dependencies=[Depends(guard)],
                tags=[f"module:{module_id}"],
            )
            if manifest.access:
                self.authz.grant(manifest.access)
            self.registry.add(
                LoadedModule(module_id, path, manifest, ModuleState.OK, warnings=warnings)
            )
            log.info("container module '%s' v%s proxied to %s", module_id, manifest.version, base)
        except SkyloftError as exc:
            self.registry.add(
                LoadedModule(module_id, path, manifest, ModuleState.FAILED, str(exc), warnings)
            )
            log.error("module '%s' failed:\n%s", module_id, exc)

    def _provider_object(self, module_id: str, path: Path, manifest: ModuleManifest) -> object:
        if not manifest.entry.provider:
            raise SkyloftError(
                f"{path / 'module.toml'}: entry.provider: required when [provides].contracts "
                f"is not empty\n"
                f'  hint: entry.provider = "backend.main:provider"'
            )
        return self._import_target(module_id, path, manifest.entry.provider)

    def _run_health(self, module_id: str, path: Path, manifest: ModuleManifest) -> None:
        if not manifest.entry.health:
            return
        health = self._import_target(module_id, path, manifest.entry.health)
        if not callable(health):
            raise SkyloftError(
                f"entry.health '{manifest.entry.health}' does not reference a callable"
            )
        health()

    def _mount_ui(self, app: FastAPI, module_id: str, path: Path, manifest: ModuleManifest) -> None:
        """Serve the built bundle under the module namespace, hashed files cached forever.

        Only a principal who may open at least one of the module's tabs receives it: a
        guest never downloads the code of a member tab. Anyone else gets the same 404 as
        a missing file. Data stays behind the module's guard either way.
        """
        from skyloft.shell import serve_asset

        entry = manifest.ui.entry
        root = (path / entry).parent if entry else path / "ui" / "dist"
        if not root.is_dir():
            return
        resolver = self.resolver

        audiences = [tab.audience for tab in manifest.ui.tabs] or ["member"]
        floor = min(ROLE_RANK[Role(audience)] for audience in audiences)

        def principal(request: Request) -> None:
            who = resolver(request)
            request.state.principal = who
            if ROLE_RANK[who.role] < floor:
                raise ApiError(404, "not_found", "no such asset")

        ui = APIRouter()

        @ui.get("/ui/{asset:path}", include_in_schema=False)
        def module_asset(asset: str) -> Response:
            return serve_asset(root, asset)

        app.include_router(ui, prefix=f"/api/m/{module_id}", dependencies=[Depends(principal)])

    def _mount_public(
        self, app: FastAPI, module_id: str, router: APIRouter, manifest: ModuleManifest
    ) -> APIRouter:
        """Split out the routes listed in ``[public] paths``; return the guarded rest."""
        declared = set(manifest.public.paths)
        if not declared:
            return router
        public, guarded = APIRouter(), APIRouter()
        for route in router.routes:
            (public if getattr(route, "path", None) in declared else guarded).routes.append(route)
        found = {route.path for route in public.routes}
        missing = sorted(declared - found)
        if missing:
            raise ManifestError(
                f"modules/{module_id}/module.toml",
                "public.paths",
                f"{missing} declared public but no route has that path",
                "use the exact route pattern, e.g. /share/{token}",
            )
        app.include_router(
            public,
            prefix=f"/api/m/{module_id}",
            dependencies=[
                Depends(make_public_guard(module_id=module_id, limiter=self.public_limiter))
            ],
            tags=[f"module:{module_id}", "public"],
        )
        log.info("module '%s': %d public route(s)", module_id, len(found))
        return guarded

    def _register_settings(self, module_id: str, path: Path, manifest: ModuleManifest) -> None:
        assert manifest.settings is not None and self.settings is not None
        file = path / manifest.settings.file
        origin = f"modules/{module_id}/{manifest.settings.file}"
        try:
            schema = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SettingsError(
                origin, "file", "not found", "create it or remove [settings]"
            ) from None
        except json.JSONDecodeError as exc:
            raise SettingsError(origin, f"line {exc.lineno}", f"invalid JSON: {exc.msg}") from None
        self.settings.register(
            settings_scope(module_id),
            schema,
            origin=origin,
            secret_patterns=manifest.permissions.secrets,
        )

    def _call_register(self, target: object, ctx: ModuleContext) -> object | None:
        if not callable(target):
            raise SkyloftError(
                "entry.backend must reference the callable register(ctx); "
                f"got {type(target)!r}\n"
                '  hint: entry.backend = "backend.main:register"'
            )
        return target(ctx)

    # -- dynamic import --------------------------------------------------

    def _import_target(self, module_id: str, path: Path, dotted: str | None) -> object:
        if not dotted or ":" not in dotted:
            raise SkyloftError(f"invalid entry reference {dotted!r}: expected 'backend.main:name'")
        relative, _, attrs = dotted.partition(":")
        backend_dir = path / "backend"
        if not (backend_dir / "__init__.py").is_file():
            raise SkyloftError(
                f"{backend_dir}: backend/__init__.py is required\n"
                f"  hint: the module backend must be a package so relative imports work"
            )

        venv = path / ".venv"
        if venv.is_dir():
            # The module's own dependencies (installed by the install transaction). Appended,
            # so a module can never shadow a library the core itself imports.
            from skyloft.core.install import site_packages

            libs = str(site_packages(venv))
            if libs not in sys.path:
                sys.path.append(libs)
        package = _import_module_package(module_id, path)
        obj: object = package
        full = package.__name__
        for part in relative.split("."):
            full = f"{full}.{part}"
            obj = importlib.import_module(full)

        for attr in attrs.split("."):
            if not hasattr(obj, attr):
                raise SkyloftError(
                    f"{path / 'module.toml'}: entry reference '{dotted}' does not resolve "
                    f"(missing attribute '{attr}')"
                )
            obj = getattr(obj, attr)
        return obj


def _instantiate(provider: object, contract: str) -> object:
    """``entry.provider`` may name an instance or a factory: call a factory once.

    A provider object that already implements the contract's Protocol is used as is.
    """
    from skyloft.contracts import CONTRACTS

    if isinstance(provider, type):
        return provider()  # a class has the Protocol's attributes too: instantiate it
    spec = CONTRACTS.get(contract)
    if spec is not None and isinstance(provider, spec.protocol):
        return provider
    return provider() if callable(provider) else provider


def _package_name(module_id: str) -> str:
    return f"skyloft_mod_{module_id.replace('-', '_')}"


def forget_module_code(module_id: str) -> None:
    """Drop a module's imported code, so the next import reads its files again.

    Called once per module at every boot: a process that builds a second app (an in-place
    restart, the tests) must never run what an earlier boot imported.
    """
    name = _package_name(module_id)
    for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
        del sys.modules[key]
    importlib.invalidate_caches()


def _import_module_package(module_id: str, module_dir: Path) -> ModuleType:
    """Expose the module directory as a package so ``backend.main`` resolves normally.

    The package name is derived from the module id, so two modules can never collide in
    ``sys.modules`` even when both have a ``backend`` package.
    """
    name = _package_name(module_id)
    cached = sys.modules.get(name)
    if cached is not None:
        if list(getattr(cached, "__path__", [])) == [str(module_dir)]:
            return cached
        # Same id, other directory (reinstalled elsewhere): never run the stale code.
        forget_module_code(module_id)

    package = ModuleType(name)
    package.__path__ = [str(module_dir)]
    package.__package__ = name
    sys.modules[name] = package
    return package
