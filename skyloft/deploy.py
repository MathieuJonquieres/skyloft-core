"""``skyloft init`` and ``skyloft start``: a deployment root run by Docker Compose.

The deployment root is the instance home: ``skyloft.toml`` (written by ``init``),
``skyloft.lock``, ``machines.toml``, ``modules/`` and ``state/``. ``start`` mounts it at
``/data`` in the core container, so host commands (``skyloft module install``,
``skyloft backup``, ``skyloft doctor``) with ``SKYLOFT_HOME`` set to the root act on the
same files.

``start`` is idempotent: preflight (Docker, Compose, lock drift), generate ``compose.yml``
(and a ``Caddyfile`` when the proxy is Caddy), pull, ``up -d``, then a health gate on
``/api/health``. A failed gate prints the core's last log lines and exits non-zero. With
``--dry-run`` nothing is written or started; the plan is printed. Every Docker call goes
through a :class:`Runner`, so tests use a fake one and nothing here needs Docker to be
imported.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import time
import tomllib
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml

from skyloft import __version__
from skyloft.core.errors import SkyloftError
from skyloft.core.private import is_private

CONFIG = "skyloft.toml"
COMPOSE = "compose.yml"
CADDYFILE = "Caddyfile"
FORMAT = 1
LOOPBACK = "127.0.0.1"
IMAGE = f"ghcr.io/mathieujonquieres/skyloft:v{__version__}"
LOCAL_IMAGE = "skyloft:local"  # what install.sh builds from a clone
NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HOSTNAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9-]{1,63})*$")
# Containers, and a proxy on the host, reach the core from Docker's private range. A LAN in
# that same range could pretend to be a proxy: it is on the private network already, and an
# address it invents gains it nothing.
TRUSTED_PROXIES = "127.0.0.1,::1,172.16.0.0/12"
# What would take a container module out of its box: host namespaces, more rights, or a file
# of the host read through another door than `volumes`.
FORBIDDEN_KEYS = (
    "privileged", "network_mode", "pid", "ipc", "uts", "cgroup", "cgroup_parent", "userns_mode",
    "cap_add", "devices", "device_cgroup_rules", "sysctls", "group_add", "volumes_from",
    "extends", "env_file", "secrets", "configs", "build",
)  # fmt: skip
ROOT_USER = re.compile(r"^(root|0+)(:.*)?$")
HOST_ROOT = "SKYLOFT_HOST_ROOT"  # in the core's environment: where the root is on the host
MODULES_LABEL = "org.skyloft.modules"
# A restore swaps the state directory. A running container would keep the old one mounted
# and write to it: this label changes with the directory, so Compose recreates it.
STATE_LABEL = "org.skyloft.state"
# Compose does not look inside a mounted file: another Caddyfile must recreate Caddy.
CADDY_LABEL = "org.skyloft.caddyfile"


def compose_package(os_release: Path = Path("/etc/os-release")) -> str:
    """Debian and Ubuntu ship the Compose plugin under different names."""
    try:
        text = os_release.read_text(encoding="utf-8")
    except OSError:
        text = ""
    found = re.search(r"^ID=\"?([a-z]+)", text, re.M)
    return "docker-compose-v2" if found and found[1] == "ubuntu" else "docker-compose"


def docker_plan() -> list[str]:
    plugin = compose_package()
    # Debian splits the client from the engine; Ubuntu does not.
    client = "docker-cli " if plugin == "docker-compose" else ""
    return [
        "sudo apt-get update",
        f"sudo apt-get install -y docker.io {client}{plugin}",
        'sudo usermod -aG docker "$USER"   # then restart the machine',
    ]


class DeployError(SkyloftError):
    def __init__(self, path: Path | str, message: str, hint: str | None = None) -> None:
        lines = [f"{path}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


# -- skyloft.toml -------------------------------------------------------------------------


@dataclass(frozen=True)
class InstanceConfig:
    name: str
    hostname: str
    port: int = 8000
    proxy: str = "none"  # plain HTTP, or HTTPS made elsewhere (tailscale serve); or "caddy"
    image: str = IMAGE
    backups: str = "backups"  # relative to the root, or absolute (another disk)
    cache: str | None = None  # another disk for what can be rebuilt; default state/cache
    listen: str = LOOPBACK  # a private address of this machine: LAN or VPN, never public

    @property
    def url(self) -> str:
        if self.proxy == "caddy":
            return f"https://{self.hostname}"
        return f"http://{_bracket(self.listen)}:{self.port}"

    @property
    def addresses(self) -> list[str]:
        """Where ports are published: loopback always, for the health gate and the CLI."""
        return list(dict.fromkeys([LOOPBACK, self.listen]))

    def backup_path(self, root: Path) -> Path:
        path = Path(self.backups)
        return path if path.is_absolute() else root / path

    def cache_path(self, root: Path) -> Path:
        """Same shape as ``backup_path``; the default lives inside the state."""
        path = Path(self.cache or "state/cache")
        return path if path.is_absolute() else root / path

    def render(self) -> str:
        lines = [
            "# Skyloft instance, written by `skyloft init`. Edit, then run `skyloft start`.",
            f"format = {FORMAT}",
            "",
            "[instance]",
            f"name = {json.dumps(self.name)}",
            "# Passkeys are bound to this name: choose the final one, changing it later",
            "# signs every user out of every device.",
            f"hostname = {json.dumps(self.hostname)}",
            "",
            "[server]",
            "# A private address of this machine (LAN, VPN). A public one is refused.",
            f"listen = {json.dumps(self.listen)}",
            f"port = {self.port}",
            f"proxy = {json.dumps(self.proxy)}    # none, or caddy (HTTPS with its own certificate)",
            f"image = {json.dumps(self.image)}",
            *([f"cache = {json.dumps(self.cache)}"] if self.cache else []),
            "",
            "[backup]",
            f"local = {json.dumps(self.backups)}   # another disk is better: 3-2-1",
        ]
        return "\n".join(lines) + "\n"


def _validate(config: InstanceConfig, path: Path | str) -> InstanceConfig:
    if not NAME.match(config.name):
        raise DeployError(path, f"instance.name: '{config.name}' is not kebab-case",
                          "e.g. 'home', 1 to 31 characters")  # fmt: skip
    if is_private(config.listen) is not True:
        raise DeployError(path, f"server.listen: '{config.listen}' is not a private address",
                          "Skyloft is never public: use this machine's LAN or VPN address "
                          "(ip -4 addr), or 127.0.0.1")  # fmt: skip
    if not HOSTNAME.match(config.hostname):
        raise DeployError(path, f"instance.hostname: '{config.hostname}' is not a host name",
                          "the name the browser uses, e.g. skyloft.example.org")  # fmt: skip
    if not 1 <= config.port <= 65535:
        raise DeployError(path, f"server.port: {config.port} is out of range", "1 to 65535")
    if config.proxy not in ("caddy", "none"):
        raise DeployError(path, f"server.proxy: '{config.proxy}' is unknown", "caddy or none")
    if is_private(config.hostname) is False:
        raise DeployError(path, f"instance.hostname: '{config.hostname}' is a public address",
                          "Skyloft is never public: use a private address or name")  # fmt: skip
    return config


def _bracket(address: str) -> str:
    return f"[{address}]" if ":" in address else address


def resolve_host(name: str) -> list[str]:
    try:
        return sorted({str(info[4][0]) for info in socket.getaddrinfo(name, None)})
    except OSError:
        return []  # unknown here: a name only the clients' DNS or hosts file has


def own_address(address: str) -> bool:
    """Whether this machine holds the address: Docker's own message is hard to read."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family) as probe:
            probe.bind((address, 0))
    except OSError:
        return False
    return True


