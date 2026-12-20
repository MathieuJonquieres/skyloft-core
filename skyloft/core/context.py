"""The object a module receives at registration."""

from __future__ import annotations

import fnmatch
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

from skyloft.core.authz import Authorizer
from skyloft.core.contracts import ContractRegistry
from skyloft.core.db import MODULE_DB, connect
from skyloft.core.errors import ManifestError, SecretScopeError, SecretUnavailable, SkyloftError
from skyloft.core.jobs import JobQueue, JobSpec
from skyloft.core.manifest import ModuleManifest
from skyloft.core.secrets import SecretStore, module_scope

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
            self.module_id, kind, payload, idempotency_key=idempotency_key, delay=delay
        )

    @property
    def db_path(self) -> Path:
        """This module's own database. The core database is never reachable from here."""
        return self.state_dir / MODULE_DB

    def db(self) -> sqlite3.Connection:
        """Open a connection to this module's database (WAL, foreign keys, busy timeout).

        The caller closes it; open one per request or job, never share it across threads.
        """
        return connect(self.db_path)

    def contract(self, name: str) -> object:
        return self.contracts.resolve(name, required_by=self.module_id)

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
