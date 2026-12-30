"""Signed module artifacts, trust levels and the registry client (ADR-011 §1, §5).

An artifact is ``<id>-<version>.tar.gz`` holding the module files plus:

- ``checksums.txt``: ``<sha256>  <path>`` for every other file, sorted;
- ``signature.ed25519``: base64 Ed25519 signature of ``checksums.txt`` (optional for
  community modules, required for official ones).

``verify_artifact`` reads the archive **in memory**: the outer sha256 (from the registry),
the signature, every file hash, the absence of extra or unsafe members, and the manifest.
Nothing is written anywhere until it returns, so a tampered artifact never lands in
``modules/``. ``extract`` then unpacks the verified bytes into a staging directory.

Trust levels:

- ``official``: signed by a key shipped with the core (``skyloft/trust/official.keys``);
- ``community``: signed by a key the operator added (``skyloft trust add``), or unsigned;
  installable with ``--trust community`` and run in a container by default (P08-07);
- ``--trust`` all: dev only; nothing is verified but the checksums.

The archive is gzip, not zstd: the standard library reads it, the core adds no dependency.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import ipaddress
import json
import tarfile
import tomllib
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from skyloft import SDK_VERSION
from skyloft.contracts import default_range, default_version, parse_ref
from skyloft.core.errors import SkyloftError
from skyloft.core.lockfile import SKIP_DIRS, SKIP_SUFFIXES
from skyloft.core.manifest import ModuleManifest, normalize_sdk, parse_manifest_text
from skyloft.core.shelf import Offer

CHECKSUMS = "checksums.txt"
SIGNATURE = "signature.ed25519"
README = "README.md"
MAX_README_BYTES = 200_000
OFFICIAL_KEYS = Path(__file__).resolve().parents[1] / "trust" / "official.keys"
Trust = Literal["official", "community"]
MAX_ARTIFACT_BYTES = 256 * 1024**2


class ArtifactError(SkyloftError):
    def __init__(self, path: Path | str, message: str, hint: str | None = None) -> None:
        lines = [f"{path}: {message}"]
        if hint:
            lines.append(f"  hint: {hint}")
        super().__init__("\n".join(lines))


# -- keys ---------------------------------------------------------------------


def key_id(public: Ed25519PublicKey) -> str:
    return hashlib.sha256(public.public_bytes_raw()).hexdigest()[:16]


def encode_public(public: Ed25519PublicKey) -> str:
    return base64.b64encode(public.public_bytes_raw()).decode()


def decode_public(text: str) -> Ed25519PublicKey:
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(text.strip(), validate=True))
    except ValueError:
        raise ArtifactError(
            "public key", f"'{text.strip()[:20]}…' is not a base64 Ed25519 key",
            "paste the line printed by `skyloft module keygen`",
        ) from None  # fmt: skip


def generate_key() -> tuple[str, str]:
    """(private, public), both base64 of the raw 32 bytes."""
    private = Ed25519PrivateKey.generate()
    raw = private.private_bytes_raw()
    return base64.b64encode(raw).decode(), encode_public(private.public_key())


def load_private(path: Path) -> Ed25519PrivateKey:
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(path.read_text().strip()))
    except (OSError, ValueError) as exc:
        raise ArtifactError(path, f"not an Ed25519 private key ({exc})") from None


@dataclass
class Keyring:
    """Who may sign what: shipped official keys plus keys the operator trusts."""

    keys: dict[str, tuple[Ed25519PublicKey, Trust, str]] = field(default_factory=dict)

    def add(self, public: Ed25519PublicKey, level: Trust, name: str) -> str:
        kid = key_id(public)
        if kid in self.keys and self.keys[kid][1] == "official":
            return kid  # trusting it again by hand does not make it less official
        self.keys[kid] = (public, level, name)
        return kid

    @classmethod
    def load(cls, trust_file: Path | None, official: Path = OFFICIAL_KEYS) -> Keyring:
        ring = cls()
        if official.is_file():
            for line in official.read_text(encoding="utf-8").splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    name, _, key = line.partition(" ")
                    ring.add(decode_public(key), "official", name)
        if trust_file is not None and trust_file.is_file():
            data = tomllib.loads(trust_file.read_text(encoding="utf-8"))
            for name, entry in (data.get("keys") or {}).items():
                # A locally added key is never official: that list ships with the core.
                ring.add(decode_public(entry["public"]), "community", name)
        return ring

    def identify(self, checksums: bytes, signature: bytes) -> tuple[str, Trust, str] | None:
        try:
            raw = base64.b64decode(signature.strip(), validate=True)
        except ValueError:
            return None
        for kid, (public, level, name) in self.keys.items():
            try:
                public.verify(raw, checksums)
            except InvalidSignature:
                continue
            return kid, level, name
        return None


def add_trusted_key(trust_file: Path, name: str, public: str) -> str:
    """Record a community key in ``trust.toml``; returns its id."""
    key = decode_public(public)
    data = tomllib.loads(trust_file.read_text(encoding="utf-8")) if trust_file.is_file() else {}
    keys = dict(data.get("keys") or {})
    keys[name] = {"public": encode_public(key)}
    lines = ["# Keys this instance trusts for community modules (skyloft trust add)."]
    for item in sorted(keys):
        lines += ["", f"[keys.{json.dumps(item)}]", f"public = {json.dumps(keys[item]['public'])}"]
    trust_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return key_id(key)


# -- pack ---------------------------------------------------------------------


# Top-level entries of a module repository that are for its author, not its runtime.
DEV_ONLY = frozenset(
    {"dist", "tests", ".github", ".ruff_cache", ".gitignore", "pyproject.toml", "uv.lock"}
)
# Never shipped, wherever they sit: a private key in an artifact is a published key.
SECRET_SUFFIXES = (".key", ".pem")


def files_to_pack(module_dir: Path) -> list[Path]:
    """What `pack` puts in the artifact, in order."""
    out = []
    for path in sorted(module_dir.rglob("*")):
        relative = path.relative_to(module_dir)
        if path.is_dir() or any(part in SKIP_DIRS for part in relative.parts):
            continue
        if relative.parts[0] in DEV_ONLY or path.name.endswith(SECRET_SUFFIXES):
            continue
        if path.name.endswith(SKIP_SUFFIXES) or relative.as_posix() in (CHECKSUMS, SIGNATURE):
            continue
        out.append(path)
    return out


def pack(module_dir: Path, out_dir: Path, private_key: Ed25519PrivateKey | None) -> Path:
    """Build ``<id>-<version>.tar.gz`` with checksums and, given a key, a signature."""
    if not (module_dir / "module.toml").is_file():
        raise ArtifactError(module_dir, "no module.toml", "give the module's own directory")
    text = (module_dir / "module.toml").read_text(encoding="utf-8")
    manifest = parse_manifest_text(text, module_dir / "module.toml")
    files = files_to_pack(module_dir)
    lines = [
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(module_dir).as_posix()}"
        for p in files
    ]
    checksums = ("\n".join(lines) + "\n").encode()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{manifest.id}-{manifest.version}.tar.gz"

    def add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(data))

    # No clock and no file name in the gzip header: the same files give the same bytes, so
    # packing a published version again is not a conflict in the registry.
    with (
        target.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w") as tar,
    ):
        for path in files:
            add(tar, path.relative_to(module_dir).as_posix(), path.read_bytes())
        add(tar, CHECKSUMS, checksums)
        if private_key is not None:
            add(tar, SIGNATURE, base64.b64encode(private_key.sign(checksums)) + b"\n")
    return target


# -- verify -------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedArtifact:
    path: Path
    sha256: str
    manifest: ModuleManifest
    trust: Trust
    signer: str | None  # key id
    files: dict[str, bytes] = field(repr=False)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_name(name: str) -> bool:
    pure = PurePosixPath(name)
    return not pure.is_absolute() and ".." not in pure.parts and name not in ("", ".")


def _read_members(path: Path) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(path, "r:gz") as tar:
            for member in tar.getmembers():
                if member.isdir():
                    continue
                if not member.isfile() or not _safe_name(member.name):
                    raise ArtifactError(
                        path, f"unsafe member '{member.name}' (link, device or path escape)"
                    )
                total += member.size
                if total > MAX_ARTIFACT_BYTES:
                    raise ArtifactError(path, "unpacked size over 256 MiB")
                handle = tar.extractfile(member)
                members[PurePosixPath(member.name).as_posix()] = handle.read() if handle else b""
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ArtifactError(path, f"not a readable artifact ({exc})") from None
    return members


def verify_artifact(
    path: Path,
    keyring: Keyring,
    *,
    expected_sha256: str | None = None,
    allow: frozenset[str] = frozenset({"official"}),
) -> VerifiedArtifact:
    """Check everything before a single byte is written. ``allow`` ⊆ {official, community}."""
    if not path.is_file():
        raise ArtifactError(path, "no such file", "`skyloft module pack` prints the path it writes")
    digest = sha256_file(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ArtifactError(
            path, f"sha256 {digest[:12]}… does not match the registry's {expected_sha256[:12]}…",
            "the download is corrupted or tampered with; do not install it",
        )  # fmt: skip
    members = _read_members(path)
    if CHECKSUMS not in members:
        raise ArtifactError(path, f"no {CHECKSUMS}", "build artifacts with `skyloft module pack`")
    checksums = members[CHECKSUMS]
    listed: dict[str, str] = {}
    for line in checksums.decode("utf-8", "replace").splitlines():
        if line.strip():
            value, _, name = line.partition("  ")
            listed[name] = value
    content = {k: v for k, v in members.items() if k not in (CHECKSUMS, SIGNATURE)}
    if set(listed) != set(content):
        raise ArtifactError(
            path,
            f"files differ from {CHECKSUMS} (missing {sorted(set(listed) - set(content))}, "
            f"extra {sorted(set(content) - set(listed))})",
        )
    for name, data in content.items():
        if hashlib.sha256(data).hexdigest() != listed[name]:
            raise ArtifactError(path, f"{name}: checksum mismatch", "the artifact was modified")

    signer: str | None = None
    trust: Trust = "community"
    if SIGNATURE in members:
        found = keyring.identify(checksums, members[SIGNATURE])
        if found is None:
            raise ArtifactError(
                path, "signature does not match any trusted key",
                "if you trust the author: skyloft trust add <name> <public key>",
            )  # fmt: skip
        signer, trust, _ = found
    if trust not in allow:
        raise ArtifactError(
            path, f"trust level '{trust}' is not allowed here"
            + ("" if signer else " (unsigned)"),
            "community modules install with --trust community (and run in a container)",
        )  # fmt: skip

    if "module.toml" not in content:
        raise ArtifactError(path, "no module.toml at the archive root")
    manifest = parse_manifest_text(content["module.toml"].decode("utf-8"), path / "module.toml")
    return VerifiedArtifact(path, digest, manifest, trust, signer, content)


def extract(artifact: VerifiedArtifact, into: Path) -> Path:
    """Write the verified bytes (never the archive again) into an empty staging dir."""
    into.mkdir(parents=True, exist_ok=False)
    for name, data in artifact.files.items():
        target = into / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return into


# -- registry -----------------------------------------------------------------

Fetch = Callable[[str], bytes]


def http_fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as response:  # registry URL set by the operator
        return response.read()


def artifact_url_problem(registry_url: str, url: str) -> str | None:
    """Why a registry index may not send the core to ``url`` (SSRF), or ``None``.

    The index is remote data: a compromised registry must not make the core request an
    internal address. Same origin as the registry is fine (the operator chose it); anything
    else must be https to a host name or a public IP literal.
    """
    reg, art = urlsplit(registry_url), urlsplit(url)
    if (art.scheme, art.netloc) == (reg.scheme, reg.netloc):
        return None
    if art.scheme != "https":
        return f"scheme '{art.scheme}' on another host than the registry"
    host = art.hostname or ""
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return f"host '{host}' is local"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if not ip.is_global:
        return f"address {ip} is not public"
    return None


@dataclass(frozen=True)
class Release:
    module: str
    version: str
    url: str
    sha256: str
    sdk: str


def _offer(release: Release, about: dict) -> Offer:
    size, permissions = about.get("size"), about.get("permissions")
    provides = [parse_ref(str(ref)) for ref in about.get("provides") or []]
    requires = [parse_ref(str(ref)) for ref in about.get("requires") or []]
    return Offer(
        id=release.module,
        name=str(about.get("name") or release.module),
        description=str(about.get("description") or ""),
        version=release.version,
        provides={name: version or default_version(name) for name, version in provides},
        requires={name: wanted or default_range(name) for name, wanted in requires},
        signer=str(about["signer"]) if about.get("signer") else None,
        license=str(about["license"]) if about.get("license") else None,
        homepage=str(about["homepage"]) if about.get("homepage") else None,
        size=size if isinstance(size, int) else None,
        permissions=permissions if isinstance(permissions, dict) else {},
    )


class RegistryClient:
    """``registry.json`` → releases; artifacts cached by sha256, so a re-install is offline.

    Format: ``{"modules": {"<id>": {"versions": {"<v>": {"url", "sha256", "sdk"}}}}}``, plus
    what the module says of itself (name, description, contracts, permissions, ``signer``), for
    display and to work out what it needs. ``<id>/README.md`` is the newest release's.
    A relative ``url`` is resolved against the registry URL.
    """

    def __init__(self, url: str, cache_dir: Path, fetch: Fetch = http_fetch) -> None:
        self.url = url
        self.cache_dir = cache_dir
        self.fetch = fetch

    def index(self) -> dict:
        cached = self.cache_dir / "registry.json"
        try:
            raw = self.fetch(self.url)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(raw)
        except OSError:
            if not cached.is_file():
                raise ArtifactError(
                    self.url, "registry unreachable and nothing cached",
                    "check the network, or install from a local artifact file",
                ) from None  # fmt: skip
            raw = cached.read_bytes()  # offline: the last index seen
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ArtifactError(self.url, f"registry index is not JSON ({exc})") from None

    def releases(self, module_id: str) -> list[Release]:
        entry = (self.index().get("modules") or {}).get(module_id)
        if not entry:
            raise ArtifactError(self.url, f"no module '{module_id}' in the registry")
        return self._releases(module_id, entry)

    def _releases(self, module_id: str, entry: dict) -> list[Release]:
        base = self.url.rsplit("/", 1)[0]
        out = []
        for version, info in (entry.get("versions") or {}).items():
            url = info["url"] if "://" in info["url"] else f"{base}/{info['url']}"
            out.append(Release(module_id, version, url, info["sha256"], info.get("sdk", "^1.0")))
        return sorted(out, key=lambda r: Version(r.version))

    def resolve(self, module_id: str, version: str | None = None) -> Release:
        """The newest release whose SDK range accepts this core (or exactly ``version``)."""
        entry = (self.index().get("modules") or {}).get(module_id)
        if not entry:
            raise ArtifactError(self.url, f"no module '{module_id}' in the registry")
        if version is not None:
            for release in self._releases(module_id, entry):
                if release.version == version:
                    return release
            raise ArtifactError(self.url, f"{module_id}: no version {version} in the registry")
        return self._newest(module_id, entry)

    def _newest(self, module_id: str, entry: dict) -> Release:
        compatible = [
            r
            for r in self._releases(module_id, entry)
            if Version(SDK_VERSION) in SpecifierSet(normalize_sdk(r.sdk))
        ]
        if not compatible:
            raise ArtifactError(
                self.url, f"{module_id}: no release supports SDK {SDK_VERSION}",
                "upgrade Skyloft, or pin an older module version",
            )  # fmt: skip
        return compatible[-1]

    def catalog(self) -> list[Offer]:
        """Every module with a release for this core: its newest one and what it says of itself.

        The words come from the index, which is not signed: they are for display. What gets
        installed is decided by ``verify_artifact`` alone.
        """
        modules = self.index().get("modules")
        out = []
        for module_id in sorted(modules if isinstance(modules, dict) else {}):
            try:
                release = self._newest(module_id, modules[module_id])
            except (ArtifactError, AttributeError, KeyError, TypeError, ValueError):
                continue  # one broken entry, or none for this core: the others still show
            about = modules[module_id]["versions"][release.version]
            try:
                out.append(_offer(release, about))
            except (AttributeError, TypeError, ValueError):
                out.append(Offer(module_id, module_id, version=release.version))
        return out

    def offer(self, module_id: str, version: str) -> Offer:
        """One exact release."""
        release = self.resolve(module_id, version)
        return _offer(release, self.index()["modules"][module_id]["versions"][version])

    def readme(self, module_id: str) -> str | None:
        """The README the registry keeps next to a module; for display, like the index."""
        try:
            raw = self.fetch(f"{self.url.rsplit('/', 1)[0]}/{module_id}/{README}")
        except OSError:
            return None
        return raw[:MAX_README_BYTES].decode("utf-8", "replace")

    def download(self, release: Release) -> Path:
        target = self.cache_dir / "artifacts" / f"{release.sha256}.tar.gz"
        if target.is_file() and sha256_file(target) == release.sha256:
            return target
        problem = artifact_url_problem(self.url, release.url)
        if problem:
            raise ArtifactError(
                release.url, f"refused: {problem}",
                "a registry may point at its own host, or at a public https host",
            )  # fmt: skip
        target.parent.mkdir(parents=True, exist_ok=True)
        data = self.fetch(release.url)
        partial = target.with_suffix(".partial")
        partial.write_bytes(data)
        partial.replace(target)
        return target  # verify_artifact checks the sha256 against the release


# -- registry publishing ----------------------------------------------------------

REGISTRY_INDEX = "registry.json"


def publish(
    artifact: Path, registry_dir: Path, keyring: Keyring, *, allow_unsigned: bool = False
) -> Release:
    """Add a verified artifact to a static registry directory (``registry.json`` + files).

    The directory is what a web server or a git host serves as-is. Releases are immutable:
    the same version with other bytes is refused.
    """
    verified = verify_artifact(artifact, keyring, allow=frozenset({"official", "community"}))
    if verified.signer is None and not allow_unsigned:
        raise ArtifactError(
            artifact, "unsigned: a registry only serves signed releases",
            "pack it with --key (or pass --allow-unsigned for a private test registry)",
        )  # fmt: skip
    manifest = verified.manifest
    relative = f"{manifest.id}/{manifest.id}-{manifest.version}.tar.gz"
    index_path = registry_dir / REGISTRY_INDEX
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    versions = (
        index.setdefault("modules", {}).setdefault(manifest.id, {}).setdefault("versions", {})
    )
    existing = versions.get(manifest.version)
    if existing and existing["sha256"] != verified.sha256:
        raise ArtifactError(
            artifact, f"{manifest.id} {manifest.version} is already published with other bytes",
            "releases are immutable: bump the version in module.toml",
        )  # fmt: skip
    target = registry_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(artifact.read_bytes())
    versions[manifest.version] = {
        "url": relative,
        "sha256": verified.sha256,
        "sdk": manifest.module.sdk,
        "name": manifest.module.name,
        "description": manifest.module.description,
        "license": manifest.module.license,
        "homepage": manifest.module.homepage,
        "size": target.stat().st_size,
        "provides": [f"{name}@{v}" for name, v in manifest.provides.versions.items()],
        "requires": [f"{name}@{v}" for name, v in manifest.requires.versions.items()],
        "permissions": manifest.permissions.model_dump(exclude_defaults=True),
        "signer": verified.signer,
    }
    if manifest.version == max(versions, key=Version) and README in verified.files:
        (target.parent / README).write_bytes(verified.files[README])
    index.setdefault("format", 1)
    partial = index_path.with_suffix(".partial")
    partial.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    partial.replace(index_path)
    return Release(manifest.id, manifest.version, relative, verified.sha256, manifest.module.sdk)