def public_addresses(config: InstanceConfig) -> list[str]:
    """Where the instance's name leads outside the private network; empty is right."""
    return [a for a in resolve_host(config.hostname) if is_private(a) is False]


def exposure_problems(config: InstanceConfig) -> list[str]:
    problems = []
    if found := public_addresses(config):
        problems.append(f"hostname: {config.hostname} leads to a public address "
                        f"({', '.join(found)})\n  hint: point it at {config.listen}, or use the "
                        "machine's VPN name; Skyloft is never public")  # fmt: skip
    if not own_address(config.listen):
        problems.append(f"listen: {config.listen} is not an address of this machine\n"
                        "  hint: `ip -4 addr` lists them; is the VPN up?")  # fmt: skip
    return problems


def load_config(root: Path) -> InstanceConfig:
    path = root / CONFIG
    if not path.is_file():
        raise DeployError(path, "missing", "run `skyloft init` in the deployment root first")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise DeployError(path, f"invalid TOML ({exc})", "fix the line it names") from None
    if data.get("format") != FORMAT:
        raise DeployError(path, f"format: {data.get('format')!r} is not {FORMAT}",
                          "use the Skyloft version that wrote it")  # fmt: skip
    instance, server, backup = (data.get(k, {}) for k in ("instance", "server", "backup"))
    try:
        config = InstanceConfig(
            name=instance["name"],
            hostname=instance["hostname"],
            port=int(server.get("port", 8000)),
            proxy=server.get("proxy", "none"),
            listen=server.get("listen", LOOPBACK),
            image=server.get("image", IMAGE),
            backups=backup.get("local", "backups"),
            cache=server.get("cache") or None,
        )
    except KeyError as exc:
        raise DeployError(path, f"instance.{exc.args[0]}: required",
                          "run `skyloft init` again, or add it") from None  # fmt: skip
    return _validate(config, path)


@dataclass
class InitReport:
    root: Path
    written: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def init_instance(
    root: Path,
    *,
    name: str,
    hostname: str | None = None,
    port: int = 8000,
    proxy: str = "none",
    listen: str = LOOPBACK,
    backups: str = "backups",
    cache: str | None = None,
    image: str | None = None,
    change_hostname: bool = False,
) -> InitReport:
    """Write ``skyloft.toml`` and the empty layout. Safe to run again."""
    path = root / CONFIG
    if hostname is None:  # none given: keep the one in place, else the address itself
        if path.is_file():
            hostname = load_config(root).hostname
        else:
            hostname = "localhost" if listen == LOOPBACK or ":" in listen else listen
    config = _validate(
        InstanceConfig(name, hostname, port, proxy, image or IMAGE, backups, cache, listen),
        path,
    )
    report = InitReport(root)
    if path.is_file():
        old = load_config(root)
        if old.hostname != hostname and not change_hostname:
            raise DeployError(
                path, f"instance.hostname: changing '{old.hostname}' to '{hostname}'",
                "passkeys are bound to the hostname: every user would have to sign in again "
                "on every device. Re-run with --change-hostname if that is intended",
            )  # fmt: skip
        if old.hostname != hostname:
            report.warnings.append(
                f"hostname changed from {old.hostname}: existing passkeys stop working"
            )
    root.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text(encoding="utf-8") != config.render():
        path.write_text(config.render(), encoding="utf-8")
        report.written.append(CONFIG)
    else:
        report.kept.append(CONFIG)
    machines = root / "machines.toml"
    if machines.exists():
        report.kept.append(machines.name)
    else:
        machines.write_text(
            "# Machines and their services; see docs/planning/machines-config.md.\n",
            encoding="utf-8",
        )
        report.written.append(machines.name)
    for directory in ("modules", "state", config.backups):
        target = Path(directory) if Path(directory).is_absolute() else root / directory
        if not target.exists():
            target.mkdir(parents=True, mode=0o700 if directory == "state" else 0o755)
            report.written.append(f"{directory}/")
    if listen != LOOPBACK:
        report.warnings.append(
            f"network: there is no login yet; whoever reaches {listen} owns this instance"
        )
    if not Path(backups).is_absolute():
        report.warnings.append(
            "backups: on the same disk as the instance; point [backup] local at another disk, "
            "and copy them to another machine too (3-2-1)"
        )
    return report


