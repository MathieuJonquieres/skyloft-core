"""The object a module receives at registration."""

from __future__ import annotations

import fnmatch
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from starlette.responses import FileResponse

from skyloft.core.authz import Authorizer, Principal
from skyloft.core.background import BackgroundTasks
from skyloft.core.badges import Badges
from skyloft.core.cache import module_cache_dir
from skyloft.core.contracts import ContractRegistry
from skyloft.core.current import principal_var
from skyloft.core.db import MODULE_DB, connect
from skyloft.core.errors import (
    Forbidden,
    ManifestError,
    SecretScopeError,
    SecretUnavailable,
    SkyloftError,
)
from skyloft.core.events import EventBus
from skyloft.core.http import file_response
from skyloft.core.jobs import JobQueue, JobSpec
from skyloft.core.manifest import ModuleManifest
from skyloft.core.notifications import Answer, CoreNotifications
from skyloft.core.scheduler import ScheduleDef, Scheduler
from skyloft.core.secrets import SecretStore, module_scope, user_scope
from skyloft.core.settings import SettingsRegistry
from skyloft.core.settings import module_scope as settings_scope
from skyloft.core.storage import ModuleStorage, Storage
from skyloft.core.uploads import ModuleUploads, Uploads
from skyloft.core.webhooks import ModuleWebhooks, ReplayCache

F = TypeVar("F", bound=Callable[..., Any])


