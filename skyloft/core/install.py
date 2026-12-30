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

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from skyloft import SDK_VERSION
from skyloft.contracts import CONTRACTS
from skyloft.contracts.base import ContractVersionMismatch, satisfies
from skyloft.core.artifacts import (
    MAX_README_BYTES,
    README,
    ArtifactError,
    Keyring,
    RegistryClient,
    VerifiedArtifact,
    extract,
    sha256_file,
    verify_artifact,
)
from skyloft.core.db import MODULE_DB, migrate_module, module_state_dir
from skyloft.core.errors import SkyloftError
from skyloft.core.lockfile import LockEntry, Lockfile, entry_for
from skyloft.core.manifest import ModuleManifest, load_manifest, normalize_sdk
from skyloft.core.shelf import Offer, Plan, plan, removal

STAGING_PREFIX = ".staging-"
PREVIOUS_DIR = ".previous"  # modules/.previous/<id>/{code,state,lock.json}: one rollback step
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


def _installer_env() -> dict[str, str]:
    """In the core's container the user has no home: uv would fail to create its cache."""
    env = dict(os.environ)
    home = Path(env.get("XDG_CACHE_HOME") or env.get("HOME") or "/")
    if "UV_CACHE_DIR" not in env and not os.access(home, os.W_OK):
        env["UV_NO_CACHE"] = "1"
    return env


def build_venv(venv: Path, requirements: list[str]) -> None:
    """``uv`` when present (fast, cached), otherwise ``venv`` + ``pip``."""
    uv = shutil.which("uv")
    if uv:
        create = [uv, "venv", "--quiet", "--python", sys.executable, str(venv)]
        fill = [uv, "pip", "install", "--quiet", "--python", str(venv)]
    else:
        python = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
        create = [sys.executable, "-m", "venv", str(venv)]
        fill = [str(python), "-m", "pip", "install", "--quiet"]
    try:
        for command in (create, [*fill, *requirements]):
            subprocess.run(
                command, check=True, capture_output=True, text=True, env=_installer_env()
            )
    except subprocess.CalledProcessError as exc:
        said = " ".join((exc.stderr or "").split())[-500:]
        raise SkyloftError(f"dependency install failed: {said or exc}") from None
    except OSError as exc:
        raise SkyloftError(f"dependency install failed ({exc})") from None


def _healthcheck(module_id: str, path: Path, manifest: ModuleManifest) -> None:
    """Import the backend and run ``entry.health`` exactly as the loader will at boot.

    A container module has neither: its ``entry.health`` is a path the core probes once the
    container runs. What can be checked before that is its compose fragment.
    """
    if manifest.is_container:
        from skyloft.deploy import check_fragment

        check_fragment(module_id, path / (manifest.entry.compose or ""))
        return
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


def _lint(staged: Path) -> None:
    """The author's linter, run again on what is about to be installed: errors block."""
    from skyloft.lint import lint_module

    report = lint_module(staged)
    if report.errors:
        raise InstallError(
            "validate",
            f"{len(report.errors)} lint error(s)\n" + "\n".join(f.render() for f in report.errors),
            "the module author must fix these (`skyloft module lint`)",
        )


