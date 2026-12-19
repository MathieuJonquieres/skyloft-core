"""The object a module receives at registration."""

from __future__ import annotations

import fnmatch
import logging
from dataclasses import dataclass
from pathlib import Path

from skyloft.core.authz import Authorizer
from skyloft.core.contracts import ContractRegistry
from skyloft.core.errors import SecretScopeError, SecretUnavailable
from skyloft.core.manifest import ModuleManifest
from skyloft.core.secrets import SecretStore, module_scope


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
