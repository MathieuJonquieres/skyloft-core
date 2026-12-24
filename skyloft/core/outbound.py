"""SSRF guard for modules: is this URL safe to request on someone's behalf?

    from skyloft.sdk import UnsafeUrl, check_url

    addresses = check_url(user_supplied_url)                 # public hosts only
    addresses = check_url(url, allow=["nas.home", "192.168.1.0/24"])  # declared exceptions

The host is resolved and every address must be public (not loopback, link-local, private,
multicast, reserved). Exceptions are explicit: host names or networks the module lets its
operator configure. The returned addresses are what was checked: connect to one of them
to avoid a second, different DNS answer (rebinding).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

from skyloft.core.errors import SkyloftError

Resolver = Callable[[str], list[str]]
SCHEMES = frozenset({"http", "https", "ws", "wss"})


class UnsafeUrl(SkyloftError):
    def __init__(self, url: str, reason: str) -> None:
        self.url, self.reason = url, reason
        super().__init__(
            f"{url}: refused: {reason}\n"
            "  hint: only public hosts are allowed; declare an exception with allow=[...]"
        )


def _resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


def check_url(url: str, *, allow: Iterable[str] = (), resolve: Resolver | None = None) -> list[str]:
    """Return the checked addresses of ``url``'s host, or raise :class:`UnsafeUrl`."""
    parts = urlsplit(url)
    if parts.scheme not in SCHEMES:
        raise UnsafeUrl(url, f"scheme '{parts.scheme}' (allowed: {', '.join(sorted(SCHEMES))})")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeUrl(url, "no host")
    hosts, networks = set(), []
    for item in allow:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            hosts.add(item.rstrip(".").lower())
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            addresses = (resolve or _resolve)(host)
        except OSError as exc:
            raise UnsafeUrl(url, f"host '{host}' does not resolve ({exc})") from None
    if not addresses:
        raise UnsafeUrl(url, f"host '{host}' does not resolve")
    for raw in addresses:
        ip = ipaddress.ip_address(raw)
        if ip.is_multicast or ip.is_unspecified:
            raise UnsafeUrl(url, f"address {ip} is never a destination")
        if ip.is_global or host in hosts or any(ip in net for net in networks):
            continue
        raise UnsafeUrl(url, f"'{host}' resolves to {ip}, which is not public")
    return addresses
