"""P03-06: the shipped `hello` tab renders in the shell, on a phone viewport."""

from __future__ import annotations

from pathlib import Path

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import REPO, settings_for

PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}


def as_role(role: Role):
    def resolve(_request):
        return Principal(id=role.value, name=role.value.title(), role=role, auth="test")

    return resolve


def test_hello_tab_on_a_phone(tmp_path: Path) -> None:
    app = create_app(
        settings_for(tmp_path, REPO / "modules"), principal_resolver=as_role(Role.MEMBER)
    )
    with live_server(app) as url, browser_page(**PHONE) as page:
        expect = page_expect()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + "/")
        tab = page.locator("[data-tabs] a[data-tab='hello:hello']")
        expect(tab).to_be_hidden()  # in the closed drawer
        page.locator("[data-menu]").tap()
        expect(tab).to_be_visible()
        page.wait_for_timeout(300)  # the drawer slides in
        box = tab.bounding_box()
        assert box is not None and box["x"] + box["width"] <= 390 and box["height"] >= 44

        tab.tap()
        expect(page.locator("[data-hello-message]")).to_have_text("hello from a module")
        expect(page.locator(".hello")).to_contain_text("Signed in as Member (member)")
        page.fill("input[name=text]", "ping")
        page.locator("button[type=submit]").tap()
        expect(page.locator("[data-hello-echo]")).to_have_text("ping")
        assert errors == []


def test_a_guest_sees_echo_disabled(tmp_path: Path) -> None:
    app = create_app(
        settings_for(tmp_path, REPO / "modules"), principal_resolver=as_role(Role.GUEST)
    )
    with live_server(app) as url, browser_page(**PHONE) as page:
        expect = page_expect()
        page.goto(url + "/#/m/hello/hello")
        expect(page.locator("[data-hello-message]")).to_have_text("hello from a module")
        expect(page.locator("button[type=submit]")).to_be_disabled()
        expect(page.locator(".hello")).to_contain_text("Echo needs the member role.")
