"""``skyloft doctor``: checks an instance from the outside, as a browser would see it.

Each check returns a :class:`Check`; the worst level decides the exit code (0 clean,
1 warnings, 2 errors) so a script can gate on it. P07-06 brings the transport check.
Run on the instance's own machine, it also reads the state: schema against the code and
the lockfile against ``modules/`` (P10-01), then the host checks that need no Docker:
port, permissions, clock, disk, backup age and failed modules with the command that fixes
them (P08-09), and Docker, Compose and the containers once `skyloft start` deployed it.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import stat
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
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

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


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
            hint="HTTPS: `tailscale serve`, or proxy = \"caddy\" in skyloft.toml (docs/guides/deploy.md)",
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
    from skyloft.core.settings import INSTANCE, SettingsRegistry

    db = core_db_path(state_root)
    days = SettingsRegistry(db).get(INSTANCE)["secret_expiry_warning_days"]
    due = expiring_secrets(db, timedelta(days=days))
    if not due:
        return Check("secrets", "ok", f"no secret expired or expiring within {days} days")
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


CLOCK_FLOOR = datetime(2026, 1, 1, tzinfo=UTC)  # no instance of this core predates it
DISK_WARN = 1024**3
DISK_ERROR = 256 * 1024**2
BACKUP_MAX_AGE = timedelta(days=7)


def check_port(host: str, port: int, serving: bool) -> Check:
    """When the core does not answer, is the port free for it or taken by something else?"""
    if serving:
        return Check("port", "ok", f"{host}:{port} answers")
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
        try:
            probe.bind((host, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return Check(
                    "port", "error", f"{host}:{port} is taken by another program",
                    hint=f"find it with `ss -ltnp 'sport = :{port}'`, or set SKYLOFT_PORT",
                )  # fmt: skip
            return Check("port", "error", f"cannot bind {host}:{port}: {exc.strerror}",
                         hint="check SKYLOFT_HOST: it must be an address of this machine")  # fmt: skip
    return Check("port", "warn", f"{host}:{port} is free: the core is not running",
                 hint="start it: systemctl start skyloft (or skyloft serve)")  # fmt: skip


def check_permissions(state_root: Path) -> Check:
    problems: list[str] = []
    if not os.access(state_root, os.W_OK):
        return Check("permissions", "error", f"{state_root} is not writable by this user",
                     hint=f"run as the instance user, or chown -R it {state_root}")  # fmt: skip
    mode = state_root.stat().st_mode
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        problems.append(f"{state_root} is writable by group or others")
    key = state_root / "secrets.key"
    if key.exists() and key.stat().st_mode & 0o077:
        return Check("permissions", "error", f"{key} is readable by other users",
                     hint=f"chmod 600 {key}")  # fmt: skip
    if problems:
        return Check("permissions", "warn", problems[0], hint=f"chmod go-w {state_root}")
    return Check("permissions", "ok", "state is private to the instance user")


def check_clock(now: datetime | None = None) -> Check:
    now = now or datetime.now(UTC)
    if now < CLOCK_FLOOR:
        return Check(
            "clock", "error", f"the system clock says {now:%Y-%m-%d}, before this core existed",
            hint="enable time sync: timedatectl set-ntp true (signatures and expiry need it)",
        )  # fmt: skip
    return Check("clock", "ok", f"{now:%Y-%m-%d %H:%M} UTC")


def check_disk(path: Path, usage: Callable[[Path], object] = shutil.disk_usage) -> Check:
    free = usage(path).free  # type: ignore[attr-defined]
    text = f"{free / 1024**3:.1f} GiB free on {path}"
    if free < DISK_ERROR:
        return Check("disk", "error", text, hint="free space: skyloft gc, prune old backups")
    if free < DISK_WARN:
        return Check("disk", "warn", text, hint="skyloft gc; skyloft backup now --keep 5")
    return Check("disk", "ok", text)


def check_backups(backup_root: Path, now: datetime | None = None) -> Check:
    from skyloft.core.backup import list_snapshots

    snapshots = list_snapshots(backup_root) if backup_root.is_dir() else []
    if not snapshots:
        return Check(
            "backup",
            "warn",
            "no snapshot yet",
            hint="skyloft backup now (the core also takes one every day)",
        )
    now = now or datetime.now(UTC)
    taken = datetime.fromtimestamp(snapshots[-1].stat().st_mtime, UTC)
    age = now - taken
    text = f"latest {snapshots[-1].name}, {age.days} day(s) old"
    if age > BACKUP_MAX_AGE:
        return Check(
            "backup",
            "warn",
            text,
            hint="skyloft backup now; daily ones: Settings, Daily backups to keep",
        )
    return Check("backup", "ok", text)


def explain_failure(module: dict[str, object]) -> tuple[str, str]:
    """One sentence on why a module failed, and the command that fixes it."""
    module_id = str(module["id"])
    text = str(module.get("error") or "failed to load")
    first = text.splitlines()[0]
    hint = next(
        (line.split("hint:", 1)[1].strip() for line in text.splitlines() if "hint:" in line),
        None,
    )
    if module.get("state") == "unsupported":
        return first, hint or f"skyloft module update {module_id}"
    return first, hint or (
        f"skyloft module lint modules/{module_id}, then skyloft module update {module_id} "
        f"(or skyloft module uninstall {module_id})"
    )


def check_modules(modules: list[dict[str, object]]) -> Check:
    failed = [m for m in modules if m.get("state") != "ok"]
    if not failed:
        return Check("modules", "ok", f"{len(modules)} module(s) loaded")
    details = []
    for module in failed:
        sentence, fix = explain_failure(module)
        details.append(f"{module['id']}: {sentence} → {fix}")
    return Check(
        "modules", "error", f"{len(failed)} of {len(modules)} module(s) failed to load",
        hint="each line ends with the command that fixes it", details=details,
    )  # fmt: skip


def check_docker(root: Path, runner) -> list[Check]:
    """Docker, Compose and the deployment's containers, when ``skyloft start`` deployed it."""
    from skyloft.deploy import compose_package, compose_rows, container_ok, docker_plan

    version = runner(["docker", "version", "--format", "{{.Server.Version}}"])
    if version.returncode == 127:
        return [Check("docker", "error", "not installed", hint="; ".join(docker_plan()[:2]))]
    if version.returncode != 0:
        return [Check("docker", "error", "the daemon does not answer",
                      hint="sudo systemctl start docker; join the docker group")]  # fmt: skip
    checks = [Check("docker", "ok", f"engine {version.stdout.strip()}")]
    compose = runner(["docker", "compose", "version", "--short"])
    if compose.returncode != 0:
        checks.append(Check("compose", "error", "plugin missing",
                            hint=f"sudo apt-get install -y {compose_package()}"))  # fmt: skip
        return checks
    rows = compose_rows(root, runner)
    bad = [f"{r.get('Service')}: {r.get('State')} {r.get('Health') or ''}".strip()
           for r in rows or [] if not container_ok(r)]  # fmt: skip
    if not rows:
        checks.append(Check("compose", "warn", "no container of this deployment is running",
                            hint="skyloft start"))  # fmt: skip
    elif bad:
        checks.append(Check("compose", "error", f"{len(bad)} container(s) not running",
                            hint="docker compose logs <service>; then skyloft start",
                            details=bad))  # fmt: skip
    else:
        checks.append(Check("compose", "ok", f"{len(rows)} container(s) running"))
    return checks


