"""``skyloft doctor``: checks an instance from the outside, as a browser would see it.

Each check returns a :class:`Check`; the worst level decides the exit code (0 clean,
1 warnings, 2 errors) so a script can gate on it. P07-06 brings the transport check.
Run on the instance's own machine, it also reads the state: schema against the code and
the lockfile against ``modules/`` (P10-01). P08-06 adds the deployment checks.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from skyloft.core.edge import DEGRADED_ON_HTTP, secure_context

Level = Literal["ok", "warn", "error"]
EXIT = {"ok": 0, "warn": 1, "error": 2}
Fetch = Callable[[str], dict[str, object]]


@dataclass(frozen=True)
class Check:
    name: str
    level: Level
    message: str
    hint: str | None = None
    details: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [f"[{self.level}] {self.name}: {self.message}"]
        lines += [f"  - {item}" for item in self.details]
        if self.hint:
            lines.append(f"  hint: {self.hint}")
        return "\n".join(lines)


def fetch_json(url: str, timeout: float = 5.0) -> dict[str, object]:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read())


def check_transport(url: str, fetch: Fetch | None = None) -> Check:
    """Plain HTTP to a non-loopback host degrades features; say which ones."""
    fetch = fetch or fetch_json
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return Check(
            "transport", "error", f"'{url}' is not an http(s) URL",
            hint="pass the address the browser uses, e.g. https://skyloft.example",
        )  # fmt: skip
    try:
        health = fetch(f"{parts.scheme}://{parts.netloc}/api/health")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return Check(
            "transport", "error", f"{url}: unreachable ({exc})",
            hint="is the core running and the proxy forwarding to it?",
        )  # fmt: skip

    if not secure_context(parts.scheme, parts.netloc):
        return Check(
            "transport", "warn", "plain HTTP: the browser disables these features",
            hint="serve the instance through the HTTPS reverse proxy (Caddy)",
            details=list(DEGRADED_ON_HTTP),
        )  # fmt: skip
    seen = health.get("scheme")
    if parts.scheme == "https" and seen != "https":
        return Check(
            "transport", "warn",
            f"browser uses HTTPS but the core sees '{seen}': forwarded headers are not trusted",
            hint="send X-Forwarded-Proto from the proxy and list its address in "
            "SKYLOFT_TRUSTED_PROXIES",
        )  # fmt: skip
    return Check("transport", "ok", f"{parts.scheme.upper()}, secure context")


def check_schema(state_root: Path) -> Check:
    from skyloft.core.upgrade import core_schema

    schema = core_schema(state_root)
    if schema is None or schema.current == 0:
        return Check(
            "schema", "warn", f"no core database under {state_root}",
            hint="start the core once: skyloft serve",
        )  # fmt: skip
    if schema.ahead:
        return Check(
            "schema", "error",
            f"database at {schema.current:04d}, this code knows up to {schema.target:04d}",
            hint="reinstall the newer Skyloft, or `skyloft restore` the pre-upgrade snapshot",
        )  # fmt: skip
    if schema.pending:
        return Check(
            "schema", "warn",
            f"database at {schema.current:04d}, the next start migrates to {schema.target:04d}",
            hint="restart the core; a snapshot is taken before migrating",
        )  # fmt: skip
    return Check("schema", "ok", f"core schema {schema.current:04d}, current")


def check_secrets(state_root: Path) -> Check:
    from skyloft.core.db import core_db_path
    from skyloft.core.secrets import expiring_secrets

    due = expiring_secrets(core_db_path(state_root))
    if not due:
        return Check("secrets", "ok", "no secret expired or expiring within 14 days")
    expired = [info for info in due if info.expired()]
    details = [
        f"{info.scope}/{info.name}: {'expired' if info.expired() else 'expires'} {info.expires_at}"
        for info in due
    ]
    return Check(
        "secrets", "error" if expired else "warn",
        f"{len(expired)} expired, {len(due) - len(expired)} expiring soon",
        hint="skyloft secret set <name> --module <id> --expires <date> (docs/guides/secrets.md)",
        details=details,
    )  # fmt: skip


def check_services(machines_path: Path, modules_root: Path) -> Check:
    from skyloft.core.errors import SkyloftError
    from skyloft.core.manifest import load_manifest
    from skyloft.core.services import CoreServicesRegistry

    def installed() -> dict[str, object]:
        found = {}
        for path in sorted(modules_root.glob("*/module.toml")) if modules_root.is_dir() else []:
            try:
                found[path.parent.name] = load_manifest(path)[0]
            except SkyloftError:
                continue
        return found

    try:
        rows = CoreServicesRegistry(machines_path, installed).bindings()  # type: ignore[arg-type]
    except SkyloftError as exc:
        return Check("services", "error", str(exc).splitlines()[0], hint="fix machines.toml")
    orphans = [r for r in rows if r["state"] == "orphaned"]
    if orphans:
        return Check(
            "services", "warn", f"{len(orphans)} orphaned binding(s): kept, never resolved",
            hint="install the provider module, or remove the binding from machines.toml",
            details=[f"{r['machine']}: {r['provider']}/{r['service']}" for r in orphans],
        )  # fmt: skip
    return Check("services", "ok", f"{len(rows)} binding(s)")


def check_lock(lock_path: Path, modules_root: Path) -> Check:
    from skyloft.core.lockfile import LockError, Lockfile, drift

    try:
        lock = Lockfile.load(lock_path)
    except LockError as exc:
        return Check("lockfile", "error", str(exc).splitlines()[0], hint="skyloft lock")
    found = drift(lock, modules_root)
    if found:
        return Check(
            "lockfile", "warn", f"{len(found)} difference(s) between {lock_path.name} and modules/",
            hint="reinstall the module, or `skyloft lock` to accept the change",
            details=[str(item) for item in found],
        )  # fmt: skip
    return Check("lockfile", "ok", f"{len(lock.modules)} module(s), no drift")


def run(
    url: str,
    fetch: Fetch | None = None,
    *,
    state_root: Path | None = None,
    lock_path: Path | None = None,
    modules_root: Path | None = None,
) -> tuple[list[Check], int]:
    checks = [check_transport(url, fetch)]
    if state_root is not None and state_root.is_dir():
        checks.append(check_schema(state_root))
        if (state_root / "core.db").exists():
            checks.append(check_secrets(state_root))
        if lock_path is not None and modules_root is not None:
            checks.append(check_lock(lock_path, modules_root))
            machines = lock_path.parent / "machines.toml"
            if machines.is_file():
                checks.append(check_services(machines, modules_root))
    return checks, max(EXIT[check.level] for check in checks)
