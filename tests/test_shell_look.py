"""P03-09: the shell looks like the hub, stays readable, and its menu works everywhere."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from skyloft.app import create_app
from skyloft.shell import SHELL_DIR
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import MINIMAL, REPO, modules_root, settings_for, write_module

ASSETS = SHELL_DIR / "assets"
CSS = next(ASSETS.glob("shell.*.css")).read_text(encoding="utf-8")
ICONS = set(
    re.findall(r'^  "([a-z0-9-]+)": "<', next(ASSETS.glob("icons.*.js")).read_text("utf-8"), re.M)
)
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}


def tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--sky-([a-z-]+): ([^;]+);", block))


LIGHT = tokens(CSS.split(":root {", 1)[1].split("}", 1)[0])
SYSTEM_DARK = tokens(CSS.split(':root:not([data-theme="light"]) {', 1)[1].split("}", 1)[0])
DARK = tokens(CSS.split(':root[data-theme="dark"] {', 1)[1].split("}", 1)[0])


def luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one: str, two: str) -> float:
    low, high = sorted((luminance(one), luminance(two)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
def test_text_is_readable_on_every_background(theme: dict[str, str]) -> None:
    pairs = [("accent-text", "accent")]
    for ground in ("bg", "surface", "sidebar"):
        pairs += [
            (ink, ground) for ink in ("text", "muted", "link", "danger", "warning", "success")
        ]
    pairs += [("text", "hover"), ("muted", "hover")]
    low = {
        f"{ink} on {ground}": round(contrast(theme[ink], theme[ground]), 2)
        for ink, ground in pairs
        if contrast(theme[ink], theme[ground]) < 4.5
    }
    assert not low, low
    assert contrast("#ffffff", theme["danger-fill"]) >= 4.5


def test_the_two_dark_blocks_are_the_same() -> None:
    assert SYSTEM_DARK == DARK
    assert set(DARK) < set(LIGHT)  # sizes and shapes do not change with the theme


def test_every_icon_named_somewhere_exists_and_is_documented() -> None:
    named = re.findall(r'data-icon="([a-z0-9-]+)"', (SHELL_DIR / "index.html").read_text("utf-8"))
    for path in [
        *REPO.glob("modules/*/module.toml"),
        *REPO.glob("skyloft/templates/**/*.toml.tmpl"),
    ]:
        named += re.findall(r'icon = "([^"]+)"', path.read_text("utf-8"))
    assert named and set(named) <= ICONS
    text = (REPO / "docs/planning/module-format.md").read_text("utf-8").split("### Icons", 1)[1]
    assert set(re.findall(r"`([a-z0-9-]+)`", text.split("\n#", 1)[0])) == ICONS


def test_no_script_imports_a_lost_asset() -> None:
    for path in ASSETS.glob("*.js"):
        for name in re.findall(
            r"""['"]\./([a-z0-9-]+\.[0-9a-f]{8}\.js)['"]""", path.read_text("utf-8")
        ):
            assert (ASSETS / name).is_file(), f"{path.name} imports {name}"


BUNDLE = """
import { createElement as h } from 'react';
import { Badge, Field, Icon, PageTitle, Stack } from '@skyloft/sdk';
export default () => h(Stack, null,
  h(PageTitle, { actions: h(Badge, { state: 'ok' }, 'Ready') }, 'Look'),
  h(Icon, { name: 'server', id: 'known' }), h(Icon, { name: 'toString', id: 'unknown' }),
  h(Field, { label: 'On' }, h('input', { type: 'checkbox' })),
  h('button', { id: 'bare' }, 'Bare'));
"""


def instance(tmp_path: Path):
    root = modules_root(tmp_path)
    shutil.copytree(REPO / "modules" / "hello", root / "hello")
    tabs = (
        '[ui]\nentry = "ui/dist/index.js"\nshared = ["react", "react-dom", "@skyloft/sdk"]\ntabs = [\n'
        '  { id = "main", label = "Look", group = "apps", icon = "no-such-icon", audience = "guest" },\n]\n'
    )
    path = write_module(root, "demo", MINIMAL + tabs)
    (path / "ui" / "dist").mkdir(parents=True)
    (path / "ui" / "dist" / "index.js").write_text(BUNDLE, encoding="utf-8")
    return create_app(settings_for(tmp_path, root))


