"""P06-02: form metadata for the four field kinds; `hello` gets a form with no UI code."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from skyloft.app import create_app
from tests.helpers import REPO, settings_for

WEB = REPO / "skyloft" / "web"


def client(tmp_path) -> TestClient:
    return TestClient(create_app(settings_for(tmp_path, REPO / "modules")))


def test_hello_form_metadata(tmp_path) -> None:
    form = client(tmp_path).get("/api/system/settings/module:hello").json()
    fields = {f["key"]: f for f in form["fields"]}
    assert [f["key"] for f in form["fields"]] == ["greeting", "repeat", "shout", "tone"]
    assert {k: f["kind"] for k, f in fields.items()} == {
        "greeting": "string", "repeat": "number", "shout": "boolean", "tone": "enum",
    }  # fmt: skip
    assert fields["greeting"]["label"] == "Greeting" and fields["greeting"]["required"]
    assert fields["greeting"]["help"].startswith("Text returned")
    assert fields["repeat"]["min"] == 1 and fields["repeat"]["max"] == 5
    assert fields["tone"]["options"] == ["plain", "friendly", "formal"]
    assert fields["shout"]["default"] is False and fields["shout"]["value"] is False


def test_hello_reads_its_settings(tmp_path) -> None:
    c = client(tmp_path)
    assert c.get("/api/m/hello/greeting").json() == {"message": "hello from a module"}
    c.put("/api/system/settings/module:hello", json={"greeting": "hi", "repeat": 2, "shout": True})
    assert c.get("/api/m/hello/greeting").json() == {"message": "HI HI"}


def test_shell_renders_the_four_kinds_from_metadata() -> None:
    app_js = next((WEB / "assets").glob("app.*.js")).read_text(encoding="utf-8")
    module = re.search(r"import\('\./(settings\.[0-9a-f]{8}\.js)'\)", app_js)
    assert module, "the shell must load the settings renderer on #/settings"
    renderer = (WEB / "assets" / module.group(1)).read_text(encoding="utf-8")
    for kind in ("string(field)", "number(field)", "boolean(field)", "enum(field)"):
        assert kind in renderer
    assert "/api/system/settings" in renderer


def test_asset_names_match_their_content() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "hash_assets.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout
