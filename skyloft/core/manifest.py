"""``module.toml`` parsing and validation.

The manifest is the only contract between the core and a module at install time. It is
validated with pydantic and errors are rewritten into :class:`ManifestError` so a module
author sees a field and a hint instead of a stack trace.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from skyloft import MODULE_API, SDK_VERSION, __version__
from skyloft.contracts import CONTRACTS, default_range, default_version, parse_ref
from skyloft.core.errors import ManifestError

SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
KEBAB = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
CARET = re.compile(r"^\^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def normalize_sdk(value: str) -> str:
    """Accept ``^1.2`` (semver caret) and translate it to a PEP 440 range.

    Module versions are semver, so authors expect caret ranges. The core evaluates them
    with ``packaging``, hence the translation. PEP 440 ranges are accepted unchanged.
    """
    value = value.strip()
    if not value.startswith("^"):
        return value

    match = CARET.match(value)
    if not match:
        raise ValueError(f"invalid caret range {value!r}: expected ^MAJOR[.MINOR[.PATCH]]")

    major, minor, patch = match.groups()
    lower = ".".join(part for part in (major, minor, patch) if part is not None)
    if major != "0":
        upper = f"{int(major) + 1}.0.0"
    elif minor and minor != "0":
        upper = f"0.{int(minor) + 1}.0"
    elif patch:
        upper = f"0.0.{int(patch) + 1}"
    else:
        upper = "1.0.0"
    return f">={lower},<{upper}"


KNOWN_CONTRACTS = frozenset(CONTRACTS)

SHARED_REQUIRED = ("react", "react-dom", "@skyloft/sdk")

Role = Literal["guest", "member", "admin", "owner"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModuleInfo(_Strict):
    id: str
    name: str
    version: str
    api: str | int = MODULE_API
    sdk: str = "^1.0"
    description: str = ""
    license: str | None = None
    homepage: str | None = None

    @field_validator("id")
    @classmethod
    def _kebab(cls, value: str) -> str:
        if not KEBAB.match(value):
            raise ValueError("must be kebab-case, e.g. 'devices' or 'home-dashboard'")
        return value

    @field_validator("version")
    @classmethod
    def _semver(cls, value: str) -> str:
        if not SEMVER.match(value):
            raise ValueError("must be semver, e.g. '0.1.0'")
        try:
            Version(value)
        except InvalidVersion as exc:  # pragma: no cover - regex already guards this
            raise ValueError(str(exc)) from exc
        return value

    @field_validator("api", mode="before")
    @classmethod
    def _api(cls, value: str | int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("must be an integer module API version, e.g. 1") from exc

    @field_validator("sdk")
    @classmethod
    def _sdk(cls, value: str) -> str:
        try:
            SpecifierSet(normalize_sdk(value))
        except (InvalidSpecifier, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        return value


class EntryInfo(_Strict):
    runtime: Literal["python", "container"] = "python"
    backend: str | None = None
    health: str | None = None
    provider: str | None = None
    compose: str | None = None
    # Container only: "<service>:<port>" in the compose fragment, proxied at /api/m/<id>/.
    upstream: str | None = None
    # PEP 508 requirements, installed into the module's own venv (modules/<id>/.venv).
    dependencies: list[str] = Field(default_factory=list)

    @field_validator("dependencies")
    @classmethod
    def _pep508(cls, value: list[str]) -> list[str]:
        from packaging.requirements import InvalidRequirement, Requirement

        for item in value:
            try:
                Requirement(item)
            except InvalidRequirement as exc:
                raise ValueError(f"'{item}' is not a PEP 508 requirement ({exc})") from None
        return value


def _split_refs(raw: Any, default: Any) -> Any:
    """``["devices.inventory@^1.0"]`` → names in ``contracts``, versions in ``versions``."""
    if not isinstance(raw, dict) or not isinstance(raw.get("contracts"), list):
        return raw
    names, versions = [], {}
    for ref in raw["contracts"]:
        if not isinstance(ref, str):
            return raw  # let field validation report the type
        name, version = parse_ref(ref)
        names.append(name)
        versions[name] = version or default(name)
    return {**raw, "contracts": names, "versions": versions}


class Provides(_Strict):
    contracts: list[str] = Field(default_factory=list)
    # contract → version implemented; from "name@1.0", else the contract's current version.
    versions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _refs(cls, raw: Any) -> Any:
        return _split_refs(raw, default_version)


class Requires(_Strict):
    contracts: list[str] = Field(default_factory=list)
    skyloft: str | None = None
    # contract → accepted range; from "name@^1.0", else ^<current major>.0.
    versions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _refs(cls, raw: Any) -> Any:
        return _split_refs(raw, default_range)

    @field_validator("skyloft")
    @classmethod
    def _core_range(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                SpecifierSet(normalize_sdk(value))
            except InvalidSpecifier as exc:
                raise ValueError(f"invalid version range {value!r}: {exc}") from exc
        return value


class Permissions(_Strict):
    secrets: list[str] = Field(default_factory=list)
    net: list[str] = Field(default_factory=list)
    fs: list[str] = Field(default_factory=list)
    exec: list[str] = Field(default_factory=list)
    root: bool = False


class TabInfo(_Strict):
    id: str
    label: str
    group: str = "main"
    icon: str | None = None
    order: int = 100
    audience: Role = "member"

    @field_validator("id")
    @classmethod
    def _kebab(cls, value: str) -> str:
        if not KEBAB.match(value):
            raise ValueError("must be kebab-case")
        return value


class UiInfo(_Strict):
    entry: str | None = None
    shared: list[str] = Field(default_factory=list)
    tabs: list[TabInfo] = Field(default_factory=list)


class SettingsInfo(_Strict):
    model_config = ConfigDict(populate_by_name=True)

    file: str = Field(alias="schema")


class ServiceField(_Strict):
    id: str
    label: str
    type: Literal["port", "text", "enum", "bool"] = "text"
    default: str | int | bool | None = None
    required: bool = False


class ServiceSchema(_Strict):
    id: str
    label: str
    scheme: Literal["http", "https", "tcp", "udp"] = "http"
    port: int
    health: str | None = None
    fields: list[ServiceField] = Field(default_factory=list)

    @field_validator("port")
    @classmethod
    def _port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("must be a port between 1 and 65535")
        return value


class JobInfo(_Strict):
    id: str
    timeout: float = 300.0
    attempts: int = 3

    @field_validator("id")
    @classmethod
    def _kebab(cls, value: str) -> str:
        if not KEBAB.match(value):
            raise ValueError("must be kebab-case")
        return value

    @field_validator("timeout")
    @classmethod
    def _timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be a positive number of seconds")
        return value

    @field_validator("attempts")
    @classmethod
    def _attempts(cls, value: int) -> int:
        if not 1 <= value <= 100:
            raise ValueError("must be between 1 and 100")
        return value


class ScheduleInfo(_Strict):
    id: str
    job: str
    cron: str | None = None
    every: int | None = None
    tz: str = "UTC"
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _kebab(cls, value: str) -> str:
        if not KEBAB.match(value):
            raise ValueError("must be kebab-case")
        return value

    @model_validator(mode="after")
    def _one_trigger(self) -> ScheduleInfo:
        from skyloft.core.cron import Cron, CronError, zone_info

        if (self.cron is None) == (self.every is None):
            raise ValueError(f"schedule '{self.id}' needs exactly one of cron or every")
        if self.every is not None and self.every < 1:
            raise ValueError(f"schedule '{self.id}': every must be a positive number of seconds")
        try:
            zone_info(self.tz)
            if self.cron is not None:
                Cron.parse(self.cron)
        except CronError as exc:
            raise ValueError(str(exc).splitlines()[0]) from None
        return self


class PublicInfo(_Strict):
    paths: list[str] = Field(default_factory=list)

    @field_validator("paths")
    @classmethod
    def _paths(cls, value: list[str]) -> list[str]:
        for path in value:
            if not path.startswith("/"):
                raise ValueError(
                    f"public path '{path}' must start with '/' (relative to /api/m/<id>)"
                )
        return value


class ModuleManifest(_Strict):
    module: ModuleInfo
    entry: EntryInfo = Field(default_factory=EntryInfo)
    provides: Provides = Field(default_factory=Provides)
    requires: Requires = Field(default_factory=Requires)
    permissions: Permissions = Field(default_factory=Permissions)
    ui: UiInfo = Field(default_factory=UiInfo)
    settings: SettingsInfo | None = None
    services: list[ServiceSchema] = Field(default_factory=list)
    jobs: list[JobInfo] = Field(default_factory=list)
    schedules: list[ScheduleInfo] = Field(default_factory=list)
    public: PublicInfo = Field(default_factory=PublicInfo)
    access: dict[str, Role] = Field(default_factory=dict)

    # -- derived helpers -------------------------------------------------

    @property
    def id(self) -> str:
        return self.module.id

    @property
    def version(self) -> str:
        return self.module.version

    @property
    def is_python(self) -> bool:
        return self.entry.runtime == "python"

    @property
    def is_container(self) -> bool:
        return self.entry.runtime == "container"

    # -- cross-field rules -----------------------------------------------

    @model_validator(mode="after")
    def _entry_rules(self) -> ModuleManifest:
        if self.entry.runtime == "python" and not self.entry.backend:
            raise ValueError("[entry].backend is required when runtime = 'python'")
        if self.entry.runtime == "container":
            if not self.entry.compose:
                raise ValueError("[entry].compose is required when runtime = 'container'")
            if not self.entry.upstream or not re.match(
                r"^[a-z][a-z0-9-]*:\d{1,5}$", self.entry.upstream
            ):
                raise ValueError(
                    "[entry].upstream is required when runtime = 'container': "
                    "'<service>:<port>' of the compose fragment, e.g. 'app:8080'"
                )
            if self.entry.health and not self.entry.health.startswith("/"):
                raise ValueError("[entry].health of a container module is an HTTP path, '/health'")
            if self.provides.contracts:
                raise ValueError(
                    "[provides].contracts: a container module cannot provide contracts in 1.0 "
                    "(providers run in-process)"
                )
        elif self.entry.upstream:
            raise ValueError("[entry].upstream is only for runtime = 'container'")
        return self

    @model_validator(mode="after")
    def _ui_rules(self) -> ModuleManifest:
        if self.ui.tabs and not self.ui.entry:
            raise ValueError("[ui].entry is required when [ui].tabs is not empty")
        if self.ui.entry:
            missing = [name for name in SHARED_REQUIRED if name not in self.ui.shared]
            if missing:
                raise ValueError(
                    f"[ui].shared must list {missing}: a module bundle may never ship its own "
                    "copy of React or the SDK"
                )
        ids = [tab.id for tab in self.ui.tabs]
        if len(ids) != len(set(ids)):
            raise ValueError("[ui].tabs contains duplicate tab ids")
        return self

    @model_validator(mode="after")
    def _duplicates(self) -> ModuleManifest:
        ids = [service.id for service in self.services]
        if len(ids) != len(set(ids)):
            raise ValueError("services contains duplicate service ids")
        return self

    @model_validator(mode="after")
    def _schedules_name_jobs(self) -> ModuleManifest:
        declared = {job.id for job in self.jobs}
        for schedule in self.schedules:
            if schedule.job not in declared:
                raise ValueError(
                    f"schedule '{schedule.id}' runs job '{schedule.job}', which is not in [[jobs]]"
                )
        ids = [schedule.id for schedule in self.schedules]
        if len(ids) != len(set(ids)):
            raise ValueError("schedules contains duplicate schedule ids")
        return self


def supported_apis(current: int | None = None) -> tuple[int, ...]:
    """The module API majors this core loads: its own and the previous one (N, N-1)."""
    current = MODULE_API if current is None else current
    return tuple(v for v in (current - 1, current) if v > 0)


def check_compat(manifest: ModuleManifest, path: Path) -> list[str]:
    """Refuse a module this core cannot run, saying which side to upgrade; warn on N-1.

    Policy (docs/guides/compatibility.md): minors are additive, a breaking change is a
    major; the core loads module API N and N-1; the SDK range is checked against the SDK
    this core provides.
    """
    api, where = manifest.module.api, str(path)
    supported = supported_apis()
    if api > MODULE_API:
        raise ManifestError(
            where, "module.api", f"module API v{api} is newer than this core's (v{MODULE_API})",
            "upgrade Skyloft, or install a release of the module made for this core",
        )  # fmt: skip
    if api not in supported:
        raise ManifestError(
            where, "module.api",
            f"module API v{api} is no longer supported (this core loads "
            f"{', '.join(f'v{v}' for v in supported)})",
            "install a newer release of the module",
        )  # fmt: skip
    spec = SpecifierSet(normalize_sdk(manifest.module.sdk))
    if not spec.contains(SDK_VERSION, prereleases=True):
        major = Version(SDK_VERSION).major
        too_new = any(
            s.operator in {">=", ">"} and Version(s.version) > Version(SDK_VERSION) for s in spec
        )
        hint = (
            "upgrade Skyloft to an SDK in that range"
            if too_new
            else f'install a release of the module made for SDK ^{major}.0 (sdk = "^{major}.0")'
        )
        raise ManifestError(
            where, "module.sdk",
            f"requires SDK {manifest.module.sdk} but this core provides {SDK_VERSION}", hint,
        )  # fmt: skip
    wanted = manifest.requires.skyloft
    if wanted:
        core = SpecifierSet(normalize_sdk(wanted))
        if not core.contains(__version__, prereleases=True):
            behind = any(
                s.operator in {">=", ">"} and Version(s.version) > Version(__version__)
                for s in core
            )
            raise ManifestError(
                where, "requires.skyloft",
                f"requires Skyloft {wanted} but this core is {__version__}",
                "upgrade Skyloft" if behind else "install a release of the module made for this core",
            )  # fmt: skip
    if api < MODULE_API:
        return [
            f"module API v{api} is the previous major: it still loads, support ends with "
            f'API v{api + 2}; move to sdk "^{Version(SDK_VERSION).major}.0"'
        ]
    return []


def _format_pydantic(error: ValidationError, path: Path) -> ManifestError:
    first = error.errors()[0]
    field = ".".join(str(part) for part in first["loc"]) or "<root>"
    message = first["msg"].removeprefix("Value error, ")
    hints = {
        "extra_forbidden": "remove the unknown key, or check the spelling",
        "missing": "add the required key",
    }
    return ManifestError(str(path), field, message, hints.get(first["type"]))


def load_manifest(path: Path) -> tuple[ModuleManifest, list[str]]:
    """Parse and validate a ``module.toml``. Returns the manifest and warnings."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ManifestError(str(path), "<file>", "module.toml not found") from exc
    except UnicodeDecodeError as exc:
        raise ManifestError(str(path), "<file>", "not valid UTF-8") from exc
    return parse_manifest(text, path)


def parse_manifest_text(text: str, path: Path) -> ModuleManifest:
    """Validate manifest text that is not on disk yet (an artifact being verified)."""
    return parse_manifest(text, path)[0]


def parse_manifest(text: str, path: Path) -> tuple[ModuleManifest, list[str]]:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(
            str(path), "<toml>", str(exc), "check quotes and table headers"
        ) from exc

    try:
        manifest = ModuleManifest.model_validate(raw)
    except ValidationError as exc:
        raise _format_pydantic(exc, path) from exc

    warnings = check_compat(manifest, path)
    for contract in [*manifest.provides.contracts, *manifest.requires.contracts]:
        if contract not in KNOWN_CONTRACTS:
            warnings.append(
                f"unknown contract '{contract}' (known: {', '.join(sorted(KNOWN_CONTRACTS))})"
            )
    for service in manifest.services:
        if service.id in manifest.access:
            warnings.append(f"service id '{service.id}' collides with an [access] permission name")
    return manifest, warnings