def test_the_menu_is_a_drawer_on_a_phone(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page(**PHONE) as page:
        expect = page_expect()
        page.goto(url + "/")
        toggle, link = page.locator("[data-menu]"), page.locator("a[data-tab='hello:hello']")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(link).to_be_hidden()
        toggle.tap()
        expect(link).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        assert page.evaluate("document.activeElement.closest('#menu') !== null")
        assert page.evaluate("document.querySelector('.sky-page').inert")
        page.keyboard.press("Escape")
        expect(link).to_be_hidden()
        assert page.evaluate("document.activeElement.hasAttribute('data-menu')")
        toggle.tap()
        page.locator("[data-backdrop]").tap(position={"x": 370, "y": 400})
        expect(link).to_be_hidden()
        toggle.tap()
        link.tap()
        expect(page.locator("h1:visible")).to_have_text("Hello")
        expect(link).to_be_hidden()
        assert not page.evaluate("document.querySelector('.sky-page').inert")


def test_the_menu_folds_on_a_wide_screen_and_remembers(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        menu = page.locator("#menu")
        expect(menu).to_be_visible()
        assert page.locator(".tab-group summary").all_inner_texts() == ["Main", "Apps"]
        page.click("[data-menu]")
        expect(menu).to_be_hidden()
        page.reload()
        expect(menu).to_be_hidden()
        page.click("[data-menu]")
        expect(menu).to_be_visible()


def test_home_has_a_tile_per_tab_and_hides_behind_a_view(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/")
        expect(page.locator("[data-tiles] a")).to_have_text(["Hello", "Look"])
        page.click("[data-tiles] a >> text=Look")
        expect(page.locator("h1:visible")).to_have_text("Look")
        page.click(".sky-brand")
        expect(page.locator("h1:visible")).to_have_text("Skyloft")
        assert page.locator("[data-view]").count() == 0


def test_home_says_how_to_get_a_first_module(tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, modules_root(tmp_path)))
    with live_server(app) as url, browser_page() as page:
        page.goto(url + "/")
        page_expect()(page.locator("[data-tiles]")).to_contain_text("skyloft module install")


def test_primitives_draw_icons_badges_and_switches(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        expect = page_expect()
        page.goto(url + "/#/m/demo/main")
        expect(page.locator(".sky-title .sky-badge")).to_have_text("Ready")
        shapes = "id => document.getElementById(id).innerHTML"
        puzzle = page.evaluate("document.querySelector(\"a[data-tab='demo:main'] svg\").innerHTML")
        assert page.evaluate(shapes, "known") not in ("", puzzle)
        assert page.evaluate(shapes, "unknown") == puzzle  # as in the menu
        expect(page.locator("input[type=checkbox]")).to_have_css("appearance", "none")
        expect(page.locator("#bare")).to_have_css("border-radius", "8px")


@pytest.mark.parametrize("view", ["", "system", "settings", "notifications", "m/hello/hello"])
def test_no_page_is_wider_than_a_phone(tmp_path: Path, view: str) -> None:
    with live_server(instance(tmp_path)) as url, browser_page(**PHONE) as page:
        page.goto(f"{url}/#/{view}")
        page_expect()(page.locator("h1:visible")).to_be_visible()
        page.wait_for_load_state("load")
        assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_a_plain_form_does_not_glue_its_button_to_the_field(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page() as page:
        page.goto(url + "/#/m/demo/main")
        page.locator(".sky-title").first.wait_for()
        gap = page.evaluate("""() => {
          const form = document.createElement('form');
          form.innerHTML = '<label class="sky-field">Item<input></label><button>Add</button>';
          document.querySelector('main').append(form);
          const [field, button] = form.children;
          return button.getBoundingClientRect().top - field.getBoundingClientRect().bottom;
        }""")
        assert gap >= 8
