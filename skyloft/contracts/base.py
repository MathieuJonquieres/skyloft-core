"""What every contract shares: the caller, the error model, versions and visibility."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from skyloft.core.authz import ROLE_RANK, Principal, Role
from skyloft.core.errors import ContractError

Network = Literal["local", "lan", "tailnet", "public"]
TAILNET = ipaddress.ip_network("100.64.0.0/10")  # CGNAT range used by tailnets


@dataclass(frozen=True, slots=True)
class Caller:
    """Who asks, and from where. Derived by the core, never claimed by the browser.

    Providers use ``network`` to choose an address the caller can reach, and the core uses
    ``principal.role`` to strip fields above it before a consumer sees them.
    """

    principal: Principal
    network: Network = "local"

    @property
    def role(self) -> Role:
        return self.principal.role


def network_of(host: str | None) -> Network:
    """Classify a client address (after the trusted proxy rewrote it)."""
    if not host:
        return "local"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "local" if host in ("localhost", "testclient") else "public"
    if address.is_loopback:
        return "local"
    if address.version == 4 and address in TAILNET:
        return "tailnet"
    if address.is_private or address.is_link_local:
        return "lan"
    return "public"


def caller_from(request: Any) -> Caller:
    """The caller of an HTTP request: its principal and the network it came from."""
    principal = getattr(request.state, "principal", None)
    if principal is None:
        principal = request.app.state.skyloft.resolver(request)
    client = request.client.host if request.client else None
    return Caller(principal=principal, network=network_of(client))


class ContractCallError(ContractError):
    """A contract call failed in a way the consumer can act on.

    ``code`` is stable and documented per contract (e.g. ``unknown_machine``); ``hint`` says
    what to do. Providers raise it instead of their own exceptions, so a consumer never
    depends on how a provider is implemented.
    """

    def __init__(self, code: str, message: str, hint: str | None = None, **details: Any) -> None:
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details
        super().__init__(f"{code}: {message}" + (f"\n  hint: {hint}" if hint else ""))


class ContractVersionMismatch(ContractError):
    """The provider implements a contract version outside the consumer's range."""

    def __init__(
        self, contract: str, wanted: str, provided: str, provider: str, consumer: str | None
    ):
        self.contract, self.wanted, self.provided = contract, wanted, provided
        who = f"module '{consumer}'" if consumer else "the caller"
        super().__init__(
            f"{who} requires {contract} {wanted}, but '{provider}' provides {contract} {provided}\n"
            f"  hint: update {consumer or 'the consumer'} to a release built for {contract} "
            f"{provided}, or install a '{provider}' release that still provides {wanted}"
        )


def caret(spec: str) -> str:
    """``^1.2`` → ``>=1.2,<2.0``; ``^0.3`` → ``>=0.3,<0.4``; PEP 440 ranges pass through."""
    spec = spec.strip()
    if not spec.startswith("^"):
        return spec
    parts = [int(p) for p in spec[1:].split(".")]
    major, minor = parts[0], parts[1] if len(parts) > 1 else 0
    lower = ".".join(str(p) for p in parts)
    upper = f"{major + 1}.0" if major else f"0.{minor + 1}"
    return f">={lower},<{upper}"


def satisfies(version: str, spec: str) -> bool:
    try:
        return Version(version) in SpecifierSet(caret(spec))
    except (InvalidSpecifier, InvalidVersion, ValueError):
        return False


Visibility = Mapping[str, Role]


def redact(fields: Mapping[str, object], visibility: Visibility, role: Role) -> dict[str, object]:
    """Drop every field whose floor is above ``role``. Unlisted fields need ``admin``.

    Hidden, not emptied: a guest sees fewer keys, never ``null`` placeholders.
    """
    rank = ROLE_RANK[role]
    return {
        key: value
        for key, value in fields.items()
        if rank >= ROLE_RANK[visibility.get(key, Role.ADMIN)]
    }


@dataclass(frozen=True)
class ContractSpec:
    """One contract: its current version, the Protocol a provider implements, who provides it."""

    name: str
    version: str
    protocol: type
    provided_by: Literal["module", "core"]
    summary: str
    # Applied by the core to every resolved provider (redaction, caller checks).
    wrap: Callable[[object], object] | None = None

    @property
    def major(self) -> int:
        return Version(self.version).major
