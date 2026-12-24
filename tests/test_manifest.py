"""Manifest validation must produce an action, not a traceback."""

from __future__ import annotations

import pytest

from skyloft.core.errors import ManifestError
from skyloft.core.manifest import load_manifest, normalize_sdk
from tests.helpers import MINIMAL, REPO, modules_root, write_module


def parse(tmp_path, text: str):
    path = write_module(modules_root(tmp_path), "demo", text)
    return load_manifest(path / "module.toml")


def test_reference_module_is_valid():
    manifest, warnings = load_manifest(REPO / "modules" / "hello" / "module.toml")

    assert manifest.id == "hello"
    assert manifest.version == "0.1.0"
    assert warnings == []
    assert [tab.id for tab in manifest.ui.tabs] == ["hello"]
    assert manifest.access["hello:read"] == "guest"
    assert manifest.entry.health == "backend.main:health"


def test_extra_key_is_rejected_with_a_hint(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL + "\n[extra]\nfoo = 1\n")

    message = str(excinfo.value)
    assert "extra" in message
    assert "remove the unknown key" in message


def test_invalid_module_id(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL.replace('id = "demo"', 'id = "Demo_Module"'))

    assert "kebab-case" in str(excinfo.value)


def test_invalid_version(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL.replace('version = "0.1.0"', 'version = "v1"'))

    assert "semver" in str(excinfo.value)


def test_unsupported_module_api(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL.replace('api = "1"', 'api = "2"'))

    assert "module.api: module API v2 is newer than this core" in str(excinfo.value)
    assert "hint: upgrade Skyloft" in str(excinfo.value)


def test_sdk_range_that_the_core_cannot_satisfy(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL.replace('sdk = "^1.0"', 'sdk = "^9.0"'))

    assert "requires SDK ^9.0 but this core provides 1.0.0" in str(excinfo.value)


def test_tabs_without_a_bundle_entry(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL + '\n[ui]\ntabs = [{ id = "x", label = "X" }]\n')

    assert "[ui].entry is required" in str(excinfo.value)


def test_module_may_not_ship_its_own_react(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(
            tmp_path,
            MINIMAL + '\n[ui]\nentry = "ui/dist/index.js"\nshared = ["react"]\n',
        )

    assert "may never ship its own copy of React" in str(excinfo.value)


def test_duplicate_tab_ids(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(
            tmp_path,
            MINIMAL
            + '\n[ui]\nentry = "ui/dist/index.js"\n'
            + 'shared = ["react", "react-dom", "@skyloft/sdk"]\n'
            + 'tabs = [{ id = "x", label = "X" }, { id = "x", label = "Y" }]\n',
        )

    assert "duplicate tab ids" in str(excinfo.value)


def test_python_module_requires_a_backend(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL.replace('backend = "backend.main:register"', ""))

    assert "backend is required" in str(excinfo.value)


def test_container_module_requires_a_compose_fragment(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(
            tmp_path,
            MINIMAL.replace('runtime = "python"', 'runtime = "container"').replace(
                'backend = "backend.main:register"', ""
            ),
        )

    assert "compose is required" in str(excinfo.value)


def test_toml_syntax_error_names_the_file(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        parse(tmp_path, MINIMAL + "\nbroken = \n")

    message = str(excinfo.value)
    assert "module.toml" in message
    assert "<toml>" in message


def test_unknown_contract_is_a_warning_not_an_error(tmp_path):
    manifest, warnings = parse(
        tmp_path,
        MINIMAL + '\n[requires]\ncontracts = ["invented.contract"]\n',
    )

    assert manifest.requires.contracts == ["invented.contract"]
    assert warnings and "unknown contract" in warnings[0]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("^1.0", ">=1.0,<2.0.0"),
        ("^1.2.3", ">=1.2.3,<2.0.0"),
        ("^0.2", ">=0.2,<0.3.0"),
        ("^0.0.3", ">=0.0.3,<0.0.4"),
        (">=1.0,<2", ">=1.0,<2"),
    ],
)
def test_caret_ranges_are_translated(raw: str, expected: str):
    assert normalize_sdk(raw) == expected
