"""The instance answers on a private network only (ADR-016).

There is no login in ``trusted`` mode: whoever reaches the core owns it. The deployment
publishes it on a private address; this is the second lock, for the day a router, a tunnel
or a web page brings the Internet to it anyway. Three refusals, before anything else runs:

- **the visitor's address** is public (port forwarding, a tunnel's ``X-Forwarded-For``);
- **the name in the URL** is not one of ours. A web page may point its own domain at a
  private address and read the answers as if it were the same site (DNS rebinding);
- **another site asks for a change or a socket**: ``Origin`` is not this instance.
"""

from __future__ import annotations

import ipaddress
import json
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

from skyloft.core.logs import new_request_id

PRIVATE = tuple(
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
        "100.64.0.0/10",  # Tailscale and other overlay networks
        "::1/128", "fc00::/7", "fe80::/10",
    )
)  # fmt: skip
# Names no public DNS zone can hand to a stranger. A name without a dot is one too.
PRIVATE_SUFFIXES = (
    ".localhost", ".local", ".lan", ".home", ".home.arpa", ".internal", ".intranet", ".corp",
    ".localdomain", ".ts.net",
)  # fmt: skip
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_private(value: str) -> bool | None:
    """Whether an address is loopback, LAN or VPN; ``None`` when it is not an address."""
    try:
        address = ipaddress.ip_address(value.strip("[]").split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)  # ::ffff:192.168.1.5
    address = mapped or address
    return any(address in net for net in PRIVATE if net.version == address.version)


def _name(host: str) -> str:
    """``Sky.lan:8000`` → ``sky.lan``; ``[fd00::1]:8000`` → ``fd00::1``."""
    if host.startswith("["):
        return host[1:].split("]", 1)[0].lower()
    return host.rsplit(":", 1)[0].lower() if host.count(":") == 1 else host.lower()


def known_host(host: str, hostname: str | None) -> bool:
    name = _name(host).rstrip(".")
    private = is_private(name)
    if private is not None:
        return private
    return "." not in name or name.endswith(PRIVATE_SUFFIXES) or name == (hostname or "").lower()


class PrivateNetworkMiddleware:
    """Goes inside ``ProxyHeadersMiddleware``: client and host are the real ones."""

    def __init__(self, app: ASGIApp, hostname: str | None = None) -> None:
        self.app = app
        self.hostname = hostname

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            refusal = self._refusal(scope)
            if refusal is not None:
                await _refuse(scope, receive, send, *refusal)
                return
        await self.app(scope, receive, send)

    def _refusal(self, scope: Scope) -> tuple[str, str, str] | None:
        client = scope.get("client")
        if client and is_private(client[0]) is False:
            return ("private_network_only", f"{client[0]} is a public address",
                    "Skyloft is never public: join its network, or its VPN")  # fmt: skip
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1")
        if host and not known_host(host, self.hostname):
            return ("unknown_host", f"'{_name(host)}' is not a name of this instance",
                    "set [instance] hostname in skyloft.toml, then `skyloft start` "
                    "(SKYLOFT_HOSTNAME without Docker)")  # fmt: skip
        origin = headers.get(b"origin", b"").decode("latin-1")
        changes = scope["type"] == "websocket" or scope["method"] not in SAFE_METHODS
        if origin and changes and not self._same_site(origin, host):
            return ("cross_site", f"a page of '{origin}' may not act on this instance",
                    "behind a proxy, forward the Host header")  # fmt: skip
        return None

    def _same_site(self, origin: str, host: str) -> bool:
        try:
            name = urlsplit(origin).hostname  # "null" (a sandboxed page) has none
        except ValueError:
            return False
        return bool(name) and name in (_name(host), (self.hostname or "").lower())


async def _refuse(
    scope: Scope, receive: Receive, send: Send, code: str, message: str, hint: str
) -> None:
    if scope["type"] == "websocket":
        await receive()  # websocket.connect
        await send({"type": "websocket.close", "code": 1008, "reason": code})
        return
    request_id = new_request_id()
    body = json.dumps(
        {"code": code, "message": message, "hint": hint, "request_id": request_id}
    ).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"x-request-id", request_id.encode()),
    ]
    await send({"type": "http.response.start", "status": 403, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else body})
