"""Public SDK surface for modules.

Modules import from ``skyloft.sdk`` only. Anything not exported here is core-internal and
may change without notice.
"""

from fastapi import APIRouter, HTTPException

from skyloft.core.authz import Principal, Role, permission
from skyloft.core.context import ModuleContext
from skyloft.core.contracts import (
    Address,
    DeviceFacts,
    DevicesInventory,
    Endpoint,
    Machine,
    ServicesRegistry,
)
from skyloft.core.errors import (
    ContractUnavailable,
    Forbidden,
    SecretScopeError,
    SecretUnavailable,
)

__all__ = [
    "APIRouter",
    "Address",
    "ContractUnavailable",
    "DeviceFacts",
    "DevicesInventory",
    "Endpoint",
    "Forbidden",
    "HTTPException",
    "Machine",
    "ModuleContext",
    "Principal",
    "Role",
    "SecretScopeError",
    "SecretUnavailable",
    "ServicesRegistry",
    "permission",
]
