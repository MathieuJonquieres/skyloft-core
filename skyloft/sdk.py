"""Public SDK surface for modules — frozen for 1.x.

Modules import from ``skyloft.sdk`` only. Anything not exported here is core-internal and
may change without notice. Every type a module can receive from the core (through
``ModuleContext``, a job run, an upload, a storage call) is exported, so a module never
needs another import path. Contract Protocols and DTOs live in ``skyloft.sdk.contracts``
(``from skyloft.sdk import contracts``; ``contracts.devices.Machine``). The reference is generated: ``docs/reference/sdk.md``
(``uv run python scripts/sdk_reference.py``).

Removing or changing anything here is a major version (ADR-015). A name scheduled for
removal is listed in ``DEPRECATED`` and keeps working, with a ``DeprecationWarning``,
until the next major.
"""

from __future__ import annotations

import warnings
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from skyloft import SDK_VERSION, contracts
from skyloft.contracts import Caller, ContractCallError, ContractVersionMismatch, caller_from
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
    ApiError,
    ContractUnavailable,
    Forbidden,
    SecretScopeError,
    SecretUnavailable,
)
from skyloft.core.guard import WS_FORBIDDEN, WS_REVOKED
from skyloft.core.http import stream_response
from skyloft.core.jobs import JobError, JobRun
from skyloft.core.outbound import UnsafeUrl, check_url
from skyloft.core.storage import BlobDeleter, ModuleStorage, QuotaExceeded, Usage
from skyloft.core.uploads import ModuleUploads, Upload, UploadError
from skyloft.core.webhooks import ModuleWebhooks, WebhookRefused, sign

__all__ = [
    "SDK_VERSION",
    "WS_FORBIDDEN",
    "WS_REVOKED",
    "APIRouter",
    "Address",
    "ApiError",
    "BlobDeleter",
    "Caller",
    "ContractCallError",
    "ContractUnavailable",
    "ContractVersionMismatch",
    "DeviceFacts",
    "DevicesInventory",
    "Endpoint",
    "Forbidden",
    "HTTPException",
    "JobError",
    "JobRun",
    "Machine",
    "ModuleContext",
    "ModuleStorage",
    "ModuleUploads",
    "ModuleWebhooks",
    "Principal",
    "QuotaExceeded",
    "Request",
    "Role",
    "SecretScopeError",
    "SecretUnavailable",
    "ServicesRegistry",
    "UnsafeUrl",
    "Upload",
    "UploadError",
    "Usage",
    "WebSocket",
    "WebSocketDisconnect",
    "WebhookRefused",
    "caller_from",
    "check_url",
    "contracts",
    "permission",
    "sign",
    "stream_response",
]

# old name → (replacement, removed in). Empty at 1.0: nothing is deprecated yet.
DEPRECATED: dict[str, tuple[str, str]] = {}


def __getattr__(name: str) -> Any:
    if name in DEPRECATED:
        replacement, removal = DEPRECATED[name]
        warnings.warn(
            f"skyloft.sdk.{name} is deprecated and goes away in {removal}; use {replacement}",
            DeprecationWarning,
            stacklevel=2,
        )
        return globals()[replacement]
    raise AttributeError(
        f"skyloft.sdk has no '{name}': it is not part of the public SDK (see docs/reference/sdk.md)"
    )
