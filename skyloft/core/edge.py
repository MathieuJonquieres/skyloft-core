"""What the core does at the HTTP edge: trust the reverse proxy, harden every response.

One origin, one Caddy (ADR-013). Behind it, the core sees plain HTTP from loopback, so it
reads ``X-Forwarded-Proto/Host/For`` to know the URL the browser actually used. Those
headers are honoured only from a trusted proxy address; from anyone else they are
ignored, otherwise a client could claim HTTPS or another host.

CORS stays off: there is no ``Access-Control-Allow-Origin`` anywhere, so a foreign page
can neither read an API response nor send a credentialed non-simple request.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
)
HSTS = (b"strict-transport-security", b"max-age=31536000")

# The shell document only: Swagger at /api/docs loads its own scripts and keeps working.
SHELL_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'self'; form-action 'self'"
)

# What a browser refuses outside a secure context, reported by `doctor` on plain HTTP.
DEGRADED_ON_HTTP = (
    "installable app and service worker (offline shell)",
    "clipboard access",
    "push notifications",
    "WebCrypto (crypto.subtle)",
    "Secure cookies: a session cookie travels in clear text",
)


def parse_trusted(value: str | Iterable[str]) -> list[Any]:
    """``"127.0.0.1, ::1, 10.0.0.0/8"`` → networks; ``"*"`` trusts every address."""
    items = value.split(",") if isinstance(value, str) else list(value)
    networks: list[Any] = []
    for raw in (item.strip() for item in items):
        if not raw:
            continue
        if raw == "*":
            return ["*"]
        try:
            networks.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            raise ValueError(
                f"trusted_proxies: '{raw}' is not an IP address or network\n"
                "hint: use a comma-separated list such as 127.0.0.1,::1,10.0.0.0/8"
            ) from None
    return networks


def _trusted(host: str | None, networks: list[Any]) -> bool:
    if not host or not networks:
        return False
    if networks == ["*"]:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # a unix socket or a test client name: never a proxy
    return any(address in network for network in networks)


def _first(value: bytes) -> str:
    return value.decode("latin-1").split(",", 1)[0].strip()


class ProxyHeadersMiddleware:
    """Rewrite scheme, host and client from a trusted proxy's forwarded headers."""

    def __init__(self, app: ASGIApp, trusted: str | Iterable[str] = "127.0.0.1,::1") -> None:
        self.app = app
        self.networks = parse_trusted(trusted)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if _trusted(client[0] if client else None, self.networks):
                scope = self._rewrite(dict(scope))
        await self.app(scope, receive, send)

    def _rewrite(self, scope: Scope) -> Scope:
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or [])
        values = dict(headers)
        proto = _first(values.get(b"x-forwarded-proto", b"")).lower()
        if proto in ("http", "https"):
            secure = proto == "https"
            if scope["type"] == "websocket":
                scope["scheme"] = "wss" if secure else "ws"
            else:
                scope["scheme"] = proto
        host = _first(values.get(b"x-forwarded-host", b""))
        if host:
            headers = [(k, v) for k, v in headers if k != b"host"]
            headers.append((b"host", host.encode("latin-1")))
            scope["headers"] = headers
        forwarded_for = values.get(b"x-forwarded-for", b"").decode("latin-1")
        if forwarded_for:
            # Rightmost address that is not one of our proxies: the real client.
            hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
            for hop in reversed(hops):
                if not _trusted(hop, self.networks):
                    port = scope["client"][1] if scope.get("client") else 0
                    scope["client"] = (hop, port)
                    break
        return scope


class SecurityHeadersMiddleware:
    """Add the hardening headers to every HTTP response; HSTS only over HTTPS."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        secure = scope.get("scheme") == "https"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {key.lower() for key, _ in headers}
                extra = [*SECURITY_HEADERS, HSTS] if secure else list(SECURITY_HEADERS)
                headers.extend(item for item in extra if item[0] not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def secure_context(scheme: str, host: str) -> bool:
    """Whether a browser treats this origin as secure (HTTPS, or loopback HTTP)."""
    if host.startswith("[") and "]" in host:
        hostname = host[: host.index("]") + 1]  # [::1]:8000 → [::1]
    else:
        hostname = host.split(":", 1)[0] if host.count(":") == 1 else host
    return scheme in ("https", "wss") or hostname.lower() in LOOPBACK_HOSTS
