"""Contracts: what modules provide and what they consume.

Modules never import each other. A module declares ``provides`` / ``requires`` contract
names in its manifest; the core resolves providers at load time (ADR-009).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from skyloft.core.errors import ContractError, ContractUnavailable


@dataclass(frozen=True, slots=True)
class Address:
    """One way to reach a machine (``kind``: ip, dns, mac...)."""

    kind: str
    value: str


@dataclass(frozen=True, slots=True)
class Machine:
    """A machine of the inventory, as ``devices.inventory`` returns it."""

    id: str
    label: str
    addresses: tuple[Address, ...] = ()
    ssh_user: str | None = None
    ssh_port: int | None = None
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeviceFacts:
    """Live facts about a machine from one source, valid for ``ttl_s`` seconds."""

    machine_id: str
    source: str
    reachable: bool | None = None
    latency_ms: float | None = None
    ttl_s: int = 15
    fields: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Endpoint:
    """A network endpoint a service is reachable at."""

    scheme: str
    host: str
    port: int
    path: str = ""

    @property
    def url(self) -> str:
        suffix = f"/{self.path.lstrip('/')}" if self.path else ""
        return f"{self.scheme}://{self.host}:{self.port}{suffix}"


@runtime_checkable
class DevicesInventory(Protocol):
    """``devices.inventory`` — implemented by a data provider module."""

    def list(self) -> Sequence[Machine]: ...

    def get(self, machine_id: str) -> Machine: ...

    def probe(self, machine_id: str, *, force: bool = False) -> DeviceFacts: ...

    def action(self, machine_id: str, action: str) -> None: ...


@runtime_checkable
class ServicesRegistry(Protocol):
    """``services.registry`` — implemented by the core."""

    def resolve(self, machine_id: str, provider: str, service_id: str) -> Endpoint: ...


ProviderFactory = Callable[[], object]


class ContractRegistry:
    """Contract name → provider instance, with provenance for diagnostics."""

    def __init__(self) -> None:
        self._providers: dict[str, tuple[str, object]] = {}

    def provide(self, contract: str, impl: object, *, source: str) -> None:
        if contract in self._providers:
            owner = self._providers[contract][0]
            raise ContractError(
                f"contract '{contract}' is already provided by '{owner}' "
                f"(refused provider '{source}')"
            )
        self._providers[contract] = (source, impl)

    def resolve(self, contract: str, *, required_by: str | None = None) -> object:
        entry = self._providers.get(contract)
        if entry is None:
            raise ContractUnavailable(contract, required_by)
        return entry[1]

    def provider_of(self, contract: str) -> str | None:
        entry = self._providers.get(contract)
        return entry[0] if entry else None

    def available(self) -> dict[str, str]:
        return {name: source for name, (source, _impl) in self._providers.items()}
