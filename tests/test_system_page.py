"""P03-07: UI SDK completion, audience-filtered bundles, module health, system page."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.api.events import format_event, format_resync
from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from skyloft.core.events import Event
from tests.browser import browser_page, live_server, page_expect
from tests.helpers import modules_root, settings_for, write_module

MANIFEST = """
[module]
id = "work"
name = "Work"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Jobs, failures and notifications for the system page."

[entry]
runtime = "python"
backend = "backend.main:register"

[requires]
contracts = ["notifications.transport"]

[[jobs]]
id = "crunch"
attempts = 1

[access]
"work:use" = "member"
"work:upload" = "member"

[ui]
entry = "ui/dist/index.js"
shared = ["react", "react-dom", "@skyloft/sdk"]
tabs = [{ id = "main", label = "Work", audience = "member" }]
"""

BACKEND = """
from skyloft.contracts.notifications import Notification
from skyloft.sdk import APIRouter, Request, permission

router = APIRouter()
CTX = {}


@router.post("/start")
@permission("work:use")
def start(request: Request, fail: bool = False):
    return {"job": CTX["ctx"].enqueue("crunch", {"fail": fail})}


@router.get("/boom")
@permission("work:use")
def boom(request: Request):
    raise RuntimeError("database melted")


@router.post("/notify")
@permission("work:use")
def notify(request: Request):
    who = CTX["ctx"].principal.id
    CTX["ctx"].contract("notifications.transport").send(
        Notification(recipient=who, title="Crunch finished", link="#/m/work/main")
    )
    return {"sent": True}


def register(ctx):
    CTX["ctx"] = ctx

    @ctx.job("crunch")
    def crunch(job):
        if job.payload.get("fail"):
            raise RuntimeError("ran out of numbers")
        job.progress(50, "halfway")
        return {"n": 42}

    return router
"""

BUNDLE = """\
import { createElement as h, useState } from 'react';
import { api, upload, useJob, useEvent, Button, Card, Field, Stack } from '@skyloft/sdk';