# -- Compose ------------------------------------------------------------------------------


def _fragment(module_id: str, path: Path, user: str, cache: str, state_id: str) -> dict[str, Any]:
    """A container module's compose fragment, checked: nothing that escapes the sandbox."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise DeployError(path, f"unreadable compose fragment ({exc})",
                          "fix the module, or uninstall it") from None  # fmt: skip
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict) or not services:
        raise DeployError(path, "services: none declared", "a fragment declares its services")
    merged: dict[str, Any] = {}
    for name, service in services.items():
        if not isinstance(service, dict):
            raise DeployError(path, f"services.{name}: not a mapping", "see module-format.md")
        for key in FORBIDDEN_KEYS:
            if key in service:
                raise DeployError(path, f"services.{name}.{key}: not allowed",
                                  "container modules run unprivileged on the instance "
                                  "network")  # fmt: skip
        if service.get("ports"):
            raise DeployError(path, f"services.{name}.ports: host ports are not allowed",
                              "the core reaches the service on the internal network; "
                              "drop `ports`")  # fmt: skip
        # No exception by syntax: a path can hide in the long form or in a variable.
        if service.get("volumes"):
            raise DeployError(path, f"services.{name}.volumes: not allowed",
                              "write to /state (kept, in backups) or /cache (can be rebuilt); "
                              "drop `volumes`")  # fmt: skip
        if ROOT_USER.match(str(service.get("user", user)).strip()):
            raise DeployError(path, f"services.{name}.user: root is not allowed",
                              "drop `user`: the container runs as the instance user")  # fmt: skip
        hardened = {
            **service,
            "user": str(service.get("user", user)),
            "read_only": service.get("read_only", True),
            "security_opt": ["no-new-privileges:true"],
            "restart": "unless-stopped",
            "networks": ["skyloft"],
            "volumes": [
                f"./state/modules/{module_id}:/state",
                f"{cache}/modules/{module_id}:/cache",
            ],
            "labels": {"org.skyloft.module": module_id, STATE_LABEL: state_id},
        }
        merged[f"mod-{module_id}-{name}"] = hardened
    return merged


def check_fragment(module_id: str, path: Path) -> None:
    """Refuse at install what ``start`` would refuse: one bad fragment blocks the instance."""
    _fragment(module_id, path, user="1:1", cache="./state/cache", state_id="0")


def _module_user(uid: int, gid: int) -> str:
    """Container modules share the core's identity, so that it can back their state up.
    Never root: a deployment run by root gives them the image's unprivileged user."""
    return f"{uid}:{gid}" if uid else "10001:10001"


def container_modules(root: Path) -> list[tuple[str, Path]]:
    """Installed container modules from the lock, with their compose fragment."""
    from skyloft.core.lockfile import Lockfile
    from skyloft.core.manifest import load_manifest

    found = []
    for module_id in sorted(Lockfile.load(root / "skyloft.lock").modules):
        manifest_path = root / "modules" / module_id / "module.toml"
        if not manifest_path.is_file():
            continue  # drift is reported by the preflight
        manifest, _warnings = load_manifest(manifest_path)
        if manifest.entry.runtime == "container" and manifest.entry.compose:
            found.append((module_id, manifest_path.parent / manifest.entry.compose))
    return found


def _module_directories(root: Path, config: InstanceConfig, uid: int, gid: int) -> None:
    """Create what containers mount. Docker would create it as root, and nobody could write."""
    owner = _module_user(uid, gid).split(":")
    for module_id, _fragment_path in container_modules(root):
        for base in (root / "state", config.cache_path(root)):
            target = base / "modules" / module_id
            if target.is_dir():
                continue
            target.mkdir(parents=True)
            if uid == 0 and os.geteuid() == 0:
                os.chown(target, int(owner[0]), int(owner[1]))


