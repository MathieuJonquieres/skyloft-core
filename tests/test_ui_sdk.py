"""P03-04: UI SDK — principal, permissions, settings, API client, toast and dialog."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

MANIFEST = (
    MINIMAL
    + """
[settings]
schema = "settings.json"

[access]
"demo:read" = "guest"
"demo:write" = "admin"

[ui]
entry = "ui/dist/index.js"
shared = ["react", "react-dom", "@skyloft/sdk"]
tabs = [{ id = "main", label = "Demo", audience = "guest" }]
"""
)
SCHEMA = {
    "type": "object",
    "properties": {
        "greeting": {"type": "string", "default": "hi there"},
        "token": {"type": "string", "format": "secret", "default": "s3cr3t"},
    },
}
BUNDLE = """\
import { createElement as h, useState } from 'react';
import { api, usePrincipal, usePermission, useSettings, toast, confirm } from '@skyloft/sdk';

export default function Tab() {
  const { principal } = usePrincipal();
  const canRead = usePermission('demo:read');
  const canWrite = usePermission('demo:write');
  const { values } = useSettings('demo');
  const [reply, setReply] = useState('');
  const call = async () => setReply((await api.module('demo').get('/ping')).ok ? 'pong' : 'no');
  const fail = () => api.module('demo').get('/missing').catch(toast);
  const ask = async () => setReply(String(await confirm({ title: 'Sure?', ok: 'Yes' })));
  return h('div', null,
    h('p', { id: 'who' }, principal ? `${principal.name}/${principal.role}` : '...'),
    h('p', { id: 'perm' }, `${canRead}/${canWrite}`),
    h('p', { id: 'settings' }, values ? JSON.stringify(values) : '...'),
    h('button', { id: 'call', onClick: call }, 'call'),
    h('button', { id: 'fail', onClick: fail }, 'fail'),
    h('button', { id: 'ask', onClick: ask }, 'ask'),
    h('p', { id: 'reply' }, reply));
}
"""


def member(_request):
    return Principal(id="ada", name="Ada", role=Role.MEMBER, auth="test")


def instance(tmp_path: Path):
    root = modules_root(tmp_path)
    path = write_module(root, "demo", MANIFEST)
    (path / "settings.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    (path / "ui" / "dist").mkdir(parents=True)
    (path / "ui" / "dist" / "index.js").write_text(BUNDLE, encoding="utf-8")
    return create_app(settings_for(tmp_path, root), principal_resolver=member)


def test_me_and_permissions_answer_for_the_caller(tmp_path: Path) -> None:
    client = TestClient(instance(tmp_path))
    assert client.get("/api/shell/me").json() == {"id": "ada", "name": "Ada", "role": "member"}
    granted = client.get(
        "/api/shell/permissions", params=[("name", "demo:read"), ("name", "demo:write")]
    ).json()
    assert granted == {"demo:read": True, "demo:write": False}


def test_module_settings_are_readable_without_their_secrets(tmp_path: Path) -> None:
    client = TestClient(instance(tmp_path))
    body = client.get("/api/shell/settings/demo").json()
    assert body == {"module": "demo", "values": {"greeting": "hi there"}}
    missing = client.get("/api/shell/settings/nope")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    # Writing stays operator-only.
    assert client.put("/api/system/settings/module:demo", json={}).status_code == 403


def test_a_module_tab_uses_the_sdk(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + "/#/m/demo/main")
        expect = page_expect()
        expect(page.locator("#who")).to_have_text("Ada/member")
        expect(page.locator("#perm")).to_have_text("true/false")
        expect(page.locator("#settings")).to_have_text('{"greeting":"hi there"}')

        page.click("#call")
        expect(page.locator("#reply")).to_have_text("pong")

        page.click("#fail")
        toast = page.wait_for_selector(".sdk-toast[data-kind='error']")
        assert "request " in toast.inner_text()  # the id to quote in a bug report

        page.click("#ask")
        page.click("dialog button[value='yes']")
        expect(page.locator("#reply")).to_have_text("true")
        assert errors == []
