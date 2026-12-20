"""Public SDK surface for modules.

Modules import from ``skyloft.sdk`` only. Anything not exported here is core-internal and
may change without notice.
"""

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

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
from skyloft.core.webhooks import WebhookRefused, sign

__all__ = [
    "WS_FORBIDDEN",
    "WS_REVOKED",
    "APIRouter",
    "Address",
    "ApiError",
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
    "WebSocket",
    "WebSocketDisconnect",
    "WebhookRefused",
    "permission",
    "sign",
    "stream_response",
]