export default function Tab() {
  const [id, setId] = useState(null);
  const [seen, setSeen] = useState(0);
  const { job } = useJob(id);
  useEvent('core.job.*', () => setSeen((n) => n + 1));
  const [sent, setSent] = useState('');
  const start = async () => setId((await api.module('work').post('/start')).job);
  const send = async () => {
    const file = new File(['hello camera roll'], 'photo.jpg', { type: 'image/jpeg' });
    const steps = [];
    const done = await upload(file, { module: 'work', chunk: 5, onProgress: (p) => steps.push(p) });
    setSent(`${done.state} ${done.offset} ${steps.length}`);
  };
  return h(Stack, null,
    h(Card, null,
      h(Button, { id: 'start', kind: 'primary', onClick: start }, 'Start'),
      h('p', { id: 'state' }, job ? job.state : 'idle'),
      h('p', { id: 'result' }, job?.result ? String(job.result.n) : ''),
      h('p', { id: 'seen' }, seen > 0 ? 'live' : 'quiet'),
      h(Button, { id: 'send', onClick: send }, 'Upload'),
      h('p', { id: 'sent' }, sent)),
    h(Field, { label: 'Name', hint: 'shown to others' }, h('input', { id: 'name' })));
}
"""

PEOPLE = {
    "owner": Principal(),
    "max": Principal(id="max", name="Max", role=Role.MEMBER, auth="session"),
    "eve": Principal(id="eve", name="Eve", role=Role.MEMBER, auth="session"),
    "gus": Principal(id="gus", name="Gus", role=Role.GUEST, auth="session"),
}


def resolver(connection):
    who = connection.query_params.get("as") or connection.headers.get("x-user", "owner")
    return PEOPLE[who]


def instance(tmp_path: Path):
    root = modules_root(tmp_path)
    path = write_module(root, "work", MANIFEST, BACKEND)
    (path / "ui" / "dist").mkdir(parents=True)
    (path / "ui" / "dist" / "index.js").write_text(BUNDLE, encoding="utf-8")
    settings = settings_for(tmp_path, root)
    return create_app(settings, principal_resolver=resolver)


def as_(who: str) -> dict[str, str]:
    return {"x-user": who}


def wait_job(client: TestClient, job_id: str, who: str = "max") -> dict:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = client.get(f"/api/shell/jobs/{job_id}", headers=as_(who)).json()
        if job["state"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish")


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(instance(tmp_path), raise_server_exceptions=False) as c:
        yield c


def test_a_guest_never_receives_a_member_bundle(client: TestClient) -> None:
    url = "/api/m/work/ui/index.js"
    assert client.get(url, headers=as_("max")).status_code == 200
    refused = client.get(url, headers=as_("gus"))
    assert refused.status_code == 404 and "useJob" not in refused.text
    guest_tabs = client.get("/api/shell/tabs", headers=as_("gus")).json()["tabs"]
    assert guest_tabs == [{**guest_tabs[0], "allowed": False, "entry": None}]
    member_tabs = client.get("/api/shell/tabs", headers=as_("max")).json()["tabs"]
    assert member_tabs[0]["entry"] == url


def test_route_and_job_failures_surface_as_module_health(client: TestClient) -> None:
    def work() -> dict:
        modules = client.get("/api/system/modules").json()["modules"]
        return next(m for m in modules if m["id"] == "work")

    assert work()["health"] == "ok" and work()["last_error"] is None
    assert client.get("/api/m/work/boom", headers=as_("max")).status_code == 500
    last = work()
    assert last["health"] == "degraded" and last["state"] == "ok"
    assert last["last_error"]["where"] == "route"
    assert "database melted" in last["last_error"]["message"]

    job = client.post("/api/m/work/start?fail=true", headers=as_("max")).json()["job"]
    assert wait_job(client, job)["state"] == "failed"
    last = work()["last_error"]
    assert last["where"] == "job" and "ran out of numbers" in last["message"]


def test_use_job_reads_only_your_own_jobs(client: TestClient) -> None:
    job_id = client.post("/api/m/work/start", headers=as_("max")).json()["job"]
    done = wait_job(client, job_id)
    assert done["state"] == "done" and done["result"] == {"n": 42}
    assert "payload" not in done and "principal" not in done
    assert client.get(f"/api/shell/jobs/{job_id}", headers=as_("eve")).status_code == 404
    assert client.get(f"/api/shell/jobs/{job_id}").status_code == 200  # owner holds work:jobs
    assert client.get("/api/shell/jobs/nope", headers=as_("max")).status_code == 404

    events = client.app.state.skyloft.events
    mine = [e.topic for e in events.since(0, PEOPLE["max"])[0] if e.data.get("id") == job_id]
    assert mine[0] == "core.job.queued" and mine[-1] == "core.job.done"
    assert not [e for e in events.since(0, PEOPLE["eve"])[0] if e.data.get("id") == job_id]
    owner = [e.topic for e in events.since(0, PEOPLE["owner"])[0] if e.data.get("id") == job_id]
    assert owner.count("core.job.done") == 1  # no duplicate for a permission holder


def test_plain_stream_routes_by_topic_in_the_data() -> None:
    event = Event(1, "core.job.done", "core", "x:jobs", {"id": "j"}, "now")
    assert "event:" not in format_event(event, named=False)
    assert format_event(event).startswith("id: 1\nevent: core.job.done\n")
    assert '"topic": "resync"' in format_resync("gap", named=False)


PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}


def test_a_member_follows_a_job_live_on_a_phone(tmp_path: Path) -> None:
    with live_server(instance(tmp_path)) as url, browser_page(**PHONE) as page:
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_extra_http_headers(as_("max"))
        page.goto(url + "/#/m/work/main")
        expect = page_expect()
        page.click("#start")
        expect(page.locator("#state")).to_have_text("done")
        expect(page.locator("#result")).to_have_text("42")
        expect(page.locator("#seen")).to_have_text("live")
        page.click("#send")  # 17 bytes in chunks of 5: four PATCH requests
        expect(page.locator("#sent")).to_have_text("complete 17 4")
        assert page.get_attribute("#name", "aria-describedby")  # Field ties the hint
        assert page.locator("label[for]").inner_text() == "Name"
        box = page.locator("#start").bounding_box()
        assert box is not None and box["height"] >= 44  # touch target
        assert page.locator("[data-system]").is_hidden()  # not an operator
        assert page.locator("[data-settings]").is_hidden()
        assert errors == []


def test_owner_system_page_inbox_and_theme(tmp_path: Path) -> None:
    app = instance(tmp_path)
    with live_server(app) as url, browser_page(**PHONE) as page:
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + "/#/system")
        expect = page_expect()
        expect(page.locator("caption", has_text="Modules")).to_be_visible()
        row = page.locator("tr", has_text="work")
        expect(row.locator(".sky-badge")).to_have_text("ok")
        expect(page.locator("caption", has_text="Recent jobs")).to_be_visible()
        expect(page.locator("caption", has_text="Schedules")).to_be_visible()

        page.evaluate("fetch('/api/m/work/start', {method: 'POST'})")
        expect(page.locator("tr", has_text="work · crunch").locator(".sky-badge")).to_have_text(
            "done"
        )  # refreshed by core.job.* events

        page.evaluate("fetch('/api/m/work/notify', {method: 'POST'})")
        expect(page.locator("[data-unread]")).to_have_text("1")  # live, no reload
        page.click("[data-menu]")
        page.click("[data-bell]")
        link = page.locator(".sky-inbox a", has_text="Crunch finished")
        expect(link).to_have_attribute("href", "#/m/work/main")

        page.click("[data-menu]")
        page.click("[data-theme-toggle] [value=light]")
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        page.click("[data-theme-toggle] [value=dark]")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.reload()
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.focus(".skip-link")  # hidden until focused, then on screen
        assert page.locator(".skip-link").bounding_box()["y"] >= 0
        assert errors == []