def render_compose(
    root: Path, config: InstanceConfig, uid: int, gid: int, host_root: Path | None = None
) -> str:
    """The whole deployment: core, optional Caddy, container modules from the lock.

    ``host_root`` is where the root lives on the host, when ``root`` is its mount point in
    the core's container.
    """
    from skyloft.core.lockfile import Lockfile

    host_root = host_root or root
    backups = config.backup_path(host_root)
    cache = config.cache_path(host_root)
    core: dict[str, Any] = {
        "image": config.image,
        "restart": "unless-stopped",
        "user": f"{uid}:{gid}",
        "environment": {
            "SKYLOFT_HOME": "/data",
            "SKYLOFT_TRUSTED_PROXIES": TRUSTED_PROXIES,
            HOST_ROOT: str(host_root),
        },
        "volumes": ["./:/data"],
        # Behind Caddy, only Caddy is reachable from the network.
        "ports": [
            f"{_bracket(address)}:{config.port}:8000"
            for address in (config.addresses if config.proxy == "none" else [LOOPBACK])
        ],
        "networks": ["skyloft"],
        "security_opt": ["no-new-privileges:true"],
        # Modules load at boot: another lock makes Compose recreate the core.
        "labels": {MODULES_LABEL: Lockfile.load(root / "skyloft.lock").digest},
    }
    if not backups.is_relative_to(host_root):
        core["volumes"].append(f"{backups}:/backups")
        core["environment"]["SKYLOFT_BACKUP_DIR"] = "/backups"
    inside = cache.is_relative_to(host_root)
    cache_source = f"./{cache.relative_to(host_root)}" if inside else str(cache)
    if not inside:
        core["volumes"].append(f"{cache}:/cache")
        core["environment"]["SKYLOFT_CACHE_DIR"] = "/cache"
    services: dict[str, Any] = {"skyloft": core}
    if config.proxy == "caddy":
        services["caddy"] = {
            "image": "caddy:2",
            "restart": "unless-stopped",
            "ports": [
                f"{_bracket(address)}:{port}"
                for address in config.addresses
                for port in ("80:80", "443:443", "443:443/udp")
            ],
            "volumes": [f"./{CADDYFILE}:/etc/caddy/Caddyfile:ro", "caddy-data:/data"],
            "networks": ["skyloft"],
            "depends_on": ["skyloft"],
            "labels": {CADDY_LABEL: hashlib.sha256(render_caddyfile(config).encode()).hexdigest()},
        }
    state = root / "state"
    state_id = str(state.stat().st_ino) if state.is_dir() else "0"
    for module_id, path in container_modules(root):
        fragment = _fragment(module_id, path, _module_user(uid, gid), cache_source, state_id)
        clash = set(fragment) & set(services)
        if clash:
            raise DeployError(path, f"service name {sorted(clash)} already used",
                              "rename the service in the fragment")  # fmt: skip
        services.update(fragment)
    document: dict[str, Any] = {
        "name": f"skyloft-{config.name}",
        "services": services,
        "networks": {"skyloft": {}},
    }
    if config.proxy == "caddy":
        document["volumes"] = {"caddy-data": {}}
    header = (
        f"# Generated by `skyloft start` {__version__} from skyloft.toml and skyloft.lock.\n"
        "# Do not edit: change those, then run it again.\n"
    )
    return header + yaml.safe_dump(document, sort_keys=False, default_flow_style=False)


@dataclass
class DeploymentState:
    """What ``start`` generated, compared with what this core would generate now."""

    changes: list[str] = field(default_factory=list)
    root: str = ""  # on the host
    generated_by: str | None = None

    @property
    def command(self) -> str:
        outdated = self.generated_by is not None and self.generated_by != __version__
        steps = [f"cd {shlex.quote(self.root)}", *(["uv tool upgrade skyloft"] if outdated else [])]
        return " && ".join([*steps, "skyloft start"])

    def to_dict(self) -> dict[str, Any]:
        return {"changes": self.changes, "command": self.command if self.changes else None}


def deployment_state(root: Path) -> DeploymentState | None:
    """``None`` when the instance was not deployed by ``start``. Reads files, runs nothing.

    Works on the host and in the core's container. The modules label is left out: it says
    when to recreate the core, not that a file is missing something.
    """
    path = root / COMPOSE
    if not path.is_file():
        return None
    state = DeploymentState(root=str(root))
    try:
        text = path.read_text(encoding="utf-8")
        found = yaml.safe_load(text)
        services = dict(found["services"])
        core = services["skyloft"]
        uid, gid = (int(part) for part in str(core["user"]).split(":"))
        host_root = Path(core["environment"].get(HOST_ROOT, root))
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError):
        state.changes.append(f"{COMPOSE}: not a file `skyloft start` wrote")
        return state
    state.root = str(host_root)
    version = re.match(r"# Generated by `skyloft start` (\S+)", text)
    state.generated_by = version[1] if version else "unknown"
    try:
        config = load_config(root)
        wanted = yaml.safe_load(render_compose(root, config, uid, gid, host_root))
    except SkyloftError as exc:
        state.changes.append(str(exc).splitlines()[0])
        return state

    for name in sorted({*services, *wanted["services"]}):
        old, new = services.get(name), wanted["services"].get(name)
        if old is None:
            state.changes.append(f"service {name}: not created yet")
        elif new is None:
            state.changes.append(f"service {name}: no longer needed")
        else:
            keys = [k for k in sorted({*old, *new}) if old.get(k) != new.get(k)]
            if name in ("skyloft", "caddy") and "labels" in keys:  # said better elsewhere
                keys.remove("labels")
            if keys:
                state.changes.append(f"service {name}: {', '.join(keys)} changed")
    if config.proxy == "caddy":
        caddyfile = root / CADDYFILE
        if not caddyfile.is_file() or caddyfile.read_text("utf-8") != render_caddyfile(config):
            state.changes.append(f"{CADDYFILE}: changed")
    return state


def render_caddyfile(config: InstanceConfig) -> str:
    return (
        "# Generated by `skyloft start`. No public authority can check a private name:\n"
        "# Caddy signs the certificate itself. docs/guides/deploy.md: trust it once.\n"
        # A browser given an address, not a name, does not say which site it wants.
        f"{{\n\tdefault_sni {config.hostname}\n}}\n"
        f"{config.hostname} {{\n"
        "\ttls internal\n"
        "\tencode zstd gzip\n"
        "\treverse_proxy skyloft:8000\n"
        "}\n"
    )


