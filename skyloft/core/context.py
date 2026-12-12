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

    def contract(self, name: str) -> object:
        return self.contracts.resolve(name, required_by=self.module_id)

    def secret(self, name: str) -> str:
        """Read a scoped secret (implemented in M3; the scope check is already enforced)."""
        allowed = self.manifest.permissions.secrets
        if not _in_scope(name, allowed):
            raise SecretScopeError(self.module_id, name, allowed)
        raise SecretUnavailable(
            f"secret '{name}' is in scope but the secret store is not implemented yet (M3).\n"
            f"  hint: this is expected before M3; do not ship a module that depends on it"
        )
