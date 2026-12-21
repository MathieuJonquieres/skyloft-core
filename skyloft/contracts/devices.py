"""``devices.inventory`` 1.0 — machines and their live facts (provided by ``devices``).

Error codes: ``unknown_machine``, ``unreachable``, ``unsupported_action``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from skyloft.contracts.base import Caller, Visibility, redact
from skyloft.core.authz import Role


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


# Who may see which fact (accounts-and-permissions.md). Anything unlisted: admin.
FACT_VISIBILITY: Visibility = {
    "up": Role.GUEST,
    "models": Role.MEMBER,
    "load": Role.MEMBER,
    "queue": Role.MEMBER,
    "net.addresses": Role.ADMIN,
    "ssh": Role.ADMIN,
    "paths": Role.ADMIN,
    "env": Role.ADMIN,
}


@runtime_checkable
class DevicesInventory(Protocol):
    """``devices.inventory`` — implemented by a data provider module."""

    def list(self, caller: Caller) -> Sequence[Machine]: ...

    def get(self, machine_id: str, caller: Caller) -> Machine: ...

    def probe(self, machine_id: str, caller: Caller, *, force: bool = False) -> DeviceFacts: ...

    def action(self, machine_id: str, action: str, caller: Caller) -> None: ...


class RedactingInventory:
    """Applied by the core to every provider: facts above the caller's role are removed,
    and machine addresses and SSH details are hidden below ``admin``."""

    def __init__(self, inner: DevicesInventory) -> None:
        self._inner = inner

    @staticmethod
    def _machine(machine: Machine, caller: Caller) -> Machine:
        if caller.role in (Role.ADMIN, Role.OWNER):
            return machine
        return replace(machine, addresses=(), ssh_user=None, ssh_port=None)

    def list(self, caller: Caller) -> Sequence[Machine]:
        return [self._machine(m, caller) for m in self._inner.list(caller)]

    def get(self, machine_id: str, caller: Caller) -> Machine:
        return self._machine(self._inner.get(machine_id, caller), caller)

    def probe(self, machine_id: str, caller: Caller, *, force: bool = False) -> DeviceFacts:
        facts = self._inner.probe(machine_id, caller, force=force)
        return replace(facts, fields=redact(facts.fields, FACT_VISIBILITY, caller.role))

    def action(self, machine_id: str, action: str, caller: Caller) -> None:
        self._inner.action(machine_id, action, caller)