@dataclass
class Order:
    """What was asked, and what it comes to: see :meth:`Installer.order`."""

    offers: dict[str, Offer]
    wanted: list[str]  # asked and to install
    there: list[str]  # asked, but installed already
    plan: Plan
    files: dict[str, Path]  # the modules given as a file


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

    def installed_provides(self) -> dict[str, tuple[str, str]]:
        """contract → (provider module, version) over what is installed, the core included."""
        provided: dict[str, tuple[str, str]] = {
            spec.name: ("core", spec.version)
            for spec in CONTRACTS.values()
            if spec.provided_by == "core"
        }
        for module_id, manifest in _installed(self.modules_root).items():
            for name in manifest.provides.contracts:
                provided[name] = (module_id, manifest.provides.versions.get(name, "1.0"))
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
        provided = self.installed_provides()
        # One provider per contract: the core would refuse the second one when it starts.
        taken = sorted({provided[c][0] for c in manifest.provides.contracts if c in provided})
        if taken:
            raise InstallError(
                "validate", f"{manifest.id} does the same job as {', '.join(taken)}",
                f"remove it first: skyloft module uninstall {taken[0]}",
            )  # fmt: skip
        missing = sorted(set(manifest.requires.contracts) - set(provided))
        if missing:
            raise InstallError(
                "validate", f"{manifest.id} requires {missing}, which nothing installed provides",
                "install a module providing it first (skyloft module install <provider>)",
            )  # fmt: skip
        for name in manifest.requires.contracts:
            wanted = manifest.requires.versions.get(name)
            source, version = provided[name]
            if wanted and not satisfies(version, wanted):
                raise InstallError(
                    "validate",
                    str(ContractVersionMismatch(name, wanted, version, source, manifest.id)),
                )

    # -- transaction ---------------------------------------------------------

    def install(
        self,
        source: str,
        *,
        version: str | None = None,
        allow: frozenset[str] = frozenset({"official"}),
        dry_run: bool = False,
        signed: bool = False,
    ) -> InstallReport:
        """``signed``: refuse an unsigned artifact, even where ``allow`` has community."""
        artifact, expected, provenance = self._fetch(source, version)
        try:
            verified = verify_artifact(
                artifact, self.keyring, expected_sha256=expected, allow=allow
            )
        except ArtifactError as exc:
            raise InstallError("verify", str(exc)) from None
        if signed and verified.signer is None:
            raise InstallError(
                "verify", f"{verified.manifest.id} is not signed",
                "from the browser, a module must be signed by a key this server trusts",
            )  # fmt: skip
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
            _lint(staged)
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

    # -- update and rollback -------------------------------------------------

    def order(
        self,
        sources: list[str],
        *,
        version: str | None = None,
        allow: frozenset[str] = frozenset({"official"}),
        prefer: Iterable[str] = (),
    ) -> Order:
        """What installing these registry ids and artifact files comes to.

        Repeated names, and modules already there, are not installed twice.
        """
        files: dict[str, Path] = {}
        offered: dict[str, Offer] = {}
        wanted: list[str] = []
        for source in dict.fromkeys(sources):
            path = Path(source)
            if not (path.suffixes[-2:] == [".tar", ".gz"] or path.is_file()):
                wanted.append(source)
                continue
            path, _, _ = self._fetch(source, None)
            try:
                verified = verify_artifact(path, self.keyring, allow=allow)
            except ArtifactError as exc:
                raise InstallError("verify", str(exc)) from None
            manifest = verified.manifest
            if manifest.id in files and sha256_file(files[manifest.id]) != verified.sha256:
                raise InstallError(
                    "resolve", f"{files[manifest.id]} and {path} are both '{manifest.id}'",
                    "give one of them",
                )  # fmt: skip
            files[manifest.id] = path
            wanted.append(manifest.id)
            offer = Offer(manifest.id, manifest.module.name, version=manifest.version)
            offer.provides = dict(manifest.provides.versions)
            offer.requires = dict(manifest.requires.versions)
            offer.trust, offer.signer = verified.trust, verified.signer
            offered[manifest.id] = offer
        wanted = list(dict.fromkeys(wanted))

        def look(registry: bool) -> Order:
            offers, problem = self.offers(registry=registry)
            for module_id, offer in offered.items():
                there = offers.get(module_id)
                if there and there.installed and there.installed != offer.version:
                    raise InstallError(
                        "validate", f"{module_id} {there.installed} is already installed",
                        f"use `skyloft module update {module_id} --from {files[module_id]}`",
                    )  # fmt: skip
                if not (there and there.installed):
                    offers[module_id] = offer
            if version is not None:
                (module_id,) = wanted
                if module_id not in files and not (
                    module_id in offers and offers[module_id].installed
                ):
                    try:
                        offers[module_id] = self._judged(self.registry.offer(module_id, version))
                    except (ArtifactError, OSError) as exc:
                        raise InstallError("resolve", str(exc)) from None
            unknown = [m for m in wanted if m not in offers]
            if unknown:
                raise InstallError(
                    "resolve", problem or f"no module {', '.join(unknown)} in the registry",
                    f"the registry is {self.registry.url}" if self.registry else None,
                )  # fmt: skip
            there = [m for m in wanted if offers[m].installed]
            new = [m for m in wanted if m not in there]
            found = plan(new, offers, self.installed_provides(), prefer)
            return Order(offers, new, there, found, files)

        if len(files) < len(wanted):
            return look(True)
        alone = look(False)  # files only: no network unless they need something else
        return look(True) if alone.plan.problems and self.registry else alone

    def verify_all(self, order: Order, *, allow: frozenset[str]) -> None:
        """Every signature of the plan, without installing anything."""
        for module_id in order.plan.install:
            if module_id in order.files:
                continue  # verified when it was read
            artifact, expected, _ = self._fetch(module_id, order.offers[module_id].version)
            try:
                verify_artifact(artifact, self.keyring, expected_sha256=expected, allow=allow)
            except ArtifactError as exc:
                raise InstallError("verify", f"{module_id}: {exc}") from None

    def install_all(
        self, order: Order, *, allow: frozenset[str], signed: bool = False
    ) -> list[InstallReport]:
        """Install the whole plan, in its order, or none of it."""
        if order.plan.problems:
            raise InstallError("validate", " ".join(order.plan.problems))
        done: list[InstallReport] = []
        modules = order.plan.install
        new_state = [m for m in modules if not module_state_dir(self.state_root, m).exists()]
        try:
            for module_id in modules:
                file = order.files.get(module_id)
                version = None if file else order.offers[module_id].version
                done.append(
                    self.install(
                        str(file or module_id), version=version, allow=allow, signed=signed
                    )
                )
        except InstallError as exc:
            for report in reversed(done):
                uninstall(
                    report.module,
                    modules_root=self.modules_root,
                    state_root=self.state_root,
                    lock_path=self.lock_path,
                )
                if report.module in new_state:
                    shutil.rmtree(
                        module_state_dir(self.state_root, report.module), ignore_errors=True
                    )
            if len(modules) > 1:
                exc.args = (f"{modules[len(done)]}: {exc}",)
            raise
        return done

    def _judged(self, offer: Offer) -> Offer:
        found = self.keyring.keys.get(offer.signer or "")
        offer.trust = found[1] if found else None
        return offer

    def offers(self, *, registry: bool = True) -> tuple[dict[str, Offer], str | None]:
        """Everything installed or in the registry, and why the registry is missing."""
        offers, problem = {}, None
        try:
            if registry and self.registry is not None:
                offers = {offer.id: self._judged(offer) for offer in self.registry.catalog()}
        except (SkyloftError, OSError) as exc:  # what is installed can still be managed
            problem = str(exc).partition("\n  hint: ")[0]
        for module_id, here in installed_offers(self.modules_root).items():
            offer = offers.setdefault(module_id, here)
            offer.installed = here.installed
            offer.description = offer.description or here.description
            # What runs here counts, not what its next release will say.
            offer.license, offer.homepage = here.license, here.homepage
            offer.permissions = here.permissions
            offer.provides, offer.requires = here.provides, here.requires
        return offers, problem

    def readme(self, module_id: str) -> str | None:
        local = self.modules_root / module_id / README
        found = self.registry.readme(module_id) if self.registry else None
        if found is None and local.is_file():
            found = local.read_bytes()[:MAX_README_BYTES].decode("utf-8", "replace")
        return found

    def _previous_dir(self, module_id: str) -> Path:
        return self.modules_root / PREVIOUS_DIR / module_id

    def has_previous(self, module_id: str) -> bool:
        return self._previous_dir(module_id).is_dir()

    def update(
        self,
        module_id: str,
        *,
        source: str | None = None,
        version: str | None = None,
        allow: frozenset[str] = frozenset({"official"}),
        dry_run: bool = False,
    ) -> InstallReport:
        """Replace an installed module by a newer release; keep the old one for rollback.

        The new code is staged, its venv built, a copy of the state migrated and the copy
        healthchecked before anything visible changes. Then code, state and lock swap
        together; any failure puts the three back.
        """
        current_dir = self.modules_root / module_id
        if not (current_dir / "module.toml").is_file():
            raise InstallError(
                "update", f"module '{module_id}' is not installed",
                f"install it: skyloft module install {module_id}",
            )  # fmt: skip
        current, _ = load_manifest(current_dir / "module.toml")
        artifact, expected, provenance = self._fetch(source or module_id, version)
        try:
            verified = verify_artifact(
                artifact, self.keyring, expected_sha256=expected, allow=allow
            )
        except SkyloftError as exc:  # artifact or manifest (e.g. an SDK range this core lacks)
            raise InstallError("verify", str(exc)) from None
        manifest = verified.manifest
        if manifest.id != module_id:
            raise InstallError("validate", f"artifact is '{manifest.id}', not '{module_id}'")
        if Version(manifest.version) <= Version(current.version):
            raise InstallError(
                "validate", f"{module_id} {manifest.version} is not newer than {current.version}",
                f"to go back, use `skyloft module rollback {module_id}`",
            )  # fmt: skip
        if Version(SDK_VERSION) not in SpecifierSet(normalize_sdk(manifest.module.sdk)):
            raise InstallError(
                "validate", f"{module_id} {manifest.version} needs SDK {manifest.module.sdk}, "
                f"this core has {SDK_VERSION}", "upgrade Skyloft first",
            )  # fmt: skip
        others = {k: v for k, v in _installed(self.modules_root).items() if k != module_id}
        lost = (set(current.provides.contracts) - set(manifest.provides.contracts)) - {
            c for m in others.values() for c in m.provides.contracts
        }
        users = sorted(k for k, m in others.items() if lost & set(m.requires.contracts))
        if users:
            raise InstallError(
                "validate", f"{manifest.version} drops {sorted(lost)}, still required by {users}",
            )  # fmt: skip
        report = InstallReport(module_id, manifest.version, verified.trust, provenance)
        plan = ["verify", "unpack", "validate"]
        if manifest.entry.dependencies:
            plan.append("venv")
        plan += ["migrate (copy)", "healthcheck", "swap", "lock"]
        if dry_run:
            report.steps, report.dry_run = plan, True
            return report

        state_dir = module_state_dir(self.state_root, module_id)
        previous = self._previous_dir(module_id)
        undo: list[Callable[[], None]] = []
        staging = Path(
            tempfile.mkdtemp(prefix=f"{STAGING_PREFIX}{module_id}-", dir=self.modules_root)
        )
        undo.append(lambda: shutil.rmtree(staging, ignore_errors=True))
        step = "unpack"
        try:
            staged = extract(verified, staging / module_id)
            step = "validate"
            _lint(staged)
            report.steps += ["verify", "unpack", "validate"]
            if manifest.entry.dependencies:
                step = "venv"
                self.venv_builder(staged / ".venv", list(manifest.entry.dependencies))
                report.steps.append(step)

            step = "migrate"
            # Migrate a copy: the live state stays untouched until the swap.
            new_state = staging / "state"
            if state_dir.exists():
                shutil.copytree(state_dir, new_state)
            else:
                new_state.mkdir()
            migrate_module(module_id, staged, new_state / MODULE_DB)
            report.steps.append("migrate (copy)")

            step = "healthcheck"
            _healthcheck(module_id, staged, manifest)
            report.steps.append(step)

            step = "swap"
            lock = Lockfile.load(self.lock_path)
            old_entry = lock.modules.get(module_id)
            shutil.rmtree(previous, ignore_errors=True)
            previous.mkdir(parents=True)
            current_dir.rename(previous / "code")
            undo.append(lambda: (previous / "code").rename(current_dir))
            if state_dir.exists():
                state_dir.rename(previous / "state")
                undo.append(lambda: (previous / "state").rename(state_dir))
            state_dir.parent.mkdir(parents=True, exist_ok=True)
            new_state.rename(state_dir)
            undo.append(lambda: shutil.rmtree(state_dir, ignore_errors=True))
            staged.rename(current_dir)
            undo.append(lambda: shutil.rmtree(current_dir, ignore_errors=True))
            (previous / "lock.json").write_text(
                json.dumps(old_entry.to_dict() if old_entry else None), encoding="utf-8"
            )
            report.steps.append(step)

            step = "lock"
            lock.set(
                module_id,
                entry_for(
                    current_dir, manifest, source=provenance, artifact_sha256=verified.sha256
                ),
            )
            lock.save(self.lock_path)
            report.steps.append(step)
        except Exception as exc:
            for action in reversed(undo):
                action()
            if previous.exists() and not (previous / "code").exists():
                shutil.rmtree(previous, ignore_errors=True)
            if isinstance(exc, InstallError):
                raise
            raise InstallError(
                step, str(exc), f"{module_id} {current.version} is still installed, unchanged"
            ) from None
        shutil.rmtree(staging, ignore_errors=True)
        return report

    def rollback(self, module_id: str) -> InstallReport:
        """Put back the code, state and lock entry the last update replaced."""
        previous = self._previous_dir(module_id)
        current_dir = self.modules_root / module_id
        if not (previous / "code" / "module.toml").is_file():
            raise InstallError(
                "rollback", f"no previous version of '{module_id}' is kept",
                "only the version replaced by the last update can be restored",
            )  # fmt: skip
        old, _ = load_manifest(previous / "code" / "module.toml")
        state_dir = module_state_dir(self.state_root, module_id)
        raw = json.loads((previous / "lock.json").read_text(encoding="utf-8"))

        lock = Lockfile.load(self.lock_path)
        discard = self.modules_root / f".rollback-{module_id}"
        shutil.rmtree(discard, ignore_errors=True)
        discard.mkdir()
        if current_dir.exists():
            current_dir.rename(discard / "code")
        if state_dir.exists():
            state_dir.rename(discard / "state")
        (previous / "code").rename(current_dir)
        if (previous / "state").exists():
            (previous / "state").rename(state_dir)
        if raw is None:
            lock.remove(module_id)
        else:
            lock.set(module_id, LockEntry(**raw))
        lock.save(self.lock_path)
        shutil.rmtree(previous, ignore_errors=True)
        shutil.rmtree(discard, ignore_errors=True)
        return InstallReport(module_id, old.version, "kept", "rollback", ["swap", "lock"])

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


