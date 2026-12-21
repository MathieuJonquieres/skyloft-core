"""P03-03: runtime tabs from the registry, lazy bundles, one error boundary per tab."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from tests.browser import browser_page, live_server
from tests.helpers import MINIMAL, modules_root, settings_for, write_module

SHARED = 'shared = ["react", "react-dom", "@skyloft/sdk"]'


def ui(tabs: str, entry: str = "ui/dist/index.js") -> str:
    return f'\n[ui]\nentry = "{entry}"\n{SHARED}\ntabs = [\n{tabs}\n]\n'


GOOD = """\
import { createElement, useState } from 'react';
export default function Notes({ tab }) {
  const [count, setCount] = useState(0);
  return createElement('button', { onClick: () => setCount(count + 1) },
    `${tab}: ${count}`);
}
"""
CRASHES = """\
export default function Broken() { throw new Error('render exploded'); }
"""


def add_module(root: Path, module_id: str, tabs: str, bundle: str | None) -> None:
    path = write_module(root, module_id, MINIMAL.replace('"demo"', f'"{module_id}"') + ui(tabs))
    if bundle is not None:
        (path / "ui" / "dist").mkdir(parents=True)
        (path / "ui" / "dist" / "index.js").write_text(bundle, encoding="utf-8")


def as_role(role: Role):
    def resolve(_request):
        return Principal(id=role.value, name=role.value, role=role, auth="test")

    return resolve


def instance(tmp_path: Path) -> Path:
    root = modules_root(tmp_path)
    add_module(
        root,
        "notes",
        '{ id = "list", label = "Notes", order = 20 },\n'
        '{ id = "admin", label = "Notes admin", group = "tools", audience = "admin" },',
        GOOD,
    )
    add_module(root, "broken", '{ id = "main", label = "Broken", order = 10 },', CRASHES)
    add_module(root, "missing", '{ id = "main", label = "Missing", order = 30 },', None)
    return root


def test_tabs_are_grouped_ordered_and_filtered_by_role(tmp_path: Path) -> None:
    root = instance(tmp_path)
    app = create_app(settings_for(tmp_path, root), principal_resolver=as_role(Role.MEMBER))
    body = TestClient(app).get("/api/shell/tabs").json()

    assert body["principal"]["role"] == "member"
    order = [(tab["id"], tab["allowed"]) for tab in body["tabs"]]
    assert order == [
        ("broken:main", True),
        ("notes:list", True),
        ("missing:main", True),
        ("notes:admin", False),  # group "tools" after "main"; shown disabled
    ]
    notes = body["tabs"][1]
    assert notes["entry"] == "/api/m/notes/ui/index.js"
    assert notes["tab"] == "list" and notes["module"] == "notes"


def test_an_admin_may_open_the_admin_tab(tmp_path: Path) -> None:
    app = create_app(
        settings_for(tmp_path, instance(tmp_path)), principal_resolver=as_role(Role.ADMIN)
    )
    tabs = TestClient(app).get("/api/shell/tabs").json()["tabs"]
    assert all(tab["allowed"] for tab in tabs)


def test_a_failed_module_has_no_tab(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    add_module(root, "notes", '{ id = "list", label = "Notes" },', GOOD)
    (root / "notes" / "backend" / "main.py").write_text("raise RuntimeError('boom')\n")
    tabs = TestClient(create_app(settings_for(tmp_path, root))).get("/api/shell/tabs").json()
    assert tabs["tabs"] == []


def test_tabs_load_lazily_and_a_broken_tab_stays_contained(tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, instance(tmp_path)))
    with live_server(app) as url, browser_page() as page:
        requested: list[str] = []
        page.on("request", lambda request: requested.append(request.url))
        page.goto(url + "/")
        page.wait_for_selector("[data-tabs] a[data-tab='notes:list']")
        labels = page.locator("[data-tabs] a").all_inner_texts()
        assert labels == ["Broken", "Notes", "Missing", "Notes admin"]
        assert not any("/ui/" in item for item in requested)  # nothing loaded yet

        page.click("text=Broken")
        page.wait_for_selector("[data-tab-error='broken:main']")
        assert "render exploded" in page.inner_text("[data-view]")

        page.click("text=Missing")
        page.wait_for_selector("[data-tab-error='missing:main']")

        page.click("[data-tabs] a[data-tab='notes:list']")
        button = page.wait_for_selector("[data-view] button")
        button.click()
        page.wait_for_function(
            "document.querySelector('[data-view] button').textContent === 'list: 1'"
        )
        # The shell itself survived every failure.
        assert page.inner_text("h1") == "Skyloft"
        assert any(item.endswith("/api/m/notes/ui/index.js") for item in requested)
