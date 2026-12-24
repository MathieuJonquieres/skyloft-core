"""Application factory: wires the core, then loads modules.

The factory is the only place that knows about both the core and the module loader, and
the only place a module gets mounted.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from fastapi import Depends, FastAPI

from skyloft import __version__
from skyloft.api.events import router as events_router
from skyloft.api.health import router as health_router
from skyloft.api.shell import router as shell_router
from skyloft.api.system import router as system_router
from skyloft.api.uploads import router as uploads_router
from skyloft.config import Settings
from skyloft.core.audit import AuditLog, audit_middleware
from skyloft.core.authz import (
    Authorizer,
    DefaultAuthorizer,
    PrincipalResolver,
    Role,
    trusted_resolver,
)
from skyloft.core.backup import last_snapshot, restore_test_due
from skyloft.core.contracts import ContractRegistry
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.edge import ProxyHeadersMiddleware, SecurityHeadersMiddleware
from skyloft.core.envelope import install as install_error_envelope
from skyloft.core.errors import SkyloftError
from skyloft.core.events import EventBus
from skyloft.core.guard import SocketRegistry, make_guard
from skyloft.core.jobs import JobQueue
from skyloft.core.loader import ModuleLoader
from skyloft.core.logs import configure_logging, request_id_middleware
from skyloft.core.metrics import Metrics
from skyloft.core.ratelimit import RateLimiter
from skyloft.core.registry import ModuleRegistry
from skyloft.core.scheduler import Scheduler
from skyloft.core.secrets import SecretStore
from skyloft.core.services import CoreServicesRegistry
from skyloft.core.settings import SettingsRegistry
from skyloft.core.storage import Storage
from skyloft.core.upgrade import snapshot_before_upgrade
from skyloft.core.uploads import BodyLimitMiddleware, Uploads
from skyloft.core.webhooks import ReplayCache
from skyloft.shell import mount_shell

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Runtime:
    settings: Settings
    db_path: Path
    secrets: SecretStore
    jobs: JobQueue
    scheduler: Scheduler
    events: EventBus
    sockets: SocketRegistry
    storage: Storage
    settings_registry: SettingsRegistry
    audit: AuditLog
    uploads: Uploads
    resolver: PrincipalResolver
    contracts: ContractRegistry
    authz: Authorizer
    registry: ModuleRegistry
    loader: ModuleLoader
    heartbeat_s: float = 15.0
    restart_required: str | None = None  # why the core must restart (module lifecycle)
    metrics: Metrics | None = None  # SKYLOFT_METRICS=true
    services: CoreServicesRegistry | None = None


def create_app(
    settings: Settings | None = None,
    *,
    principal_resolver: PrincipalResolver | None = None,
    authz: Authorizer | None = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format)

    # Before anything else: a core that cannot migrate its database must not start, and
    # one that is about to migrate an existing database archives it first.
    snapshot_before_upgrade(settings.state_root, settings.backup_root)
    applied = migrate_core(settings.state_root)
    if applied:
        log.info("core database migrated to version %04d", applied[-1])
    audit = AuditLog(core_db_path(settings.state_root))
    secrets = SecretStore.open(settings.state_root)
    secrets.audit = audit
    if last_snapshot(settings.state_root) and restore_test_due(settings.state_root):
        log.warning(
            "backup: no successful restore test in the last 30 days; "
            "a backup nobody restored is not a backup (skyloft backup verify --restore-test)"
        )
    for info in secrets.expiring():
        state = "expired" if info.expired() else "expires"
        log.warning("secret '%s' (%s) %s at %s", info.name, info.scope, state, info.expires_at)

    contracts = ContractRegistry()
    authorizer = authz or DefaultAuthorizer()
    resolver = principal_resolver or trusted_resolver
    # Lifecycle from the shell is for admins; the CLI on the host stays the operator's.
    with suppress(NotImplementedError):  # a custom authorizer decides on its own
        authorizer.grant({"core:modules.update": Role.ADMIN})
    registry = ModuleRegistry()
    services = CoreServicesRegistry(
        settings.machines_path,
        lambda: {m.module_id: m.manifest for m in registry.ok() if m.manifest is not None},
    )
    contracts.provide("services.registry", services, source="core")
    events = EventBus(authorizer)
    sockets = SocketRegistry()
    storage = Storage(core_db_path(settings.state_root))
    settings_registry = SettingsRegistry(core_db_path(settings.state_root))
    uploads = Uploads(
        core_db_path(settings.state_root),
        settings.state_root / "uploads",
        max_bytes=settings.upload_max_bytes,
        ttl=timedelta(hours=settings.upload_ttl_hours),
        quota_check=storage.check,
    )
    principal_limiter = RateLimiter(settings.principal_rate_per_minute)
    jobs = JobQueue(core_db_path(settings.state_root), events=events)
    scheduler = Scheduler(core_db_path(settings.state_root), jobs)
    loader = ModuleLoader(
        modules_root=settings.modules_root,
        state_root=settings.state_root,
        contracts=contracts,
        authz=authorizer,
        resolver=resolver,
        registry=registry,
        secrets=secrets,
        jobs=jobs,
        scheduler=scheduler,
        events=events,
        sockets=sockets,
        storage=storage,
        settings=settings_registry,
        uploads=uploads,
        public_limiter=RateLimiter(settings.public_rate_per_minute),
        principal_limiter=principal_limiter,
        replay=ReplayCache(core_db_path(settings.state_root)),
        lock_path=settings.lock_path,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        jobs.start()
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await jobs.stop()

    app = FastAPI(
        title="Skyloft",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.skyloft = Runtime(
        settings=settings,
        db_path=core_db_path(settings.state_root),
        secrets=secrets,
        jobs=jobs,
        scheduler=scheduler,
        events=events,
        sockets=sockets,
        storage=storage,
        settings_registry=settings_registry,
        audit=audit,
        uploads=uploads,
        resolver=resolver,
        contracts=contracts,
        authz=authorizer,
        registry=registry,
        loader=loader,
    )

    if settings.metrics:
        app.state.skyloft.metrics = Metrics()
        app.middleware("http")(app.state.skyloft.metrics.middleware())
    app.middleware("http")(audit_middleware(audit))
    # Added last = outermost: the id exists before the audit row and every log line.
    app.middleware("http")(request_id_middleware())
    # Outermost of all: an oversized body is refused before anything reads it.
    app.add_middleware(
        BodyLimitMiddleware,
        max_body=settings.max_body_bytes,
        max_chunk=settings.upload_chunk_max_bytes,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    # Outermost: scheme, host and client are the browser's before anyone looks at them.
    app.add_middleware(ProxyHeadersMiddleware, trusted=settings.trusted_proxies)
    install_error_envelope(app)
    app.include_router(health_router)
    # Open to every principal: the bus filters each event for the one connected.
    app.include_router(events_router)
    app.include_router(shell_router)  # tabs for whoever asks, filtered by role
    app.include_router(uploads_router)  # per-module permission checked in the handler
    core_guard = make_guard(
        module_id="core",
        authz=authorizer,
        resolver=resolver,
        sockets=sockets,
        limiter=principal_limiter,
    )
    app.include_router(
        system_router,
        prefix="/api/system",
        dependencies=[Depends(core_guard)],
    )

    loader.load_all(app)
    app.state.skyloft.services = services
    try:
        for row in services.bindings():
            if row["state"] == "orphaned":
                log.warning(
                    "machines.toml: %s/%s on '%s' is orphaned (module not installed); kept, "
                    "never resolved",
                    row["provider"], row["service"], row["machine"],
                )  # fmt: skip
    except SkyloftError as exc:  # a broken machines.toml must not stop the core
        log.error("%s", exc)

    # Last, so its history fallback never shadows an API or module route.
    mount_shell(app, settings.web_root)

    loaded = len(registry.ok())
    failed = len(registry.all()) - loaded
    log.info("core ready: %d module(s) loaded, %d not loaded", loaded, failed)
    return app
