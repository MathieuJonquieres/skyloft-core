"""``services.registry`` 1.0 — where a service of a machine is reachable (core).

``resolve`` picks the address the caller can reach (machines-config.md). Error codes:
``unknown_machine``, ``service_unavailable`` (binding orphaned), ``unreachable``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from skyloft.contracts.base import Caller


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
class ServicesRegistry(Protocol):
    """``services.registry`` — implemented by the core."""

    def resolve(
        self, machine_id: str, provider: str, service_id: str, caller: Caller
    ) -> Endpoint: ...
