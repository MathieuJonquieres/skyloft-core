"""Install transaction (ADR-011 §2): all of it happens, or none of it is visible.

    verify → unpack to staging → validate → venv → migrate → healthcheck
    → atomic move into modules/ → lock

Staging lives in ``modules/.staging-*`` so the final move is a same-filesystem rename.
Every step that touches something outside staging records how to undo it; any failure
unwinds in reverse order, leaving no ``modules/<id>``, no lockfile entry and the module
database exactly as it was (absent, or the copy kept by an earlier uninstall).

The running core mounts the module on its next start (restart policy: P08-05).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from skyloft import SDK_VERSION
from skyloft.core.artifacts import (
    ArtifactError,
    Keyring,
    RegistryClient,
    VerifiedArtifact,
    extract,
    verify_artifact,
)
from skyloft.core.db import MODULE_DB, migrate_module, module_state_dir
from skyloft.core.errors import SkyloftError
from skyloft.core.lockfile import Lockfile, entry_for
from skyloft.core.manifest import ModuleManifest, load_manifest, normalize_sdk

STAGING_PREFIX = ".staging-"
VenvBuilder = Callable[[Path, list[str]], None]


class InstallError(SkyloftError):
    def __init__(self, step: str, message: str, hint: str | None = None) -> None:
        self.step = step
        lines = [f"install: {step}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


@dataclass
class InstallReport:
    module: str
    version: str
    trust: str
    source: str
    steps: list[str] = field(default_factory=list)
    dry_run: bool = False


def site_packages(venv: Path) -> Path:
    """Where a module venv keeps its libraries (the loader adds it to ``sys.path``)."""
    relative = Path(sysconfig.get_path("purelib")).relative_to(sysconfig.get_path("data"))
    return venv / relative


def build_venv(venv: Path, requirements: list[str]) -> None:
    """``uv`` when present (fast, cached), otherwise ``venv`` + ``pip``."""
    uv = shutil.which("uv")
    try:
        if uv:
            subprocess.run(
                [uv, "venv", "--quiet", "--python", sys.executable, str(venv)], check=True
            )
            subprocess.run(
                [uv, "pip", "install", "--quiet", "--python", str(venv), *requirements], check=True
            )
        else:
            subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
            python = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
            subprocess.run(
                [str(python), "-m", "pip", "install", "--quiet", *requirements], check=True
            )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SkyloftError(f"dependency install failed ({exc})") from None


def _healthcheck(module_id: str, path: Path, manifest: ModuleManifest) -> None:
    """Import the backend and run ``entry.health`` exactly as the loader will at boot."""
    from skyloft.core.authz import DefaultAuthorizer, trusted_resolver
    from skyloft.core.contracts import ContractRegistry
    from skyloft.core.loader import ModuleLoader

    loader = ModuleLoader(
        modules_root=path.parent,
        state_root=Path(tempfile.gettempdir()),
        contracts=ContractRegistry(),
        authz=DefaultAuthorizer(),
        resolver=trusted_resolver,
    )
    venv = path / ".venv"
    added = str(site_packages(venv)) if venv.is_dir() else None
    if added:
        sys.path.append(added)
    try:
        if manifest.entry.runtime == "python":
            target = loader._import_target(module_id, path, manifest.entry.backend)
            if not callable(target):
                raise SkyloftError(f"entry.backend '{manifest.entry.backend}' is not callable")
        loader._run_health(module_id, path, manifest)
    finally:
        if added and added in sys.path:
            sys.path.remove(added)
        for name in [
            k for k in sys.modules if k.startswith(f"skyloft_mod_{module_id.replace('-', '_')}")
        ]:
            del sys.modules[name]  # the staged copy must not shadow the installed one later


class Installer:
    def __init__(
        self,
        *,
        modules_root: Path,
        state_root: Path,
        lock_path: Path,
        keyring: Keyring,
        registry: RegistryClient | None = None,
        venv_builder: VenvBuilder = build_venv,
    ) -> None:
        self.modules_root = modules_root
        self.state_root = state_root
        self.lock_path = lock_path
        self.keyring = keyring
        self.registry = registry
        self.venv_builder = venv_builder

    # -- resolution ----------------------------------------------------------

    def _fetch(self, source: str, version: str | None) -> tuple[Path, str | None, str]:
        """(artifact file, expected sha256, provenance) for a path or a registry id."""
        path = Path(source)
        if path.suffixes[-2:] == [".tar", ".gz"] or path.is_file():
            if not path.is_file():
                raise InstallError("resolve", f"{path}: no such artifact")
            return path, None, f"file:{path.name}"
        if self.registry is None:
            raise InstallError("resolve", f"'{source}' is not a file and no registry is configured")
        try:
            release = self.registry.resolve(source, version)
            return self.registry.download(release), release.sha256, f"registry:{source}"
        except (ArtifactError, OSError) as exc:
            raise InstallError("resolve", str(exc)) from None

    def _installed_provides(self) -> set[str]:
        provided: set[str] = set()
        if self.modules_root.is_dir():
            for path in self.modules_root.iterdir():
                if (path / "module.toml").is_file() and not path.name.startswith("."):
                    try:
                        provided |= set(load_manifest(path / "module.toml")[0].provides.contracts)
                    except SkyloftError:
                        continue
        return provided

    def _check(self, verified: VerifiedArtifact) -> None:
        manifest = verified.manifest
        if (self.modules_root / manifest.id).exists():
            raise InstallError(
                "validate", f"module '{manifest.id}' is already installed",
                f"use `skyloft module update {manifest.id}`",
            )  # fmt: skip
        if Version(SDK_VERSION) not in SpecifierSet(normalize_sdk(manifest.module.sdk)):
            raise InstallError(
                "validate",
                f"{manifest.id} needs SDK {manifest.module.sdk}, this core has {SDK_VERSION}",
                "install an older module version, or upgrade Skyloft",
            )
        missing = sorted(set(manifest.requires.contracts) - self._installed_provides())
        if missing:
            raise InstallError(
                "validate", f"{manifest.id} requires {missing}, which nothing installed provides",
                "install a module providing it first (skyloft module install <provider>)",
            )  # fmt: skip

    # -- transaction ---------------------------------------------------------

    def install(
        self,
        source: str,
        *,
        version: str | None = None,
        allow: frozenset[str] = frozenset({"official"}),
        dry_run: bool = False,
    ) -> InstallReport:
        artifact, expected, provenance = self._fetch(source, version)
        try:
            verified = verify_artifact(
                artifact, self.keyring, expected_sha256=expected, allow=allow
            )
        except ArtifactError as exc:
            raise InstallError("verify", str(exc)) from None
        self._check(verified)
        manifest = verified.manifest
        report = InstallReport(manifest.id, manifest.version, verified.trust, provenance)
        plan = ["verify", "unpack", "validate"]
        if manifest.entry.dependencies:
            plan.append(f"venv ({len(manifest.entry.dependencies)} dependencies)")
        plan += ["migrate", "healthcheck", "move", "lock"]
        if dry_run:
            report.steps, report.dry_run = plan, True
            return report

        undo: list[Callable[[], None]] = []
        cleanup: list[Callable[[], None]] = []
        self.modules_root.mkdir(parents=True, exist_ok=True)
        staging = Path(
            tempfile.mkdtemp(prefix=f"{STAGING_PREFIX}{manifest.id}-", dir=self.modules_root)
        )
        undo.append(lambda: shutil.rmtree(staging, ignore_errors=True))
        step = "unpack"
        try:
            report.steps.append("verify")
            staged = extract(verified, staging / manifest.id)
            report.steps.append(step)

            step = "validate"
            on_disk, _ = load_manifest(staged / "module.toml")
            if on_disk.id != manifest.id:
                raise SkyloftError(f"module.toml id '{on_disk.id}' changed while unpacking")
            report.steps.append(step)

            if manifest.entry.dependencies:
                step = "venv"
                self.venv_builder(staged / ".venv", list(manifest.entry.dependencies))
                report.steps.append(step)

            step = "migrate"
            state_dir = module_state_dir(self.state_root, manifest.id)
            db = state_dir / MODULE_DB
            restore_state, drop_copy = self._preserve_state(state_dir)
            undo.append(restore_state)
            cleanup.append(drop_copy)
            state_dir.mkdir(parents=True, exist_ok=True)
            migrate_module(manifest.id, staged, db)
            report.steps.append(step)

            step = "healthcheck"
            _healthcheck(manifest.id, staged, manifest)
            report.steps.append(step)

            step = "move"
            final = self.modules_root / manifest.id
            staged.rename(final)  # atomic on one filesystem: never a half module
            undo.append(lambda: shutil.rmtree(final, ignore_errors=True))
            report.steps.append(step)

            step = "lock"
            lock = Lockfile.load(self.lock_path)
            lock.set(
                manifest.id,
                entry_for(final, manifest, source=provenance, artifact_sha256=verified.sha256),
            )
            lock.save(self.lock_path)
            report.steps.append(step)
        except Exception as exc:
            for action in reversed(undo):
                action()
            if isinstance(exc, InstallError):
                raise
            raise InstallError(
                step, str(exc), "nothing was installed; fix the cause and retry"
            ) from None
        shutil.rmtree(staging, ignore_errors=True)
        for action in cleanup:
            action()
        return report

    def _preserve_state(self, state_dir: Path) -> tuple[Callable[[], None], Callable[[], None]]:
        """(undo, cleanup) for the migrate step: the state directory exactly as it was."""
        if not state_dir.exists():
            return lambda: shutil.rmtree(state_dir, ignore_errors=True), lambda: None
        state_dir.parent.mkdir(parents=True, exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix=".skyloft-state-", dir=state_dir.parent))
        shutil.copytree(state_dir, backup / "copy")

        def restore() -> None:
            shutil.rmtree(state_dir, ignore_errors=True)
            (backup / "copy").rename(state_dir)
            shutil.rmtree(backup, ignore_errors=True)

        return restore, lambda: shutil.rmtree(backup, ignore_errors=True)


# -- uninstall ----------------------------------------------------------------


@dataclass
class UninstallReport:
    module: str
    purged: bool
    kept_bytes: int
    kept_path: Path | None
    secrets_removed: int = 0


def _size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


def _installed(modules_root: Path) -> dict[str, ModuleManifest]:
    found: dict[str, ModuleManifest] = {}
    if modules_root.is_dir():
        for path in sorted(modules_root.iterdir()):
            if path.name.startswith(".") or not (path / "module.toml").is_file():
                continue
            try:
                found[path.name] = load_manifest(path / "module.toml")[0]
            except SkyloftError:
                continue
    return found


def dependents(modules_root: Path, module_id: str) -> list[str]:
    """Installed modules that would lose a required contract if ``module_id`` went away."""
    installed = _installed(modules_root)
    target = installed.get(module_id)
    if target is None:
        return []
    others = {mid: m for mid, m in installed.items() if mid != module_id}
    still = {c for m in others.values() for c in m.provides.contracts}
    lost = set(target.provides.contracts) - still
    return sorted(mid for mid, m in others.items() if lost & set(m.requires.contracts))


def uninstall(
    module_id: str,
    *,
    modules_root: Path,
    state_root: Path,
    lock_path: Path,
    purge: bool = False,
) -> UninstallReport:
    """Remove the code; keep state and scoped secrets unless ``purge`` (ADR-011 §7)."""
    from skyloft.core.db import connect, core_db_path
    from skyloft.core.secrets import module_scope as secret_scope
    from skyloft.core.settings import module_scope as settings_scope

    code = modules_root / module_id
    if not (code / "module.toml").is_file():
        raise InstallError(
            "uninstall", f"module '{module_id}' is not installed",
            "list installed modules with `skyloft modules`",
        )  # fmt: skip
    blockers = dependents(modules_root, module_id)
    if blockers:
        order = " && ".join(f"skyloft module uninstall {m}" for m in blockers)
        raise InstallError(
            "uninstall",
            f"{', '.join(blockers)} require{'s' if len(blockers) == 1 else ''} a contract "
            f"only '{module_id}' provides",
            f"remove {'it' if len(blockers) == 1 else 'them'} first: "
            f"{order} && skyloft module uninstall {module_id}",
        )

    # Move aside first: the lock is updated next, and a failure there puts the code back.
    aside = modules_root / f".removing-{module_id}"
    shutil.rmtree(aside, ignore_errors=True)
    code.rename(aside)
    try:
        lock = Lockfile.load(lock_path)
        lock.remove(module_id)
        lock.save(lock_path)
    except Exception:
        aside.rename(code)
        raise
    shutil.rmtree(aside, ignore_errors=True)

    state = module_state_dir(state_root, module_id)
    if not purge:
        return UninstallReport(module_id, False, _size(state), state if state.exists() else None)

    shutil.rmtree(state, ignore_errors=True)
    # Rows only: no key is needed to forget ciphertexts, and none is created.
    conn = connect(core_db_path(state_root))
    try:
        with conn:
            removed = conn.execute(
                "DELETE FROM secrets WHERE scope = ?", (secret_scope(module_id),)
            ).rowcount
            conn.execute("DELETE FROM settings WHERE scope = ?", (settings_scope(module_id),))
    finally:
        conn.close()
    return UninstallReport(module_id, True, 0, None, removed)