# -- running ------------------------------------------------------------------------------


class Runner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]: ...


def system_runner(
    argv: Sequence[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    if shutil.which(argv[0]) is None:
        return subprocess.CompletedProcess(list(argv), 127, "", f"{argv[0]}: not found")
    return subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, check=False)


def health(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # loopback only
            return response.status == 200
    except OSError:
        return False


@dataclass
class StartReport:
    steps: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    url: str = ""
    dry_run: bool = False


def _same_name_elsewhere(root: Path, runner: Runner) -> list[str]:
    """Compose tells instances apart by name only: it would replace the other's containers."""
    name = load_config(root).name
    label = "com.docker.compose.project"
    done = runner(["docker", "ps", "-a", "--filter", f"label={label}=skyloft-{name}",
                   "--format", f'{{{{.Label "{label}.working_dir"}}}}'])  # fmt: skip
    others = {Path(line) for line in done.stdout.splitlines() if line} - {root.resolve()}
    return [
        f"name: another instance on this machine is already called {name!r}: {other}\n"
        f"  hint: give this one its own [instance] name in {CONFIG}"
        for other in sorted(others)
        if (other / CONFIG).is_file()
        and other.resolve() != root.resolve()
        and load_config(other).name == name  # renamed since: what is left is not in use
    ]


def preflight(root: Path, runner: Runner) -> list[str]:
    """Problems that stop ``start``, each with its fix; empty when ready."""
    from skyloft.core.lockfile import LockError, Lockfile, drift

    problems = []
    docker = runner(["docker", "version", "--format", "{{.Server.Version}}"])
    if docker.returncode == 127:
        problems.append("docker: not installed\n  plan (needs sudo):\n    " +
                        "\n    ".join(docker_plan()))  # fmt: skip
    elif docker.returncode != 0:
        problems.append(
            f"docker: the daemon does not answer ({docker.stderr.strip() or 'no output'})\n"
            "  hint: sudo systemctl start docker; join the docker group, then "
            "restart the machine (services keep the groups they started with)"
        )
    elif runner(["docker", "compose", "version"]).returncode != 0:
        problems.append("docker compose: plugin missing\n  hint: sudo apt-get install -y "
                        f"{compose_package()}")  # fmt: skip
    else:
        problems += _same_name_elsewhere(root, runner)
    try:
        found = drift(Lockfile.load(root / "skyloft.lock"), root / "modules")
    except LockError as exc:
        problems.append(str(exc))
    else:
        problems += [f"lock drift: {item}\n  hint: reinstall the module, or `skyloft lock`"
                     for item in found]  # fmt: skip
    return problems


def _write(path: Path, text: str, report: StartReport, dry_run: bool) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        report.steps.append(f"{path.name}: unchanged")
        return
    report.changed.append(path.name)
    report.steps.append(f"{path.name}: {'would write' if dry_run else 'written'}")
    if not dry_run:
        path.write_text(text, encoding="utf-8")


def start_instance(
    root: Path,
    *,
    runner: Runner | None = None,
    dry_run: bool = False,
    probe: Callable[[str], bool] = health,
    gate_seconds: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
    uid: int | None = None,
    gid: int | None = None,
) -> StartReport:
    runner = runner or system_runner  # looked up at call time: tests swap it
    config = load_config(root)
    report = StartReport(url=config.url, dry_run=dry_run)
    problems = preflight(root, runner) + exposure_problems(config)
    if problems:
        raise DeployError(root, "preflight failed\n" + "\n".join(problems),
                          "fix the lines above, then run `skyloft start` again")  # fmt: skip
    report.steps.append("preflight: docker, compose, lock and private network ok")
    uid = os.getuid() if uid is None else uid
    gid = os.getgid() if gid is None else gid
    _write(root / COMPOSE, render_compose(root, config, uid, gid), report, dry_run)
    if config.proxy == "caddy":
        _write(root / CADDYFILE, render_caddyfile(config), report, dry_run)
    units = root / "systemd"
    if not dry_run:
        config.cache_path(root).mkdir(parents=True, exist_ok=True)
        _module_directories(root, config, uid, gid)
        units.mkdir(exist_ok=True)
    skyloft_bin = shutil.which("skyloft") or "skyloft"
    for name, text in render_updater_units(root, skyloft_bin).items():
        _write(units / name, text, report, dry_run)
    compose = ["docker", "compose", "-f", COMPOSE]
    for argv, label in (([*compose, "pull", "--quiet", "--ignore-pull-failures"], "pull"), ([*compose, "up", "-d",
                        "--remove-orphans"], "up -d")):  # fmt: skip
        if dry_run:
            report.steps.append(f"would run: {' '.join(argv)}")
            continue
        done = runner(argv, cwd=root)
        if done.returncode != 0:
            raise DeployError(root / COMPOSE, f"`docker compose {label}` failed: "
                              f"{(done.stderr or done.stdout).strip()[-500:]}",
                              "read the message above; `skyloft doctor` checks the host")  # fmt: skip
        report.steps.append(f"compose {label}: ok")
    if dry_run:
        report.steps.append(f"would wait for http://127.0.0.1:{config.port}/api/health")
        return report
    target = f"http://127.0.0.1:{config.port}/api/health"
    deadline = time.monotonic() + gate_seconds
    while not probe(target):
        if time.monotonic() > deadline:
            logs = runner([*compose, "logs", "--tail", "50", "skyloft"], cwd=root)
            raise DeployError(target, f"not healthy after {int(gate_seconds)} s\n"
                              f"{logs.stdout.strip()}",
                              "the core's last log lines are above; fix, then run "
                              "`skyloft start` again")  # fmt: skip
        sleep(1.0)
    report.steps.append("health gate: ok")
    return report


def compose_rows(root: Path, runner: Runner) -> list[dict[str, Any]] | None:
    """The deployment's containers, stopped ones included; ``None`` when Docker refuses."""
    argv = ["docker", "compose", "-f", COMPOSE, "ps", "--all", "--format", "json"]
    done = runner(argv, cwd=root)
    if done.returncode != 0:
        return None
    rows: list[dict[str, Any]] = []
    for line in filter(None, map(str.strip, done.stdout.splitlines())):
        found = json.loads(line)  # one object per line, or one array in older versions
        rows.extend(found if isinstance(found, list) else [found])
    return rows


def container_ok(row: dict[str, Any]) -> bool:
    return row.get("State") == "running" and row.get("Health") != "unhealthy"


def stop_instance(root: Path, *, runner: Runner | None = None) -> None:
    """Stop every container of the instance. They and the data stay: ``start`` resumes."""
    load_config(root)
    if not (root / COMPOSE).is_file():
        raise DeployError(root / COMPOSE, "missing", "nothing to stop: `skyloft start` never ran")
    done = (runner or system_runner)(["docker", "compose", "-f", COMPOSE, "stop"], cwd=root)
    if done.returncode != 0:
        raise DeployError(root / COMPOSE, "`docker compose stop` failed: "
                          f"{(done.stderr or done.stdout).strip()[-500:]}",
                          "`skyloft doctor` checks Docker")  # fmt: skip


@dataclass
class UninstallReport:
    removed: list[str] = field(default_factory=list)
    left: list[Path] = field(default_factory=list)  # in the root, or on another disk


GENERATED = (COMPOSE, CADDYFILE)
# What `init`, `start` and the module commands write: nothing else is ever deleted.
OWNED = ("state", "modules", "skyloft.lock", "machines.toml", "trust.toml", CONFIG)


def _remove(path: Path, report: UninstallReport) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
        else:
            return
    except OSError as exc:
        raise DeployError(path, f"cannot delete it: {exc.strerror or exc}",
                          "fix that, then run `skyloft uninstall` again") from None  # fmt: skip
    report.removed.append(path.name)


def _unlink_updater(root: Path, runner: Runner, report: UninstallReport) -> None:
    """Disable the update service, only if it is this instance's."""
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    # Only the watcher runs; systemd refuses to stop the service once its link is gone.
    linked = [
        [*options, name]
        for options, name in ((["--now"], "skyloft-updater.path"), ([], "skyloft-updater.service"))
        if (config_home / "systemd/user" / name).resolve() == (root / "systemd" / name).resolve()
    ]
    if not linked:
        return
    for options in linked:
        argv = ["systemctl", "--user", "disable", *options]
        done = runner(argv)
        if done.returncode != 0:
            raise DeployError(options[-1], f"cannot disable it: {done.stderr.strip()[-300:]}",
                              f"{' '.join(argv)}, then run this again")  # fmt: skip
    report.removed.append("update service")


def uninstall_instance(
    root: Path,
    *,
    purge: bool = False,
    runner: Runner | None = None,
    probe: Callable[[str], bool] = health,
) -> UninstallReport:
    """Remove what ``start`` made. The data stays unless ``purge``; backups always stay."""
    runner = runner or system_runner
    config = load_config(root)
    backups = config.backup_path(root).resolve()
    if purge and any(backups.is_relative_to((root / name).resolve()) for name in OWNED):
        raise DeployError(backups, "the backups are inside what --purge deletes",
                          "move them elsewhere first")  # fmt: skip
    report = UninstallReport()
    if (root / COMPOSE).is_file():
        # The volume only holds Caddy's certificates: devices trust them, so keep them too.
        argv = ["docker", "compose", "-f", COMPOSE, "down", "--remove-orphans"]
        done = runner([*argv, *(["--volumes"] if purge else [])], cwd=root)
        if done.returncode != 0:
            raise DeployError(root / COMPOSE, "`docker compose down` failed, nothing was deleted: "
                              f"{(done.stderr or done.stdout).strip()[-500:]}",
                              "`skyloft doctor` checks Docker")  # fmt: skip
        report.removed.append("containers")
    elif purge and config.proxy == "caddy":
        # An earlier uninstall kept it. Docker refuses when another instance uses it.
        runner(["docker", "volume", "rm", "--force", f"skyloft-{config.name}_caddy-data"])
    if purge and probe(f"http://{LOOPBACK}:{config.port}/api/health"):
        raise DeployError(root, f"a core still answers on {LOOPBACK}:{config.port}",
                          "stop it first: its data would vanish under it")  # fmt: skip
    _unlink_updater(root, runner, report)
    for name in GENERATED:
        _remove(root / name, report)
    _remove(root / "systemd", report)
    if purge:
        cache = config.cache_path(root)
        for name in OWNED:  # the settings last: a failure can be run again
            _remove(root / name, report)
        if cache.is_dir():
            report.left.append(cache)
        # Never a file this command does not know, and an empty folder says nothing.
        if backups.is_dir() and backups.is_relative_to(root) and not any(backups.iterdir()):
            backups.rmdir()
        elif backups.is_dir() and not backups.is_relative_to(root):
            report.left.append(backups)
        entries = sorted(root.iterdir())
        report.left += [entry for entry in entries if entry not in report.left]
        if not entries:
            root.rmdir()
    return report


def restart_instance(root: Path, *, runner: Runner | None = None, **options: Any) -> StartReport:
    """Stop, then start; nothing stops when ``start`` could not bring it back."""
    start_instance(root, runner=runner, dry_run=True)
    stop_instance(root, runner=runner)
    return start_instance(root, runner=runner, **options)


def show_logs(
    root: Path, *, tail: int = 100, follow: bool = False, everything: bool = False
) -> int:
    """Hand the terminal to ``docker compose logs``; its exit code."""
    if not (root / COMPOSE).is_file():
        raise DeployError(root / COMPOSE, "missing", "no log yet: run `skyloft start` first")
    if shutil.which("docker") is None:
        raise DeployError("docker", "not installed", "`skyloft start` prints the commands")
    argv = ["docker", "compose", "-f", COMPOSE, "logs", "--tail", str(tail)]
    argv += [*(["--follow"] if follow else []), *([] if everything else ["skyloft"])]
    try:
        return subprocess.run(argv, cwd=root, check=False).returncode
    except KeyboardInterrupt:
        return 0


def core_version(url: str, timeout: float = 3.0) -> str | None:
    """The version answering on ``/api/health``, or ``None``."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # loopback only
            return str(json.loads(response.read())["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


@dataclass
class InstanceStatus:
    """``running``, ``degraded``, ``stopped``, ``not started`` or ``unknown`` (no Docker)."""

    name: str
    state: str
    url: str
    port: int
    core: str | None = None  # version, when it answers
    containers: list[dict[str, str]] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)  # `start` would apply them


def instance_status(
    root: Path,
    *,
    runner: Runner | None = None,
    version: Callable[[str], str | None] | None = None,
) -> InstanceStatus:
    """What runs now. Changes nothing; ``doctor`` is the one that looks for causes."""
    from skyloft.core.lockfile import Lockfile

    config = load_config(root)
    status = InstanceStatus(config.name, "not started", config.url, config.port)
    deployment = deployment_state(root)
    if deployment is None:
        return status
    status.core = (version or core_version)(f"http://127.0.0.1:{config.port}/api/health")
    status.changes = deployment.changes
    rows = compose_rows(root, runner or system_runner)
    if rows is None:
        status.state = "unknown"
        return status
    status.containers = [
        {"service": str(row.get("Service")), "state": str(row.get("State")),
         "health": str(row.get("Health") or "")}
        for row in rows
    ]  # fmt: skip
    if not any(row.get("State") == "running" for row in rows):
        status.state = "stopped"
    elif status.core and all(map(container_ok, rows)):
        status.state = "running"
    else:
        status.state = "degraded"
    # A Python module adds no container: only the label tells that the core predates it.
    services = (yaml.safe_load((root / COMPOSE).read_text("utf-8")) or {}).get("services") or {}
    labels = (services.get("skyloft") or {}).get("labels") or {}
    with contextlib.suppress(SkyloftError):  # a broken lock is already in `changes`
        if labels.get(MODULES_LABEL) != Lockfile.load(root / "skyloft.lock").digest:
            status.changes.append("modules: changed since the last start")
    return status


def module_services(root: Path, module_id: str) -> list[str]:
    """The compose services ``start`` generated for a container module."""
    path = root / COMPOSE
    if not path.is_file():
        raise DeployError(path, "missing", "run `skyloft start` first")
    services = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services", {})
    found = [
        name
        for name, service in services.items()
        if (service.get("labels") or {}).get("org.skyloft.module") == module_id
    ]
    if not found:
        raise DeployError(path, f"module '{module_id}' has no container here",
                          "only container modules have one; after installing, run `skyloft start`")  # fmt: skip
    return found


def module_compose(root: Path, module_id: str, action: str, *extra: str,
                   runner: Runner | None = None) -> subprocess.CompletedProcess[str]:  # fmt: skip
    """``docker compose <action>`` on a container module's services only (start, stop,
    restart, logs). The core keeps running: container modules need no restart of it."""
    runner = runner or system_runner
    services = module_services(root, module_id)
    return runner(["docker", "compose", "-f", COMPOSE, action, *extra, *services], cwd=root)


# -- instance update from the shell (P08-10) ----------------------------------------------
# The browser never runs anything on the host. An admin's request is a file in the
# deployment root; a systemd path unit on the host notices it and runs
# `skyloft update --from-request` as the operator: snapshot, new image, `start` with its
# health gate, and on failure the previous image and the snapshot back.

REQUEST = "update-request.json"
STATUS = "update-status.json"
VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.-]+)?$")


def image_for(image: str, version: str) -> str:
    """The image of another release. One built from a clone (`skyloft:local`) has no other
    release: the published image takes over."""
    if image == LOCAL_IMAGE:
        image = IMAGE
    repository = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    return f"{repository}:v{version}"


def _write_json(path: Path, data: dict[str, Any]) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)  # atomic: the path unit never sees half a file


def update_status(root: Path) -> dict[str, Any]:
    path = root / STATUS
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    if (root / REQUEST).is_file():
        return {"state": "pending", **json.loads((root / REQUEST).read_text(encoding="utf-8"))}
    return {"state": "idle"}


def request_update(root: Path, version: str, requested_by: str, current: str) -> dict[str, Any]:
    """Queue an update for the host side. Raises DeployError with a code-like message."""
    from packaging.version import InvalidVersion, Version

    if not (root / COMPOSE).is_file():
        raise DeployError("update", "this instance was not deployed with `skyloft start`",
                          "update it the way it was installed (uv tool upgrade skyloft)")  # fmt: skip
    if not VERSION.match(version):
        raise DeployError("update", f"version: '{version}' is not a release number",
                          "e.g. 1.0.1, as listed in the release notes")  # fmt: skip
    try:
        if Version(version) <= Version(current):
            raise DeployError("update", f"version: {version} is not newer than {current}",
                              "going back is a restore: skyloft restore <pre-update snapshot>")  # fmt: skip
    except InvalidVersion:
        pass
    status = update_status(root)
    if status["state"] in ("pending", "running"):
        raise DeployError("update", f"an update is already {status['state']}",
                          "wait for it; its progress is on the system page")  # fmt: skip
    request = {"version": version, "requested_by": requested_by,
               "requested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}  # fmt: skip
    (root / STATUS).unlink(missing_ok=True)
    _write_json(root / REQUEST, request)
    return {"state": "pending", **request}


def _no_image_here(image: str) -> list[str]:
    if image.startswith(IMAGE.rsplit(":", 1)[0]) and platform.machine() not in ("x86_64", "AMD64"):
        return [
            f"the published image does not run on this processor ({platform.machine()})\n"
            "  hint: update from a clone: git pull && ./install.sh"
        ]
    return []


def run_update(
    root: Path,
    version: str,
    *,
    runner: Runner | None = None,
    probe: Callable[[str], bool] = health,
    gate_seconds: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
    uid: int | None = None,
    gid: int | None = None,
) -> dict[str, Any]:
    """Snapshot → new image → start (health gate). On failure: old image, snapshot, start."""
    from skyloft.core.backup import restore, snapshot

    runner = runner or system_runner
    config = load_config(root)
    old_image, new_image = config.image, image_for(config.image, version)
    status: dict[str, Any] = {"state": "running", "version": version, "from": old_image,
                              "to": new_image, "steps": []}  # fmt: skip

    def step(text: str) -> None:
        status["steps"].append(text)
        _write_json(root / STATUS, status)

    def with_image(image: str) -> None:
        text = (root / CONFIG).read_text(encoding="utf-8")
        line = re.compile(r"^image\s*=.*$", re.M)
        replacement = f"image = {json.dumps(image)}"
        new = line.sub(replacement, text) if line.search(text) else text.replace(
            "[server]\n", f"[server]\n{replacement}\n", 1)  # fmt: skip
        (root / CONFIG).write_text(new, encoding="utf-8")

    step(f"update to {version} started")
    # Before anything changes: if Docker refuses us, a rollback could not work either.
    problems = preflight(root, runner) + exposure_problems(config) + _no_image_here(new_image)
    if problems:
        status["state"] = "failed"
        status["error"] = "; ".join(problem.splitlines()[0] for problem in problems)
        for problem in problems:
            step(" ".join(problem.split()))
        step(f"nothing was changed: still on {old_image}")
        return status
    snap = snapshot(root / "state", config.backup_path(root), reason=f"pre-update {version}")
    step(f"snapshot {snap.id}")
    with_image(new_image)
    try:
        start_instance(root, runner=runner, probe=probe, gate_seconds=gate_seconds, sleep=sleep,
             uid=uid, gid=gid)  # fmt: skip
    except SkyloftError as exc:
        status["error"] = str(exc).splitlines()[0]
        step(f"failed: {status['error']}; rolling back")
        with_image(old_image)
        # Every container: a module still writing would keep the state being replaced.
        stopped = runner(["docker", "compose", "-f", COMPOSE, "stop"], cwd=root)
        if stopped.returncode != 0:  # never swap the state under running containers
            status["state"] = "failed"
            step(f"the containers do not stop: {(stopped.stderr or stopped.stdout).strip()[-300:]}")
            step(f"state left as it is; `skyloft stop`, `skyloft restore {snap.path.name}`, "
                 "then `skyloft start`")  # fmt: skip
            return status
        restore(snap.path, root / "state", modules_root=root / "modules")
        step(f"state restored from {snap.id}")
        try:
            start_instance(root, runner=runner, probe=probe, gate_seconds=gate_seconds, sleep=sleep,
                 uid=uid, gid=gid)  # fmt: skip
        except SkyloftError as again:
            status["state"] = "failed"
            step(f"rollback did not come up: {str(again).splitlines()[0]}; "
                 "run `skyloft start` on the host and read `skyloft doctor`")  # fmt: skip
            return status
        status["state"] = "rolled_back"
        step(f"back on {old_image}")
        return status
    status["state"] = "done"
    step(f"running {new_image}")
    return status


def render_updater_units(root: Path, skyloft_bin: str) -> dict[str, str]:
    """systemd (user) units: the path unit fires when an update request appears."""
    return {
        "skyloft-updater.path": (
            "[Unit]\nDescription=Skyloft: watch for an update requested from the shell\n\n"
            f"[Path]\nPathExists={root / REQUEST}\nUnit=skyloft-updater.service\n\n"
            "[Install]\nWantedBy=default.target\n"
        ),
        "skyloft-updater.service": (
            "[Unit]\nDescription=Skyloft: update the instance (requested from the shell)\n\n"
            f"[Service]\nType=oneshot\nWorkingDirectory={root}\n"
            f"Environment=SKYLOFT_HOME={root}\n"
            f"ExecStart={skyloft_bin} update --from-request --dir {root}\n"
        ),
    }
