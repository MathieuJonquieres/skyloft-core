"""P03-08: tab badges, links to an object, copy button."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from skyloft.core.badges import TOPIC
from skyloft.core.errors import ManifestError, SkyloftError
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

MANIFEST = (
    MINIMAL
    + """
[access]
"demo:write" = "guest"

[ui]
entry = "ui/dist/index.js"
shared = ["react", "react-dom", "@skyloft/sdk"]
tabs = [
  { id = "main", label = "Demo", audience = "guest" },
  { id = "team", label = "Team", audience = "member" },
]
"""
)
BACKEND = """
from skyloft.sdk import APIRouter, permission

router = APIRouter()


def register(ctx):
    @router.post("/badge/{tab}/{count}")
    @permission("demo:write")
    def badge(tab: str, count: int, to: str | None = None):
        ctx.badge(tab, count, to=to)

    ctx.badge("main", 2)
    register.ctx = ctx
    return router
"""
BUNDLE = """\
import { createElement as h, useEffect, useState } from 'react';
import { CopyButton } from '@skyloft/sdk';

export default function Tab({ tab, path }) {
  const [count, setCount] = useState(0);
  if (path === 'broken') throw new Error('bad object');
  return h('div', null,
    h('p', { id: 'path' }, `${tab}:${path}`),
    h('button', { id: 'count', onClick: () => setCount(count + 1) }, String(count)),
    h(CopyButton, { id: 'copy', text: 'skyloft start' }),
    h('textarea', { id: 'paste' }));
}
"""


def as_role(role: Role, principal_id: str | None = None):
    who = Principal(id=principal_id or role.value, name=role.value, role=role, auth="test")
    return lambda _request: who


def instance(tmp_path: Path, role: Role = Role.OWNER, principal_id: str | None = None):
    root = modules_root(tmp_path)
    path = write_module(root, "demo", MANIFEST, BACKEND)
    (path / "ui" / "dist").mkdir(parents=True, exist_ok=True)
    (path / "ui" / "dist" / "index.js").write_text(BUNDLE, encoding="utf-8")
    return create_app(settings_for(tmp_path, root), principal_resolver=as_role(role, principal_id))


def badges(app) -> dict[str, int]:
    return TestClient(app).get("/api/shell/badges").json()["badges"]


def test_a_module_sets_and_removes_a_badge(tmp_path: Path) -> None:
    app = instance(tmp_path)
    runtime = app.state.skyloft
    assert badges(app) == {"demo:main": 2}  # set while the module registered
    TestClient(app).post("/api/m/demo/badge/main/0")
    assert badges(app) == {}
    runtime.badges.set("demo", "main", None, audience="guest")
    assert badges(app) == {}


def test_a_badge_follows_the_audience_of_its_tab(tmp_path: Path) -> None:
    guest = instance(tmp_path, Role.GUEST)
    TestClient(guest).post("/api/m/demo/badge/team/5")
    assert badges(guest) == {"demo:main": 2}
    # Nor does a guest learn that something changed on that tab.
    runtime = guest.state.skyloft
    who = Principal(id="g", name="g", role=Role.GUEST, auth="test")
    seen = [e.data["tab"] for e in runtime.events.since(0, who)[0] if e.topic == TOPIC]
    assert seen == ["demo:main"]


def test_a_personal_badge_wins_and_stays_private(tmp_path: Path) -> None:
    app = instance(tmp_path, Role.MEMBER, "ada")
    TestClient(app).post("/api/m/demo/badge/main/9", params={"to": "ada"})
    TestClient(app).post("/api/m/demo/badge/main/4", params={"to": "bob"})
    runtime = app.state.skyloft
    assert badges(app) == {"demo:main": 9}
    others = Principal(id="eve", name="Eve", role=Role.MEMBER, auth="test")
    assert runtime.badges.visible(others, runtime.registry) == {"demo:main": 2}
    ada = Principal(id="ada", name="Ada", role=Role.MEMBER, auth="test")
    events = [e for e in runtime.events.since(0, ada)[0] if e.topic == TOPIC]
    assert [e.to for e in events] == [None, "ada"]
    assert all(set(e.data) == {"tab"} for e in events)  # the count is never broadcast


def test_an_unchanged_badge_is_not_announced(tmp_path: Path) -> None:
    app = instance(tmp_path)
    before = len(app.state.skyloft.events._buffer)
    TestClient(app).post("/api/m/demo/badge/main/2")
    assert len(app.state.skyloft.events._buffer) == before


def test_bad_badges_name_the_problem(tmp_path: Path) -> None:
    app = instance(tmp_path)
    module = app.state.skyloft.registry.get("demo")
    assert module.error is None
    import sys

    ctx = next(m for n, m in sys.modules.items() if n.endswith("demo.backend.main")).register.ctx
    with pytest.raises(ManifestError, match=r"tab 'nope', which is not declared"):
        ctx.badge("nope", 1)
    with pytest.raises(SkyloftError, match="negative"):
        ctx.badge("main", -1)
    with pytest.raises(SkyloftError, match="not a count"):
        ctx.badge("main", "3")


def test_the_menu_shows_badges_live(tmp_path: Path) -> None:
    app = instance(tmp_path)
    with live_server(app) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        badge = page.locator("a[data-tab='demo:main'] [data-badge]")
        expect(badge).to_have_text("2")
        expect(page.locator("a[data-tab='demo:team'] [data-badge]")).to_be_hidden()
        app.state.skyloft.badges.set("demo", "main", 120, audience="guest")
        expect(badge).to_have_text("99+")  # no reload
        app.state.skyloft.badges.set("demo", "main", 0, audience="guest")
        expect(badge).to_be_hidden()


def test_a_link_below_a_tab_opens_its_object(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/#/m/demo/main/chat%20one/2")
        expect(page.locator("#path")).to_have_text("main:chat one/2")
        expect(page.locator("a[data-tab='demo:main']")).to_have_attribute("aria-current", "")

        # Another object of the same tab: new prop, same component state.
        page.click("#count")
        page.evaluate("location.hash = '#/m/demo/main/two'")
        expect(page.locator("#path")).to_have_text("main:two")
        expect(page.locator("#count")).to_have_text("1")

        # An object that crashes the tab does not lock it.
        page.evaluate("location.hash = '#/m/demo/main/broken'")
        expect(page.locator("[data-tab-error]")).to_contain_text("bad object")
        page.evaluate("location.hash = '#/m/demo/main'")
        expect(page.locator("#path")).to_have_text("main:")

        page.evaluate("location.hash = '#/m/demo/team/x'")
        expect(page.locator("#path")).to_have_text("team:x")
        expect(page.locator("#count")).to_have_text("0")
        assert page.locator("[data-view]").count() == 1


def test_fast_navigation_leaves_one_view(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        page.goto(url + "/")
        page.wait_for_selector("a[data-tab='demo:main']")
        page.evaluate(
            "for (const h of ['#/m/demo/main/a', '#/system', '#/m/demo/team/b', '#/m/demo/main/c'])"
            " { location.hash = h; dispatchEvent(new HashChangeEvent('hashchange')); }"
        )
        page_expect()(page.locator("#path")).to_have_text("main:c")
        assert page.locator("[data-view]").count() == 1
        page.evaluate("location.hash = '#/m/demo/main/d'")
        page_expect()(page.locator("#path")).to_have_text("main:d")


@pytest.mark.parametrize("secure", [True, False])
def test_copy_button_copies_with_and_without_the_clipboard_api(tmp_path: Path, secure) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
        if not secure:  # what a browser gives a plain HTTP page
            page.add_init_script("Object.defineProperty(window, 'isSecureContext', {value: false})")
        page.goto(url + "/#/m/demo/main")
        page.click("#copy")
        page_expect()(page.locator("#copy")).to_have_text("Copied")
        page.focus("#paste")
        page.keyboard.press("ControlOrMeta+V")
        page_expect()(page.locator("#paste")).to_have_value("skyloft start")
