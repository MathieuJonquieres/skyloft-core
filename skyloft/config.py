"""Runtime configuration.

Every path is derived from ``SKYLOFT_HOME`` so a deployment is relocatable and tests can
build a throwaway instance.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SKYLOFT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    home: Path = Field(default_factory=Path.cwd)
    modules_dir: Path | None = None
    state_dir: Path | None = None
    web_dir: Path | None = None
    backup_dir: Path | None = None  # snapshots; never inside state/
    registry_url: str = (
        "https://raw.githubusercontent.com/skyloft-modules/registry/main/registry.json"
    )
    host: str = "127.0.0.1"
    port: int = 8000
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
        return self.state_root / "cache"

    @property
    def lock_path(self) -> Path:
        return self.home / "skyloft.lock"

    @property
    def machines_path(self) -> Path:
        return self.home / "machines.toml"

    @property
    def backup_root(self) -> Path:
        return self.backup_dir or self.home / "backups"

    @property
    def web_root(self) -> Path:
        if self.web_dir:
            return self.web_dir
        from skyloft.shell import SHELL_DIR

        return SHELL_DIR