def _in_scope(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


@dataclass(slots=True)
class ModuleContext:
    """Everything a module is allowed to touch.

    Deliberately small: contracts, authorization, its own state directory, logging. No
    access to the core database, to the filesystem at large, or to another module.
    """

    module_id: str
    manifest: ModuleManifest
    contracts: ContractRegistry
    authz: Authorizer
    state_dir: Path
    logger: logging.Logger
    secrets: SecretStore | None = None
    jobs: JobQueue | None = None
    scheduler: Scheduler | None = None
    events: EventBus | None = None
    store: Storage | None = None
    settings_registry: SettingsRegistry | None = None
    upload_store: Uploads | None = None
    replay: ReplayCache | None = None
    notifications: CoreNotifications | None = None
    badges: Badges | None = None
    background_tasks: BackgroundTasks | None = None
    cache_root: Path | None = None

    def job(self, kind: str) -> Callable[[F], F]:
        """Register the handler of a job kind declared in ``[[jobs]]`` of the manifest."""
        declared = {job.id: job for job in self.manifest.jobs}
        info = declared.get(kind)
        if info is None:
            raise ManifestError(
                f"modules/{self.module_id}/module.toml",
                "jobs",
                f"job '{kind}' is registered in code but not declared",
                f'add [[jobs]] with id = "{kind}" (optional: timeout, attempts)',
            )

        def decorator(handler: F) -> F:
            if self.jobs is not None:
                self.jobs.register(
                    JobSpec(
                        module=self.module_id,
                        kind=kind,
                        handler=handler,
                        timeout_s=info.timeout,
                        max_attempts=info.attempts,
                    )
                )
            return handler

        return decorator

    def background(self, name: str) -> Callable[[F], F]:
        """Run an ``async`` function for as long as the core serves (a sampler, a watcher).

        Started with the core, restarted with a growing delay when it raises, cancelled on
        shutdown. Work that ends belongs to a job; blocking calls to ``asyncio.to_thread``.
        """

        def decorator(handler: F) -> F:
            if self.background_tasks is not None:
                self.background_tasks.register(self.module_id, name, handler)
            return handler

        return decorator

    def enqueue(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        delay: timedelta | None = None,
    ) -> str:
        """Queue one of this module's jobs; returns the job id."""
        if self.jobs is None:
            raise SkyloftError(
                "no job queue is configured\n  hint: start the module through the core"
            )
        return self.jobs.enqueue(
            self.module_id,
            kind,
            payload,
            idempotency_key=idempotency_key,
            delay=delay,
            principal=principal_var.get(),  # the job remembers who asked (job.principal)
        )

    def on_notification_action(self, handler: Callable[[Answer], None]) -> None:
        """Receive the answers to this module's notification actions (``Answer``).

        Called in the user's request: raise ``ApiError`` to refuse an answer.
        """
        if self.notifications is None:
            raise SkyloftError(
                "no notification transport is configured\n  hint: start the module through the core"
            )
        self.notifications.on_action(self.module_id, handler)

    @property
    def principal(self) -> Principal | None:
        """Who is calling, inside a request or a socket; ``None`` elsewhere (use job.principal)."""
        return principal_var.get()

    def require(self, permission: str, principal: Principal | None = None) -> Principal:
        """Raise ``Forbidden`` unless ``principal`` (default: the caller) holds ``permission``.

        For jobs (``ctx.require(perm, job.principal)``) and sockets, where no route decorator
        applies. Returns the principal that was checked.
        """
        who = principal or self.principal
        if who is None:
            raise Forbidden(permission, "nobody")
        self.authz.require(who, permission)
        return who

    @property
    def cache_dir(self) -> Path:
        """A directory for what this module can rebuild: builds, thumbnails, downloads.

        Never in a backup, possibly on a slower disk, and emptied at any time by
        ``skyloft gc --cache``: everything else belongs in ``state_dir``.
        """
        root = self.cache_root or self.state_dir / "cache"
        path = module_cache_dir(root, self.module_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        """This module's own database. The core database is never reachable from here."""
        return self.state_dir / MODULE_DB

    def db(self) -> sqlite3.Connection:
        """Open a connection to this module's database (WAL, foreign keys, busy timeout).

        The caller closes it; open one per request or job, never share it across threads.
        """
        return connect(self.db_path)

    def _schedule(self, schedule_id: str, job: str, kind: str, spec: str, tz: str, payload) -> None:
        if self.scheduler is None:
            raise SkyloftError(
                "no scheduler is configured\n  hint: start the module through the core"
            )
        if job not in {j.id for j in self.manifest.jobs}:
            raise ManifestError(
                f"modules/{self.module_id}/module.toml",
                "jobs",
                f"schedule '{schedule_id}' runs job '{job}', which is not declared",
                f'add [[jobs]] with id = "{job}"',
            )
        self.scheduler.upsert(
            ScheduleDef(self.module_id, schedule_id, job, kind, spec, tz, payload), origin="code"
        )

    def schedule_once(
        self, schedule_id: str, job: str, run_at: datetime, payload: dict[str, Any] | None = None
    ) -> None:
        """Run ``job`` once at ``run_at`` (aware). Same id again replaces it."""
        if run_at.tzinfo is None:
            raise SkyloftError(
                f"schedule '{schedule_id}': run_at has no time zone\n  hint: pass an aware datetime"
            )
        self._schedule(schedule_id, job, "once", run_at.isoformat(), "UTC", payload)

    def schedule_every(
        self, schedule_id: str, job: str, every: timedelta, payload: dict[str, Any] | None = None
    ) -> None:
        self._schedule(
            schedule_id, job, "interval", str(int(every.total_seconds())), "UTC", payload
        )

    def schedule_cron(
        self,
        schedule_id: str,
        job: str,
        expression: str,
        tz: str = "UTC",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._schedule(schedule_id, job, "cron", expression, tz, payload)

    def unschedule(self, schedule_id: str) -> bool:
        return self.scheduler.remove(self.module_id, schedule_id) if self.scheduler else False

    def publish(
        self,
        topic: str,
        data: dict[str, Any] | None = None,
        *,
        permission: str | None = None,
        to: str | None = None,
    ) -> int:
        """Publish ``<module>.<name>`` to the principals allowed ``permission``.

        Without ``permission`` only the owner receives it (``<module>:events``, deny by
        default). ``to`` addresses one principal id. Returns the event id.
        """
        if self.events is None:
            raise SkyloftError(
                "no event bus is configured\n  hint: start the module through the core"
            )
        return self.events.publish(self.module_id, topic, data, permission=permission, to=to).id

    def badge(self, tab: str, count: int | None, *, to: Principal | str | None = None) -> None:
        """Show ``count`` next to one of this module's tabs in the menu; 0 or ``None`` hides it.

        Everyone who may open the tab sees it, live. ``to`` sets the count of one principal,
        which wins over the shared one. Kept in memory: set it again when the module starts.
        """
        declared = {item.id: item for item in self.manifest.ui.tabs}
        if tab not in declared:
            raise ManifestError(
                f"modules/{self.module_id}/module.toml",
                "ui.tabs",
                f"badge on tab '{tab}', which is not declared",
                f"one of: {', '.join(declared) or 'none (add it to [ui] tabs)'}",
            )
        if self.badges is None:
            raise SkyloftError("no menu is configured\n  hint: start the module through the core")
        self.badges.set(
            self.module_id,
            tab,
            count,
            audience=declared[tab].audience,
            to=to.id if isinstance(to, Principal) else to,
        )

    def file_response(
        self,
        relative: str | Path,
        *,
        filename: str | None = None,
        inline: bool = True,
        media_type: str | None = None,
    ) -> FileResponse:
        """Serve a file of this module's state directory, with Range (video seek, resume).

        A page opened this way is sandboxed: it is displayed, but its scripts never run.
        """
        return file_response(
            self.state_dir, relative, filename=filename, inline=inline, media_type=media_type
        )

    @property
    def webhooks(self) -> ModuleWebhooks:
        """Signature checks for webhooks received on this module's ``[public]`` routes."""
        if self.replay is None:
            raise SkyloftError(
                "no replay cache is configured\n  hint: start the module through the core"
            )
        return ModuleWebhooks(self.module_id, self.replay)

    @property
    def uploads(self) -> ModuleUploads:
        """Complete resumable uploads addressed to this module, to claim into its state."""
        if self.upload_store is None:
            raise SkyloftError(
                "no upload store is configured\n  hint: start the module through the core"
            )
        return ModuleUploads(self.module_id, self.state_dir, self.upload_store)

    @property
    def settings(self) -> dict[str, Any]:
        """This module's effective settings (stored value, else default). Read fresh each time."""
        if self.settings_registry is None or self.manifest.settings is None:
            return {}
        return self.settings_registry.get(settings_scope(self.module_id))

    @property
    def storage(self) -> ModuleStorage:
        """Quota accounting and blob references for this module (see ``core.storage``)."""
        if self.store is None:
            raise SkyloftError(
                "no storage accounting is configured\n  hint: start the module through the core"
            )
        return ModuleStorage(self.module_id, self.store)

    def contract(self, name: str) -> object:
        """The provider of a contract declared in ``[requires]``, in the accepted range."""
        return self.contracts.resolve(
            name,
            required_by=self.module_id,
            wanted=self.manifest.requires.versions.get(name),
        )

    def secret(self, name: str) -> str:
        """Read one of this module's secrets.

        The scope is fixed to this module: a module cannot name another scope, and the name
        must match a pattern declared in ``[permissions].secrets``.
        """
        allowed = self.manifest.permissions.secrets
        if not _in_scope(name, allowed):
            raise SecretScopeError(self.module_id, name, allowed)
        if self.secrets is None:
            raise SecretUnavailable(
                f"secret '{name}' is in scope but no secret store is configured.\n"
                f"  hint: start the module through the core (create_app), not by hand"
            )
        return self.secrets.get(module_scope(self.module_id), name)

    def _user_scope(self, name: str, principal: Principal | None) -> str:
        allowed = self.manifest.permissions.secrets
        if not _in_scope(name, allowed):
            raise SecretScopeError(self.module_id, name, allowed)
        if self.secrets is None:
            raise SecretUnavailable(
                f"secret '{name}' is in scope but no secret store is configured.\n"
                f"  hint: start the module through the core (create_app), not by hand"
            )
        who = principal or self.principal
        return user_scope(self.module_id, who)

    def user_secret(self, name: str, principal: Principal | None = None) -> str:
        """Read a secret of the calling user (a personal token), for this module.

        With ``accounts`` each user has their own value. In ``trusted`` mode, and for a job
        queued by the core, it is the module's instance secret: the same as ``secret()``.
        """
        return self.secrets.get(self._user_scope(name, principal), name)  # type: ignore[union-attr]

    def set_user_secret(
        self,
        name: str,
        value: str,
        principal: Principal | None = None,
        *,
        expires_at: datetime | None = None,
    ) -> None:
        """Store the calling user's value (e.g. a token pasted in the module's tab)."""
        scope = self._user_scope(name, principal)
        self.secrets.set(scope, name, value, expires_at=expires_at)  # type: ignore[union-attr]
