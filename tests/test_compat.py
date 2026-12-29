"""P10-03: the compatibility policy, enforced.

A module pinned to ``^1.0`` loads on every 1.x and is refused on 2.0 with a hint; the core
loads module API N and N-1 and warns on N-1; deprecated names live for one minor at least
and go away at the next major only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from packaging.version import Version

import skyloft.core.manifest as manifest_module
import skyloft.sdk as sdk
from skyloft.app import create_app
from skyloft.core.manifest import supported_apis
from tests.helpers import MINIMAL, modules_root, settings_for, write_module


def boot(tmp_path: Path, manifest: str = MINIMAL):
    root = modules_root(tmp_path)
    write_module(root, "demo", manifest)
    client = TestClient(create_app(settings_for(tmp_path, root)))
    return client, client.app.state.skyloft.registry.get("demo")


@pytest.mark.parametrize("sdk_version", ["1.0.0", "1.1.0", "1.7.3", "1.99.0"])
def test_a_caret_1_module_loads_on_every_1_x(tmp_path, monkeypatch, sdk_version: str) -> None:
    monkeypatch.setattr(manifest_module, "SDK_VERSION", sdk_version)
    client, module = boot(tmp_path)
    assert module.state == "ok", module.error
    assert client.get("/api/m/demo/ping").json() == {"ok": True}


def test_a_caret_1_module_is_refused_on_2_0_and_the_core_keeps_serving(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(manifest_module, "SDK_VERSION", "2.0.0")
    client, module = boot(tmp_path)
    assert module.state == "failed"
    assert "module.sdk: requires SDK ^1.0 but this core provides 2.0.0" in module.error
    assert 'hint: install a release of the module made for SDK ^2.0 (sdk = "^2.0")' in module.error
    assert client.get("/api/health").status_code == 200


def test_a_module_ahead_of_the_core_asks_to_upgrade_skyloft(tmp_path) -> None:
    _, module = boot(tmp_path, MINIMAL.replace('sdk = "^1.0"', 'sdk = "^1.4"'))
    assert module.state == "failed"
    assert "requires SDK ^1.4" in module.error and "hint: upgrade Skyloft" in module.error


def test_supported_api_majors_are_n_and_n_minus_1() -> None:
    assert supported_apis(1) == (1,)
    assert supported_apis(2) == (1, 2)
    assert supported_apis(5) == (4, 5)


@pytest.mark.parametrize(
    ("core_api", "module_api", "state", "text"),
    [
        (2, 2, "ok", None),
        (
            2,
            1,
            "ok",
            "module API v1 is the previous major: it still loads, support ends with API v3",
        ),
        (2, 3, "failed", "hint: upgrade Skyloft"),
        (3, 1, "failed", "module API v1 is no longer supported (this core loads v2, v3)"),
    ],
)
def test_api_majors(tmp_path, monkeypatch, core_api, module_api, state, text) -> None:
    monkeypatch.setattr(manifest_module, "MODULE_API", core_api)
    _, module = boot(tmp_path, MINIMAL.replace('api = "1"', f'api = "{module_api}"'))
    assert module.state == state, module.error
    if text and state == "ok":
        assert any(text in w for w in module.warnings), module.warnings
    elif text:
        assert text in module.error


def test_deprecations_live_until_the_next_major_only() -> None:
    major = Version(sdk.SDK_VERSION).major
    for name, (replacement, removal) in sdk.DEPRECATED.items():
        assert replacement in sdk.__all__, name
        assert Version(removal) == Version(f"{major + 1}.0"), f"{name}: removal {removal}"
        assert name not in sdk.__all__, f"{name}: deprecated names leave __all__"


@pytest.mark.parametrize(
    ("wanted", "core", "hint"),
    [
        ("^1.0", "1.4.0", None),
        (">=1.0,<2", "1.0.0", None),
        ("^1.2", "1.0.0", "hint: upgrade Skyloft"),
        ("^1.0", "2.0.0", "hint: install a release of the module made for this core"),
    ],
)
def test_the_core_range_of_a_module_is_enforced(tmp_path, monkeypatch, wanted, core, hint) -> None:
    monkeypatch.setattr(manifest_module, "__version__", core)
    _, module = boot(tmp_path, MINIMAL + f'\n[requires]\nskyloft = "{wanted}"\n')
    if hint is None:
        assert module.state == "ok", module.error
    else:
        assert module.state == "failed" and hint in module.error
        assert (
            f"requires.skyloft: requires Skyloft {wanted} but this core is {core}" in module.error
        )


def test_an_invalid_core_range_names_the_field(tmp_path) -> None:
    _, module = boot(tmp_path, MINIMAL + '\n[requires]\nskyloft = "one"\n')
    assert module.state == "failed" and "requires.skyloft: invalid version range" in module.error


def test_the_documented_manifests_load_on_this_core() -> None:
    root = Path(__file__).resolve().parents[1]
    fmt = (root / "docs/planning/module-format.md").read_text(encoding="utf-8")
    documented = fmt.split("## Manifest", 1)[1].split("```toml\n", 1)[1].split("```", 1)[0]
    example = (root / "specs/examples/module.toml").read_text(encoding="utf-8")
    for text in (documented, example):
        manifest_module.parse_manifest(text, Path("module.toml"))
