"""``skyloft.lock``: the single source of truth for what is installed (ADR-011 §3).

One entry per module: version, provenance, integrity, SDK range, contracts. No ``enabled``
field exists (ADR-009): presence is installation. The file is committed by users, so a
deployment is reproducible from a repository.

Two checks, both run before any install and at boot:

- **tampering**: the file carries a ``checksum`` over its entries. A hand edit (a version
  bumped, a hash replaced) no longer matches and is refused, so the lock can never claim
  something the CLI did not record.
- **drift**: the lock compared with ``modules/`` on disk — a module missing, a module not
  locked, another version, or code changed since it was locked (``tree`` digest).
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from skyloft.core.errors import SkyloftError
from skyloft.core.manifest import ModuleManifest, load_manifest

LOCK_NAME = "skyloft.lock"
FORMAT = 1
# Never part of a module's identity: rebuilt locally, or produced at run time.
SKIP_DIRS = frozenset({".venv", "__pycache__", ".pytest_cache", "node_modules", ".git"})
SKIP_SUFFIXES = (".pyc", ".pyo")


class LockError(SkyloftError):
    def __init__(self, path: Path | str, message: str, hint: str | None = None) -> None:
        lines = [f"{path}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class LockEntry:
    version: str
    source: str
    tree: str
    sdk: str
    sha256: str | None = None  # the signed artifact, when installed from one (P08-02)
    provides: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        if data["sha256"] is None:
            del data["sha256"]
        return data


@dataclass(frozen=True)
class Drift:
    module: str
    kind: str  # missing | unlocked | version | modified | invalid
    message: str

    def __str__(self) -> str:
        return f"{self.module}: {self.message}"


def tree_digest(module_dir: Path) -> str:
    """sha256 over every file's path and content, independent of mtime and walk order."""
    digest = hashlib.sha256()
    for path in sorted(module_dir.rglob("*")):
        relative = path.relative_to(module_dir)
        if any(part in SKIP_DIRS for part in relative.parts) or path.is_dir():
            continue
        if path.name.endswith(SKIP_SUFFIXES):
            continue
        digest.update(relative.as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode() + b"\n")
    return digest.hexdigest()


def entry_for(
    module_dir: Path,
    manifest: ModuleManifest,
    *,
    source: str | None = None,
    artifact_sha256: str | None = None,
) -> LockEntry:
    return LockEntry(
        version=manifest.version,
        source=source or f"local:{module_dir.name}",
        tree=tree_digest(module_dir),
        sdk=manifest.module.sdk,
        sha256=artifact_sha256,
        provides=sorted(manifest.provides.contracts),
        requires=sorted(manifest.requires.contracts),
    )


def _checksum(modules: dict[str, LockEntry]) -> str:
    canonical = json.dumps(
        {name: modules[name].to_dict() for name in sorted(modules)}, sort_keys=True
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _toml_value(value: object) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(value)  # a JSON string literal is a valid TOML basic string


@dataclass
class Lockfile:
    modules: dict[str, LockEntry] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Lockfile:
        """Read and verify. A missing file is an empty lock; an edited one is refused."""
        if not path.exists():
            return cls()
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise LockError(
                path, f"unreadable ({exc})", "restore it from version control"
            ) from None
        if data.get("format") != FORMAT:
            raise LockError(
                path,
                f"format {data.get('format')!r} is not supported (expected {FORMAT})",
                "use the Skyloft version that wrote it",
            )
        try:
            modules = {
                name: LockEntry(**entry) for name, entry in (data.get("modules") or {}).items()
            }
        except TypeError as exc:
            raise LockError(
                path, f"invalid entry ({exc})", "restore it from version control"
            ) from None
        if data.get("checksum") != _checksum(modules):
            raise LockError(
                path,
                "modified outside the Skyloft CLI (checksum mismatch)",
                "revert the edit (git checkout skyloft.lock), or run `skyloft lock` to record "
                "what is installed now",
            )
        return cls(modules)

    @property
    def digest(self) -> str:
        """Identifies this exact set of modules."""
        return _checksum(self.modules)

    def dumps(self) -> str:
        lines = [
            "# skyloft.lock — written by the Skyloft CLI, never by hand. Commit it.",
            f"format = {FORMAT}",
            f'checksum = "{_checksum(self.modules)}"',
        ]
        for name in sorted(self.modules):
            lines += ["", f"[modules.{name}]"]
            lines += [
                f"{key} = {_toml_value(value)}"
                for key, value in self.modules[name].to_dict().items()
            ]
        return "\n".join(lines) + "\n"

    def save(self, path: Path) -> None:
        partial = path.with_name(path.name + ".partial")
        partial.write_text(self.dumps(), encoding="utf-8")
        partial.replace(path)  # atomic: a crash never leaves half a lock

    def set(self, module_id: str, entry: LockEntry) -> None:
        self.modules[module_id] = entry

    def remove(self, module_id: str) -> None:
        self.modules.pop(module_id, None)


def module_drift(module_id: str, module_dir: Path, entry: LockEntry | None) -> list[Drift]:
    if entry is None:
        return [Drift(module_id, "unlocked", "installed but not in skyloft.lock")]
    if not (module_dir / "module.toml").is_file():
        return [Drift(module_id, "missing", "locked but not present in modules/")]
    try:
        manifest, _ = load_manifest(module_dir / "module.toml")
    except SkyloftError as exc:
        return [Drift(module_id, "invalid", f"manifest no longer valid ({exc})")]
    if manifest.version != entry.version:
        return [
            Drift(
                module_id,
                "version",
                f"locked at {entry.version}, {manifest.version} on disk",
            )
        ]
    if tree_digest(module_dir) != entry.tree:
        return [Drift(module_id, "modified", "code differs from what was locked")]
    return []


def drift(lock: Lockfile, modules_root: Path) -> list[Drift]:
    """Everything that differs between the lock and ``modules/``, sorted by module."""
    present = (
        {p.name for p in modules_root.iterdir() if (p / "module.toml").is_file()}
        if modules_root.is_dir()
        else set()
    )
    found: list[Drift] = []
    for module_id in sorted(present | set(lock.modules)):
        found += module_drift(module_id, modules_root / module_id, lock.modules.get(module_id))
    return found


def lock_current(modules_root: Path) -> tuple[Lockfile, list[str]]:
    """A lock recording what ``modules/`` holds now; returns the modules it skipped."""
    lock, skipped = Lockfile(), []
    if not modules_root.is_dir():
        return lock, skipped
    for path in sorted(p for p in modules_root.iterdir() if (p / "module.toml").is_file()):
        try:
            manifest, _ = load_manifest(path / "module.toml")
        except SkyloftError as exc:
            skipped.append(f"{path.name}: {exc}")
            continue
        lock.set(path.name, entry_for(path, manifest))
    return lock, skipped