def check_deployment(root: Path) -> Check:
    from skyloft.deploy import deployment_state

    state = deployment_state(root)
    if state is None or not state.changes:
        return Check("deployment", "ok", "generated files match skyloft.toml and the modules")
    return Check(
        "deployment", "warn", f"{len(state.changes)} change(s) not applied yet",
        hint=state.command, details=state.changes,
    )  # fmt: skip


def check_exposure(root: Path) -> Check:
    """Never public (ADR-016): where the instance's name leads."""
    from skyloft.core.errors import SkyloftError
    from skyloft.deploy import load_config, public_addresses

    try:
        config = load_config(root)
    except SkyloftError as exc:
        return Check("exposure", "error", str(exc).splitlines()[0])
    if found := public_addresses(config):
        return Check(
            "exposure", "error", f"{config.hostname} leads to a public address",
            hint=f"point it at {config.listen}; Skyloft is never public", details=found,
        )  # fmt: skip
    return Check("exposure", "ok", f"private: listens on {', '.join(config.addresses)}")


def run(
    url: str,
    fetch: Fetch | None = None,
    *,
    state_root: Path | None = None,
    lock_path: Path | None = None,
    modules_root: Path | None = None,
    host: tuple[str, int] | None = None,
    backup_root: Path | None = None,
    modules: Callable[[], list[dict[str, object]]] | None = None,
    now: datetime | None = None,
    deployment: Path | None = None,
    runner=None,
) -> tuple[list[Check], int]:
    checks = [check_transport(url, fetch)]
    if deployment is not None and (deployment / "compose.yml").is_file():
        from skyloft.deploy import system_runner

        checks += check_docker(deployment, runner or system_runner)
        checks.append(check_deployment(deployment))
        checks.append(check_exposure(deployment))
    if host is not None:
        checks.append(check_port(*host, serving=checks[0].level != "error"))
    checks.append(check_clock(now))
    if state_root is not None and state_root.is_dir():
        schema = check_schema(state_root)
        checks.append(schema)
        if (state_root / "core.db").exists():
            checks.append(check_secrets(state_root))
        if lock_path is not None and modules_root is not None:
            checks.append(check_lock(lock_path, modules_root))
            machines = lock_path.parent / "machines.toml"
            if machines.is_file():
                checks.append(check_services(machines, modules_root))
        checks.append(check_permissions(state_root))
        checks.append(check_disk(state_root))
        if backup_root is not None:
            checks.append(check_backups(backup_root, now))
        # Loading modules migrates the schema: only once the schema check is clean.
        if modules is not None and schema.level == "ok":
            try:
                checks.append(check_modules(modules()))
            except Exception as exc:  # the doctor reports, it never crashes
                first = (str(exc).splitlines() or [type(exc).__name__])[0]
                checks.append(Check("modules", "error", f"could not load the modules: {first}",
                                    hint="skyloft module list shows each module's state"))  # fmt: skip
    return checks, max(EXIT[check.level] for check in checks)
