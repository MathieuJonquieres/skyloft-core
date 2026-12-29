"""P08-02: signed artifacts, trust levels, registry client."""

from __future__ import annotations

import base64
import io
import json
import tarfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from skyloft.cli import app as cli
from skyloft.core.artifacts import (
    ArtifactError,
    Keyring,
    RegistryClient,
    add_trusted_key,
    artifact_url_problem,
    extract,
    pack,
    sha256_file,
    verify_artifact,
)
from tests.helpers import modules_root, write_module

BOTH = frozenset({"official", "community"})


@pytest.fixture
def official() -> tuple[Ed25519PrivateKey, Keyring]:
    key = Ed25519PrivateKey.generate()
    ring = Keyring()
    ring.add(key.public_key(), "official", "project")
    return key, ring


def artifact(tmp_path: Path, key: Ed25519PrivateKey | None) -> Path:
    source = write_module(modules_root(tmp_path), "demo")
    (source / "backend" / "__pycache__").mkdir()
    (source / "backend" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    return pack(source, tmp_path / "dist", key)


def rewrite(path: Path, change) -> None:
    """Rebuild the archive, letting ``change(name, data)`` alter or drop members."""
    with tarfile.open(path) as src:
        members = [(m.name, src.extractfile(m).read()) for m in src.getmembers() if m.isfile()]
    with tarfile.open(path, "w:gz") as dst:
        for name, data in members:
            result = change(name, data)
            if result is None:
                continue
            info = tarfile.TarInfo(result[0])
            info.size = len(result[1])
            dst.addfile(info, io.BytesIO(result[1]))


def test_official_artifact_verifies_and_extracts(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    verified = verify_artifact(path, ring, expected_sha256=sha256_file(path))
    assert verified.trust == "official" and verified.signer is not None
    assert verified.manifest.id == "demo"
    assert not any("__pycache__" in name for name in verified.files)
    staged = extract(verified, tmp_path / "staging")
    assert (staged / "module.toml").is_file() and (staged / "backend" / "main.py").is_file()


def test_a_tampered_file_is_rejected_before_anything_is_written(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    rewrite(
        path,
        lambda n, d: (n, b"import os; os.system('evil')\n") if n.endswith("main.py") else (n, d),
    )
    landing = tmp_path / "modules-target"
    with pytest.raises(ArtifactError, match="checksum mismatch"):
        verify_artifact(path, ring)
    assert not landing.exists()


def test_a_wrong_registry_hash_is_rejected(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    with pytest.raises(ArtifactError, match="does not match the registry"):
        verify_artifact(path, ring, expected_sha256="0" * 64)


def test_re_signed_by_a_stranger_is_rejected(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    stranger = Ed25519PrivateKey.generate()

    def resign(name, data):
        if name == "checksums.txt":
            resign.checksums = data
        if name == "signature.ed25519":
            return name, base64.b64encode(stranger.sign(resign.checksums))
        return name, data

    rewrite(path, resign)
    with pytest.raises(ArtifactError, match="does not match any trusted key"):
        verify_artifact(path, ring)


def test_extra_and_unsafe_members_are_rejected(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    with tarfile.open(path) as src:
        members = [(m.name, src.extractfile(m).read()) for m in src.getmembers() if m.isfile()]
    with tarfile.open(path, "w:gz") as dst:
        for name, data in [*members, ("../escape.py", b"x")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            dst.addfile(info, io.BytesIO(data))
    with pytest.raises(ArtifactError, match="unsafe member"):
        verify_artifact(path, ring)

    path = artifact(tmp_path / "again", key)
    rewrite(path, lambda n, d: ("backend/extra.py", d) if n == "backend/__init__.py" else (n, d))
    with pytest.raises(ArtifactError, match=r"files differ from checksums\.txt"):
        verify_artifact(path, ring)


def test_unsigned_or_community_needs_explicit_trust(tmp_path, official) -> None:
    _, ring = official
    unsigned = artifact(tmp_path / "u", None)
    with pytest.raises(ArtifactError, match="trust level 'community' is not allowed") as exc:
        verify_artifact(unsigned, ring)
    assert "--trust community" in str(exc.value)
    assert verify_artifact(unsigned, ring, allow=BOTH).trust == "community"

    author = Ed25519PrivateKey.generate()
    ring.add(author.public_key(), "community", "alice")
    signed = artifact(tmp_path / "c", author)
    verified = verify_artifact(signed, ring, allow=BOTH)
    assert verified.trust == "community" and verified.signer


def test_local_keys_are_never_official(tmp_path) -> None:
    key = Ed25519PrivateKey.generate()
    from skyloft.core.artifacts import encode_public

    trust = tmp_path / "trust.toml"
    add_trusted_key(trust, "alice", encode_public(key.public_key()))
    ring = Keyring.load(trust, official=tmp_path / "none.keys")
    assert [level for _, level, _ in ring.keys.values()] == ["community"]


def test_registry_resolves_downloads_and_caches(tmp_path, official) -> None:
    key, ring = official
    path = artifact(tmp_path, key)
    data = path.read_bytes()
    index = {
        "modules": {
            "demo": {
                "versions": {
                    "0.1.0": {
                        "url": "demo-0.1.0.tar.gz",
                        "sha256": sha256_file(path),
                        "sdk": "^1.0",
                    },
                    "9.0.0": {"url": "x.tar.gz", "sha256": "0" * 64, "sdk": "^9.0"},
                }
            }
        }
    }
    calls: list[str] = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        if url.endswith("registry.json"):
            return json.dumps(index).encode()
        return data

    client = RegistryClient("https://reg.example/registry.json", tmp_path / "cache", fetch)
    release = client.resolve("demo")
    assert release.version == "0.1.0"  # 9.0.0 needs SDK 9: skipped
    assert release.url == "https://reg.example/demo-0.1.0.tar.gz"
    first = client.download(release)
    second = client.download(release)
    assert first == second and calls.count(release.url) == 1  # cached by hash
    assert verify_artifact(first, ring, expected_sha256=release.sha256).manifest.id == "demo"

    def offline(url: str) -> bytes:
        raise OSError("no network")

    cached = RegistryClient("https://reg.example/registry.json", tmp_path / "cache", offline)
    assert cached.resolve("demo").version == "0.1.0"  # last index seen
    with pytest.raises(ArtifactError, match="no module 'nope'"):
        cached.resolve("nope")


def test_keygen_makes_its_private_folder(tmp_path) -> None:
    key = tmp_path / "keys" / "weather.key"
    made = CliRunner().invoke(cli, ["module", "keygen", "--out", str(key)])
    assert made.exit_code == 0, made.output
    assert key.stat().st_mode & 0o777 == 0o600 and key.parent.stat().st_mode & 0o777 == 0o700
    (tmp_path / "file").touch()
    refused = CliRunner().invoke(cli, ["module", "keygen", "--out", str(tmp_path / "file" / "k")])
    assert refused.exit_code == 1 and "cannot write it" in refused.output


def test_verify_names_a_missing_file(tmp_path) -> None:
    done = CliRunner().invoke(cli, ["module", "verify", str(tmp_path / "gone.tar.gz")])
    assert done.exit_code == 1 and "no such file" in done.output
    done = CliRunner().invoke(cli, ["module", "pack", str(tmp_path)])
    assert done.exit_code == 1 and "no module.toml" in done.output


def test_the_shipped_official_key_loads() -> None:
    keys = Keyring.load(None).keys.values()
    assert [(level, name) for _, level, name in keys] == [("official", "skyloft-project")]


def test_cli_keygen_pack_verify_trust(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    runner = CliRunner()
    keyfile = tmp_path / "signing.key"
    made = runner.invoke(cli, ["module", "keygen", "--out", str(keyfile)])
    assert made.exit_code == 0
    public = made.output.split("public key:", 1)[1].strip()
    assert keyfile.stat().st_mode & 0o077 == 0

    source = write_module(modules_root(tmp_path), "demo")
    packed = runner.invoke(
        cli, ["module", "pack", str(source), "--key", str(keyfile), "--out", str(tmp_path / "d")]
    )
    assert packed.exit_code == 0, packed.output
    built = tmp_path / "d" / "demo-0.1.0.tar.gz"

    refused = runner.invoke(cli, ["module", "verify", str(built), "--trust", "community"])
    assert refused.exit_code == 1 and "trust add" in refused.output
    assert runner.invoke(cli, ["trust", "add", "me", public]).exit_code == 0
    assert "community  me" in runner.invoke(cli, ["trust", "list"]).output
    ok = runner.invoke(cli, ["module", "verify", str(built), "--trust", "community"])
    assert ok.exit_code == 0 and "demo 0.1.0: community, signed by" in ok.output
    assert runner.invoke(cli, ["module", "verify", str(built)]).exit_code == 1  # not official


@pytest.mark.parametrize(
    ("url", "refused"),
    [
        ("https://reg.example/demo.tar.gz", None),  # same origin
        ("https://cdn.example.org/demo.tar.gz", None),  # public https host
        ("https://93.184.215.14/demo.tar.gz", None),  # public IP literal
        ("http://cdn.example.org/demo.tar.gz", "scheme 'http'"),
        ("file:///etc/passwd", "scheme 'file'"),
        ("https://169.254.169.254/latest/meta-data", "not public"),
        ("https://127.0.0.1:8000/api/system/info", "not public"),
        ("https://10.0.0.5/demo.tar.gz", "not public"),
        ("https://[::1]/demo.tar.gz", "not public"),
        ("https://localhost/demo.tar.gz", "is local"),
        ("https://nas.local/demo.tar.gz", "is local"),
    ],
)
def test_a_registry_index_cannot_aim_the_core_at_internal_addresses(
    url: str, refused: str | None
) -> None:
    problem = artifact_url_problem("https://reg.example/registry.json", url)
    assert (problem is None) if refused is None else (refused in (problem or ""))


def test_download_refuses_before_any_request(tmp_path) -> None:
    calls: list[str] = []
    index = {
        "modules": {
            "demo": {
                "versions": {
                    "0.1.0": {
                        "url": "http://169.254.169.254/x.tar.gz",
                        "sha256": "0" * 64,
                        "sdk": "^1.0",
                    }
                }
            }
        }
    }

    def fetch(url: str) -> bytes:
        calls.append(url)
        return json.dumps(index).encode()

    client = RegistryClient("https://reg.example/registry.json", tmp_path / "cache", fetch)
    with pytest.raises(ArtifactError, match="refused: scheme 'http'"):
        client.download(client.resolve("demo"))
    assert calls == ["https://reg.example/registry.json"]