UNREADABLE = "?"  # the version of a module whose manifest is broken: it can only be removed


def installed_offers(modules_root: Path) -> dict[str, Offer]:
    broken = {
        path.parent.name: Offer(path.parent.name, path.parent.name, installed=UNREADABLE)
        for path in modules_root.glob("[a-z]*/module.toml")
    }
    return broken | {
        module_id: Offer(
            module_id, m.module.name, description=m.module.description, installed=m.module.version,
            license=m.module.license, homepage=m.module.homepage,
            permissions=m.permissions.model_dump(exclude_defaults=True),
            provides=dict(m.provides.versions), requires=dict(m.requires.versions),
        )
        for module_id, m in _installed(modules_root).items()
    }  # fmt: skip


def uninstall_all(
    modules: Iterable[str],
    *,
    modules_root: Path,
    state_root: Path,
    lock_path: Path,
    cache_root: Path | None = None,
    purge: bool = False,
) -> list[UninstallReport]:
    """Remove these modules together, or none: a module still needed by another one stays."""
    modules = list(dict.fromkeys(modules))
    here = installed_offers(modules_root)
    absent = [m for m in modules if m not in here]
    if absent:
        raise InstallError(
            "uninstall", f"not installed: {', '.join(absent)}; nothing was removed",
            "list installed modules with `skyloft module list`",
        )  # fmt: skip
    order = removal(modules, here)
    others = [m for m in order if m not in modules]
    if others:
        why = [m for m in modules if set(removal([m], here)) & set(others)] or modules
        raise InstallError(
            "uninstall",
            f"{', '.join(others)} cannot work without {', '.join(why)}; nothing was removed",
            f"remove them together: skyloft module uninstall {' '.join(order)}",
        )
    return [
        uninstall(
            module_id,
            modules_root=modules_root,
            state_root=state_root,
            lock_path=lock_path,
            cache_root=cache_root,
            purge=purge,
        )
        for module_id in order
    ]


def uninstall(
    module_id: str,
    *,
    modules_root: Path,
    state_root: Path,
    lock_path: Path,
    cache_root: Path | None = None,
    purge: bool = False,
) -> UninstallReport:
    """Remove the code and its cache; keep state and scoped secrets unless ``purge``
    (ADR-011 §7)."""
    from skyloft.core.cache import module_cache_dir
    from skyloft.core.db import connect, core_db_path
    from skyloft.core.secrets import module_scope as secret_scope
    from skyloft.core.settings import module_scope as settings_scope

    code = modules_root / module_id
    if not (code / "module.toml").is_file():
        raise InstallError(
            "uninstall", f"module '{module_id}' is not installed",
            "list installed modules with `skyloft module list`",
        )  # fmt: skip
    blockers = dependents(modules_root, module_id)
    if blockers:
        raise InstallError(
            "uninstall",
            f"{', '.join(blockers)} require{'s' if len(blockers) == 1 else ''} a contract "
            f"only '{module_id}' provides",
            f"remove them together: skyloft module uninstall {' '.join([*blockers, module_id])}",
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

    cache = module_cache_dir(cache_root or state_root / "cache", module_id)
    shutil.rmtree(cache, ignore_errors=True)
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
