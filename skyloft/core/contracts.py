"""Contracts: what modules provide and what they consume.

Modules never import each other. A module declares ``provides`` / ``requires`` contract
names in its manifest; the core resolves providers at load time (ADR-009).
"""

from __future__ import annotations

from collections.abc import Callable

from skyloft.contracts.base import ContractVersionMismatch, satisfies
from skyloft.contracts.devices import Address, DeviceFacts, DevicesInventory, Machine
from skyloft.contracts.services import Endpoint, ServicesRegistry
from skyloft.core.errors import ContractError, ContractUnavailable

# Re-exported for existing imports; the definitions live in ``skyloft.contracts``.
__all__ = [
    "Address",
    "ContractRegistry",
    "DeviceFacts",
    "DevicesInventory",
    "Endpoint",
    "Machine",
    "ServicesRegistry",
]

ProviderFactory = Callable[[], object]


class ContractRegistry:
    """Contract name → (provider, version, instance), with provenance for diagnostics.

    The instance handed to consumers is wrapped by the contract's spec when it has a
    ``wrap`` (e.g. ``devices.inventory`` strips facts above the caller's role), so a
    provider cannot forget to redact.
    """

    def __init__(self) -> None:
        self._providers: dict[str, tuple[str, str, object]] = {}

    def provide(
        self, contract: str, impl: object, *, source: str, version: str | None = None
    ) -> None:
        from skyloft.contracts import CONTRACTS, default_version

        if contract in self._providers:
            owner = self._providers[contract][0]
            raise ContractError(
                f"contract '{contract}' is already provided by '{owner}' "
                f"(refused provider '{source}')"
            )
        spec = CONTRACTS.get(contract)
        if spec is not None and spec.wrap is not None:
            impl = spec.wrap(impl)
        self._providers[contract] = (source, version or default_version(contract), impl)

    def check(self, contract: str, wanted: str | None, *, required_by: str | None = None) -> None:
        """Raise unless a provider exists and its version is in ``wanted``."""
        entry = self._providers.get(contract)
        if entry is None:
            raise ContractUnavailable(contract, required_by)
        source, version, _ = entry
        if wanted not in (None, "*") and not satisfies(version, wanted):
            raise ContractVersionMismatch(contract, wanted, version, source, required_by)

    def resolve(
        self, contract: str, *, required_by: str | None = None, wanted: str | None = None
    ) -> object:
        self.check(contract, wanted, required_by=required_by)
        return self._providers[contract][2]

    def provider_of(self, contract: str) -> str | None:
        entry = self._providers.get(contract)
        return entry[0] if entry else None

    def version_of(self, contract: str) -> str | None:
        entry = self._providers.get(contract)
        return entry[1] if entry else None

    def available(self) -> dict[str, str]:
        return {name: source for name, (source, _version, _impl) in self._providers.items()}
