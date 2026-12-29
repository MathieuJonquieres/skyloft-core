"""Runtime configuration.

Every path is derived from ``SKYLOFT_HOME`` so a deployment is relocatable and tests can
build a throwaway instance. Without it, the home is the deployment root around the current
directory: the nearest parent holding ``skyloft.toml`` (as git finds ``.git``), else the
current directory. So ``skyloft <command>`` works anywhere inside the root, which holds
``modules/``, ``state/``, ``skyloft.toml`` and ``skyloft.lock``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_MARKER = "skyloft.toml"


def find_home(start: Path | None = None) -> Path:
    """The nearest directory at or above ``start`` holding ``skyloft.toml``, else ``start``."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / ROOT_MARKER).is_file():
            return candidate
    return here


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SKYLOFT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    home: Path = Field(default_factory=find_home)
    modules_dir: Path | None = None
    state_dir: Path | None = None
    web_dir: Path | None = None
    backup_dir: Path | None = None  # snapshots; never inside state/
    cache_dir: Path | None = None  # what can be rebuilt; default state/cache
    registry_url: str = (
        "https://raw.githubusercontent.com/MathieuJonquieres/skyloft-registry/main/registry.json"
    )
    host: str = "127.0.0.1"
    port: int = 8000
    hostname: str | None = None  # the DNS name the browser uses, when it has one
    log_level: str = "info"
    log_format: str = "text"  # or "json": one object per line
    metrics: bool = False  # /api/system/metrics, Prometheus text; never sent anywhere
    max_body_bytes: int = 10 * 1024**2  # any request body, uploads excepted
    upload_max_bytes: int = 10 * 1024**3  # one resumable upload
    upload_chunk_max_bytes: int = 64 * 1024**2  # one PATCH of an upload
    upload_ttl_hours: float = 24.0  # an unfinished upload expires after this
    public_rate_per_minute: int = 30  # per module and token on [public] routes
    principal_rate_per_minute: int = 600  # per principal on guarded routes
    # Addresses whose X-Forwarded-Proto/Host/For are believed: the reverse proxy only.
    trusted_proxies: str = "127.0.0.1,::1"
    dev: bool = False
    # Container module id → base URL, instead of http://mod-<id>-<service>:<port>; for
    # development and tests (JSON in SKYLOFT_CONTAINER_UPSTREAMS).
    container_upstreams: dict[str, str] = Field(default_factory=dict)

    def _deployed(self, section: str, key: str) -> object | None:
        """What the operator chose in ``skyloft.toml``.

        The container gets its own port and mount points through the environment, which
        wins; a command typed on the host must act on the same instance, so it reads them
        here.
        """
        try:
            data = tomllib.loads((self.home / ROOT_MARKER).read_text(encoding="utf-8"))
            return data.get(section, {}).get(key)
        except (OSError, ValueError, AttributeError):
            return None  # not deployed, or broken: `start` and `doctor` report the file

    def _deployed_path(self, section: str, key: str) -> Path | None:
        value = self._deployed(section, key)
        return self.home / value if isinstance(value, str) and value else None

    @model_validator(mode="after")
    def _deployed_port(self) -> Settings:
        port = self._deployed("server", "port")
        if "port" not in self.model_fields_set and type(port) is int:
            self.port = port
        return self

    @property
    def own_name(self) -> str | None:
        """The one DNS name the core answers to, besides private names and addresses."""
        value = self.hostname or self._deployed("instance", "hostname")
        return value if isinstance(value, str) else None

    @property
    def modules_root(self) -> Path:
        return self.modules_dir or self.home / "modules"

    @property
    def state_root(self) -> Path:
        return self.state_dir or self.home / "state"

    @property
    def trust_path(self) -> Path:
        return self.home / "trust.toml"

    @property
    def cache_root(self) -> Path:
        return self.cache_dir or self._deployed_path("server", "cache") or self.state_root / "cache"

    @property
    def lock_path(self) -> Path:
        return self.home / "skyloft.lock"

    @property
    def machines_path(self) -> Path:
        return self.home / "machines.toml"

    @property
    def backup_root(self) -> Path:
        return self.backup_dir or self._deployed_path("backup", "local") or self.home / "backups"

    @property
    def web_root(self) -> Path:
        if self.web_dir:
            return self.web_dir
        from skyloft.shell import SHELL_DIR

        return SHELL_DIR
