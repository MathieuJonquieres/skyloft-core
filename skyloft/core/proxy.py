"""Container modules behind the core: ``/api/m/<id>/…`` proxied to the module's service.

The core stays the only entry point (ADR-009). The guard runs first: a request needs
``<id>:access`` (role floor from the module's ``[access]``, operator-only otherwise).
The container then receives who is calling in ``X-Skyloft-Principal`` (JSON: id, name,
role) and the request id in ``X-Request-ID``; any ``X-Skyloft-*`` header sent by the
client is dropped, so a container can trust what it gets. Its service has no host port
(``start`` refuses one), so only the core reaches it.

Bodies stream both ways (uploads, SSE). A container that does not answer gives a 502
``module_unavailable`` with the commands to look at it; the core keeps serving.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from skyloft.core.authz import PERMISSION_ATTR
from skyloft.core.current import principal_var
from skyloft.core.errors import ApiError
from skyloft.core.logs import request_id_var

log = logging.getLogger(__name__)
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}  # fmt: skip
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


def access_permission(module_id: str) -> str:
    return f"{module_id}:access"


def upstream_url(module_id: str, upstream: str, overrides: dict[str, str]) -> str:
    """``app:8080`` → ``http://mod-<id>-app:8080`` (the service ``start`` generated)."""
    if module_id in overrides:
        return overrides[module_id].rstrip("/")
    service, port = upstream.rsplit(":", 1)
    return f"http://mod-{module_id}-{service}:{port}"


class ContainerProxy:
    def __init__(
        self,
        module_id: str,
        base_url: str,
        on_error: Callable[[str, str, str], None],
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.module_id = module_id
        self.base_url = base_url
        self.on_error = on_error
        self._options = {
            "base_url": base_url,
            "timeout": httpx.Timeout(timeout, connect=5.0),
            "transport": transport,
            "follow_redirects": False,
        }
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        """One pooled client per event loop (pooled connections belong to their loop)."""
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop:
            self._client, self._loop = httpx.AsyncClient(**self._options), loop
        return self._client

    def _headers(self, request: Request) -> dict[str, str]:
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in HOP_BY_HOP and not k.lower().startswith("x-skyloft-")
        }
        principal = principal_var.get()
        if principal is not None:
            headers["x-skyloft-principal"] = json.dumps(
                {"id": principal.id, "name": principal.name, "role": str(principal.role)}
            )
        headers["x-forwarded-prefix"] = f"/api/m/{self.module_id}"
        request_id = request_id_var.get() or getattr(request.state, "request_id", None)
        if request_id:
            headers["x-request-id"] = request_id
        return headers

    def unavailable(self, exc: Exception) -> ApiError:
        reason = f"{type(exc).__name__}: {exc}".strip(": ")
        self.on_error(self.module_id, "upstream", reason)
        return ApiError(
            502, "module_unavailable",
            f"container module '{self.module_id}' does not answer at {self.base_url}",
            hint=f"skyloft module logs {self.module_id}; then skyloft start",
        )  # fmt: skip

    async def forward(self, request: Request, path: str) -> StreamingResponse:
        client = self.client
        upstream = client.build_request(
            request.method,
            "/" + path,
            params=request.query_params.multi_items(),
            headers=self._headers(request),
            content=request.stream(),
        )
        try:
            response = await client.send(upstream, stream=True)
        except httpx.HTTPError as exc:
            raise self.unavailable(exc) from None
        headers = {k: v for k, v in response.headers.items() if k.lower() not in HOP_BY_HOP}
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers=headers,
            background=BackgroundTask(response.aclose),
        )

    async def healthy(self, path: str) -> str | None:
        """``None`` when the health path answers 2xx, else the reason."""
        try:
            response = await self.client.get(path, timeout=5.0)
        except httpx.HTTPError as exc:
            return f"{type(exc).__name__}: {exc}".strip(": ")
        return None if response.is_success else f"health answered {response.status_code}"

    async def aclose(self) -> None:
        if self._client is not None and self._loop is asyncio.get_running_loop():
            await self._client.aclose()
        self._client = None


def proxy_router(proxy: ContainerProxy) -> APIRouter:
    router = APIRouter()

    async def forward(request: Request, path: str = "") -> StreamingResponse:
        return await proxy.forward(request, path)

    setattr(forward, PERMISSION_ATTR, access_permission(proxy.module_id))
    router.add_api_route("/{path:path}", forward, methods=METHODS, include_in_schema=False)
    return router
