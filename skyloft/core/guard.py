"""Per-module request guard: resolves the principal and enforces the declared permission.

A route that declares no permission is operator-only, so an author who forgets the
decorator loses access instead of leaking it.

The same guard covers websockets. The permission is checked once, at the upgrade: a
refused handshake is closed with 1008 (policy violation) before it is accepted. An
accepted socket is registered under its principal so the core can close it with 4401
when that principal's session is revoked.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from collections.abc import AsyncIterator, Callable

from fastapi import HTTPException, WebSocketException
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocket, WebSocketState

from skyloft.core.authz import Authorizer, PrincipalResolver, Role, declared_permission
from skyloft.core.logs import module_var

WS_FORBIDDEN = 1008  # policy violation: no principal or missing permission
WS_REVOKED = 4401  # the principal's session was revoked while the socket was open


class SocketRegistry:
    """Open websockets by principal id, so a revoked session loses its live streams."""

    def __init__(self) -> None:
        self._sockets: dict[str, set[WebSocket]] = defaultdict(set)

    def add(self, principal_id: str, socket: WebSocket) -> None:
        self._sockets[principal_id].add(socket)

    def discard(self, principal_id: str, socket: WebSocket) -> None:
        sockets = self._sockets.get(principal_id)
        if sockets is not None:
            sockets.discard(socket)
            if not sockets:
                del self._sockets[principal_id]

    def count(self, principal_id: str | None = None) -> int:
        if principal_id is not None:
            return len(self._sockets.get(principal_id, ()))
        return sum(len(s) for s in self._sockets.values())

    async def revoke(self, principal_id: str, reason: str = "session revoked") -> int:
        """Close every socket of a principal with 4401; returns how many were closed."""
        sockets = list(self._sockets.pop(principal_id, ()))
        for socket in sockets:
            if socket.application_state != WebSocketState.DISCONNECTED:
                with contextlib.suppress(RuntimeError):  # already closing on the other side
                    await socket.close(code=WS_REVOKED, reason=reason)
        await asyncio.sleep(0)
        return len(sockets)


def make_guard(
    *,
    module_id: str,
    authz: Authorizer,
    resolver: PrincipalResolver,
    sockets: SocketRegistry | None = None,
) -> Callable[[HTTPConnection], AsyncIterator[None]]:
    async def guard(connection: HTTPConnection) -> AsyncIterator[None]:
        is_socket = connection.scope["type"] == "websocket"
        route = connection.scope.get("route")
        prefix = "/api/system" if module_id == "core" else f"/api/m/{module_id}"
        connection.state.route_template = prefix + getattr(route, "path_format", "")
        module_var.set(module_id)  # every log line of this request names the module

        def deny(detail: dict[str, object]) -> Exception:
            if is_socket:
                return WebSocketException(
                    code=WS_FORBIDDEN, reason=str(detail.get("reason", "forbidden"))
                )
            return HTTPException(status_code=403, detail=detail)

        try:
            principal = resolver(connection)  # type: ignore[arg-type]
        except HTTPException as exc:
            if is_socket:
                raise WebSocketException(code=WS_FORBIDDEN, reason="no principal") from None
            raise exc
        connection.state.principal = principal

        endpoint = getattr(route, "endpoint", None) or connection.scope.get("endpoint")
        required = declared_permission(endpoint)

        if required is None:
            if principal.role is not Role.OWNER:
                raise deny(
                    {
                        "code": "forbidden",
                        "reason": "route declares no permission; operator only",
                        "module": module_id,
                    }
                )
        elif not authz.check(principal, required):
            raise deny(
                {
                    "code": "forbidden",
                    "reason": f"permission '{required}' denied",
                    "permission": required,
                    "module": module_id,
                }
            )

        if is_socket and sockets is not None:
            socket = connection  # a WebSocket in a websocket scope
            sockets.add(principal.id, socket)  # type: ignore[arg-type]
            try:
                yield
            finally:
                sockets.discard(principal.id, socket)  # type: ignore[arg-type]
        else:
            yield

    return guard
