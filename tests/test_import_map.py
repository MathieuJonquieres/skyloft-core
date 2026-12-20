"""P03-02: one React for the whole page, resolved through a generated import map."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft import SDK_VERSION
from skyloft.app import create_app
from skyloft.core.manifest import SHARED_REQUIRED
from skyloft.shell import IMPORT_MAP, SHELL_DIR, import_map
from tests.browser import browser_page, live_server
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

UI = '\n[ui]\nentry = "ui/dist/index.js"\nshared = ["react", "react-dom", "@skyloft/sdk"]\n'

# Each bundle keeps React external, as a real module build would.
BUNDLE = """\
import * as React from 'react';
import { useState, createElement } from 'react';
import { SDK_VERSION } from '@skyloft/sdk';
export { React, SDK_VERSION };
export function Counter() {
  const [count] = useState(41);
  return createElement('span', null, String(count + 1));
}
"""


def _map_from(html: str) -> tuple[str, dict]:
    match = re.search(r'<script type="importmap">(.*?)</script>', html, re.S)
    assert match, "no import map in the shell"
    return match[1], json.loads(match[1])


def test_the_import_map_is_generated_from_the_hashed_assets(tmp_path: Path) -> None:
    client = TestClient(create_app(settings_for(tmp_path, modules_root(tmp_path))))
    response = client.get("/")
    script, mapping = _map_from(response.text)

    assert set(mapping["imports"]) == set(IMPORT_MAP)
    assert set(SHARED_REQUIRED) <= set(mapping["imports"])
    for url in mapping["imports"].values():
        asset = client.get(url)
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    # The inline map is allowed by its hash, not by 'unsafe-inline'.
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    csp = response.headers["content-security-policy"]
    assert f"'sha256-{digest}'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]


def test_the_map_comes_before_any_module_script() -> None:
    html = (SHELL_DIR / "index.html").read_text(encoding="utf-8")
    assert html.index("skyloft:importmap") < html.index('type="module"')


def test_vendored_files_import_only_shared_specifiers() -> None:
    imports = re.compile(r'(?:\bfrom|\bimport)\s*"([^"]+)"')
    for path in (SHELL_DIR / "assets").glob("react*.js"):
        foreign = set(imports.findall(path.read_text(encoding="utf-8"))) - set(IMPORT_MAP)
        assert not foreign, f"{path.name} imports {foreign}"


def test_the_js_sdk_reports_the_python_sdk_version() -> None:
    sdk = import_map(SHELL_DIR / "assets")["imports"]["@skyloft/sdk"].rsplit("/", 1)[1]
    assert f"'{SDK_VERSION}'" in (SHELL_DIR / "assets" / sdk).read_text(encoding="utf-8")


def test_two_bundles_share_one_react_instance(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    for module_id in ("alpha", "beta"):
        path = write_module(root, module_id, MINIMAL.replace('"demo"', f'"{module_id}"') + UI)
        (path / "ui" / "dist").mkdir(parents=True)
        (path / "ui" / "dist" / "index.js").write_text(BUNDLE, encoding="utf-8")
    app = create_app(settings_for(tmp_path, root))

    with live_server(app) as url, browser_page() as page:
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + "/")
        result = page.evaluate(
            """async () => {
              const a = await import('/api/m/alpha/ui/index.js');
              const b = await import('/api/m/beta/ui/index.js');
              const React = await import('react');
              const { createRoot } = await import('react-dom/client');
              const { flushSync } = await import('react-dom');
              const el = document.createElement('div');
              document.body.append(el);
              // A second React would throw "Invalid hook call" here.
              flushSync(() => createRoot(el).render(React.createElement(a.Counter)));
              return {
                same: a.React === b.React && a.React.useState === React.useState,
                text: el.textContent,
                sdk: a.SDK_VERSION,
              };
            }"""
        )
        assert result == {"same": True, "text": "42", "sdk": SDK_VERSION}
        assert errors == []
