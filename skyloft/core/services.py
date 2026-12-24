"""``services.registry``, provided by the core: where a module's service is reachable.

The operator declares machines and binds services in ``machines.toml``
(docs/planning/machines-config.md). A consumer asks for an endpoint, never an address:

    registry = ctx.contract("services.registry")
    endpoint = registry.resolve("gpu-host", "ai", "ollama", caller_from(request))

Resolution filters the machine's addresses by the binding's ``exposure``, puts the ones
that match the caller's network first, then probes them in order. Every failure is a
``ContractCallError`` naming each candidate tried and why it failed. A binding whose
provider module is not installed is *orphaned*: kept, listed, never resolved.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from skyloft.contracts.base import TAILNET, Caller, ContractCallError
from skyloft.contracts.services import Endpoint
from skyloft.core.errors import ManifestError
from skyloft.core.manifest import KEBAB, ModuleManifest

Kind = Literal["static", "hostname", "magicdns", "tailscale", "mdns", "public"]
Exposure = Literal["local", "lan", "tailnet", "public", "any"]
KINDS: tuple[str, ...] = ("static", "hostname", "magicdns", "tailscale", "mdns", "public")
EXPOSURES: tuple[str, ...] = ("local", "lan", "tailnet", "public", "any")
NETWORK_KINDS = {
    "lan": ("static", "hostname", "mdns"),
    "tailnet": ("magicdns", "tailscale"),
    "public": ("public",),
    "local": ("static", "hostname"),
}
# Probe: (host, port, timeout) → None when reachable, else the reason.
Prober = Callable[[str, int, float], str | None]


@dataclass(frozen=True, slots=True)
class Address:
    kind: str
    value: str

    @property
    def is_tailnet_ip(self) -> bool:
        try:
            ip = ipaddress.ip_address(self.value)
        except ValueError:
            return False
        return ip.version == 4 and ip in TAILNET

    @property
    def is_loopback(self) -> bool:
        if self.value == "localhost":
            return True
        try:
            return ipaddress.ip_address(self.value).is_loopback
        except ValueError:
            return False


@dataclass(frozen=True, slots=True)
class Binding:
    machine: str
    provider: str
    service: str
    port: int | None = None
    scheme: str | None = None
    path: str = ""
    exposure: str = "any"


@dataclass(slots=True)
class MachineDef:
    id: str
    label: str
    capabilities: list[str] = field(default_factory=list)
    addresses: list[Address] = field(default_factory=list)
    ssh: dict[str, object] | None = None
    services: dict[str, Binding] = field(default_factory=dict)  # service id → binding


def _error(path: Path, where: str, message: str, hint: str) -> ManifestError:
    return ManifestError(str(path), where, message, hint)


def load_machines(path: Path) -> dict[str, MachineDef]:
    """Parse and validate ``machines.toml``; a missing file means no machines."""
    if not path.is_file():
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise _error(path, "<toml>", str(exc), "check quotes and table headers") from None
    machines: dict[str, MachineDef] = {}
    for machine_id, body in (raw.get("machines") or {}).items():
        where = f"machines.{machine_id}"
        if not KEBAB.match(machine_id):
            raise _error(path, where, "machine id must be kebab-case", "e.g. gpu-host")
        if not isinstance(body, dict):
            raise _error(path, where, "must be a table", f"[machines.{machine_id}]")
        addresses: list[Address] = []
        for index, item in enumerate(body.get("addresses") or []):
            spot = f"{where}.addresses[{index}]"
            kind, value = item.get("kind"), item.get("value")
            if kind not in KINDS:
                raise _error(path, spot, f"unknown kind {kind!r}", f"one of {', '.join(KINDS)}")
            if not isinstance(value, str) or not value:
                raise _error(path, spot, "value is required", 'e.g. value = "192.0.2.10"')
            if kind in ("static", "tailscale"):
                try:
                    ipaddress.ip_address(value)
                except ValueError:
                    raise _error(
                        path, spot, f"{kind} needs an IP literal, got {value!r}",
                        'use kind = "hostname" for a name',
                    ) from None  # fmt: skip
            address = Address(kind, value)
            if address in addresses:
                raise _error(path, spot, f"duplicate address {kind}/{value}", "remove one")
            addresses.append(address)
        ssh = body.get("ssh")
        if ssh is not None:
            ssh = {
                "user": ssh.get("user"),
                "port": ssh.get("port", 22),
                "key": ssh.get("key", machine_id),
            }
        services: dict[str, Binding] = {}
        for service_id, spec in (body.get("services") or {}).items():
            spot = f"{where}.services.{service_id}"
            provider = spec.get("provider")
            if not isinstance(provider, str) or not KEBAB.match(provider):
                raise _error(path, spot, "provider (module id) is required", 'provider = "ai"')
            exposure = spec.get("exposure", "any")
            if exposure not in EXPOSURES:
                raise _error(
                    path, spot, f"unknown exposure {exposure!r}", f"one of {', '.join(EXPOSURES)}"
                )
            port = spec.get("port")
            if port is not None and not (isinstance(port, int) and 0 < port < 65536):
                raise _error(path, spot, f"port {port!r} is out of range", "1-65535")
            services[service_id] = Binding(
                machine_id, provider, service_id, port, spec.get("scheme"),
                str(spec.get("path", "")), exposure,
            )  # fmt: skip
        capabilities = body.get("capabilities")
        if capabilities is None:
            capabilities = ["ssh"] if ssh else []
        machines[machine_id] = MachineDef(
            machine_id, str(body.get("label") or machine_id), list(capabilities), addresses,
            ssh, services,
        )  # fmt: skip
    return machines


def tcp_probe(host: str, port: int, timeout: float) -> str | None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return "name not resolved"
    last = "unreachable"
    for family, kind, proto, _, address in infos:
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(timeout)
            try:
                sock.connect(address)
                return None
            except TimeoutError:
                last = f"timeout after {timeout:g}s"
            except ConnectionRefusedError:
                last = "connection refused"
            except OSError as exc:
                last = exc.strerror or type(exc).__name__
    return last


class CoreServicesRegistry:
    """The core's ``services.registry`` provider."""

    def __init__(
        self,
        config_path: Path,
        providers: Callable[[], dict[str, ModuleManifest]],
        *,
        probe: Prober = tcp_probe,
        timeout: float = 2.0,
        cache_s: float = 15.0,
    ) -> None:
        self.config_path = config_path
        self.providers = providers  # installed and loaded modules: id → manifest
        self.probe = probe
        self.timeout = timeout
        self.cache_s = cache_s
        self._cache: dict[tuple[str, int], tuple[float, str | None]] = {}
        self._lock = threading.Lock()

    def machines(self) -> dict[str, MachineDef]:
        return load_machines(self.config_path)  # read fresh: the operator may edit it

    def bindings(self) -> list[dict[str, object]]:
        """Every binding with its state: ``ok`` or ``orphaned`` (never dropped)."""
        installed = self.providers()
        rows = []
        for machine in self.machines().values():
            for binding in machine.services.values():
                rows.append(
                    {
                        "machine": machine.id,
                        "provider": binding.provider,
                        "service": binding.service,
                        "exposure": binding.exposure,
                        "state": "ok" if binding.provider in installed else "orphaned",
                    }
                )
        return rows

    def _probe(self, host: str, port: int) -> str | None:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get((host, port))
            if hit is not None and now - hit[0] < self.cache_s:
                return hit[1]
        result = self.probe(host, port, self.timeout)
        with self._lock:
            self._cache[(host, port)] = (now, result)
        return result

    def resolve(self, machine_id: str, provider: str, service_id: str, caller: Caller) -> Endpoint:
        machines = self.machines()
        machine = machines.get(machine_id)
        if machine is None:
            raise ContractCallError(
                "unknown_machine", f"no machine '{machine_id}' in {self.config_path.name}",
                hint=f"add [machines.{machine_id}] with its addresses", machine=machine_id,
            )  # fmt: skip
        binding = machine.services.get(service_id)
        label = f"{provider}/{service_id}"
        if binding is None or binding.provider != provider:
            raise ContractCallError(
                "service_unavailable", f"{label} is not bound to machine '{machine_id}'",
                hint=f'add [machines.{machine_id}.services.{service_id}] provider = "{provider}"',
                machine=machine_id, service=label,
            )  # fmt: skip
        manifest = self.providers().get(provider)
        if manifest is None:
            raise ContractCallError(
                "service_unavailable",
                f"{label} on '{machine_id}' is orphaned: module '{provider}' is not installed",
                hint=f"skyloft module install {provider}", machine=machine_id, service=label,
            )  # fmt: skip
        schema = next((s for s in manifest.services if s.id == service_id), None)
        if schema is None:
            raise ContractCallError(
                "service_unavailable", f"module '{provider}' declares no service '{service_id}'",
                hint=f"check [[services]] in the {provider} module", machine=machine_id,
                service=label,
            )  # fmt: skip
        port = binding.port or schema.port
        scheme = binding.scheme or schema.scheme
        candidates = self._candidates(machine, binding.exposure, caller)
        if not candidates:
            raise ContractCallError(
                "unreachable",
                f"{label} on '{machine_id}': no address allowed by exposure '{binding.exposure}'",
                hint=f"add an address of a matching kind to [machines.{machine_id}]",
                machine=machine_id, service=label, tried=[],
            )  # fmt: skip
        tried: list[dict[str, object]] = []
        for address in candidates:
            if scheme == "udp":  # nothing to connect to: trust the first candidate
                return Endpoint(scheme, address.value, port, binding.path)
            reason = self._probe(address.value, port)
            if reason is None:
                return Endpoint(scheme, address.value, port, binding.path)
            tried.append(
                {"address": address.value, "kind": address.kind, "port": port, "reason": reason}
            )
        summary = "; ".join(f"{t['address']}:{t['port']} {t['reason']}" for t in tried)
        raise ContractCallError(
            "unreachable", f"{label} on '{machine_id}' is unreachable ({summary})",
            hint="is the machine on and the service running? the Devices tab can test each address",
            machine=machine_id, service=label, tried=tried,
        )  # fmt: skip

    @staticmethod
    def _candidates(machine: MachineDef, exposure: str, caller: Caller) -> list[Address]:
        def allowed(address: Address) -> bool:
            if exposure == "any":
                return True
            if exposure == "local":
                return address.is_loopback
            if exposure == "lan":
                return address.kind in NETWORK_KINDS["lan"] and not address.is_tailnet_ip
            return address.kind in NETWORK_KINDS[exposure]

        pool = [a for a in machine.addresses if allowed(a)]
        preferred = NETWORK_KINDS.get(caller.network, ())

        def matches(address: Address) -> bool:
            if caller.network == "lan" and address.is_tailnet_ip:
                return False
            return address.kind in preferred

        # Reachable from the caller's network first, then the operator's order.
        return [a for a in pool if matches(a)] + [a for a in pool if not matches(a)]
