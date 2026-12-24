"""P05-07: core notifications — inbox, live delivery, deep link, actions, quiet hours."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.contracts import ContractCallError
from skyloft.contracts.notifications import Action, Notification
from skyloft.core.authz import Principal, Role
from skyloft.core.db import core_db_path, migrate_core
from skyloft.core.events import EventBus
from skyloft.core.notifications import CoreNotifications
from skyloft.core.settings import INSTANCE, SettingsRegistry
from tests.helpers import modules_root, settings_for, write_module

MANIFEST = """
[module]
id = "demo"
name = "Demo"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Sends notifications."

[entry]
runtime = "python"
backend = "backend.main:register"

[requires]
contracts = ["notifications.transport"]

[access]
"demo:use" = "member"
"""

BACKEND = """
from skyloft.contracts.notifications import Action, Notification
from skyloft.sdk import APIRouter, ApiError, Request, permission

router = APIRouter()
ANSWERS = []


@router.post("/ask")
@permission("demo:use")
def ask(request: Request):
    transport = CTX["ctx"].contract("notifications.transport")
    who = CTX["ctx"].principal.id
    delivery = transport.send(Notification(
        recipient=who, title="Deploy finished", body="v2 is live", link="#/m/demo/main",
        actions=(Action("ok", "OK"), Action("comment", "Comment", reply=True)),
    ))
    return {"id": delivery.id, "channels": list(delivery.channels)}


@router.get("/answers")
@permission("demo:use")
def answers(request: Request):
    return {"answers": ANSWERS}


CTX = {}


def on_answer(answer):
    if answer.reply == "refuse":
        raise ApiError(422, "refused", "the module refused this answer")
    ANSWERS.append([answer.action, answer.reply, answer.principal_id])


def register(ctx):
    CTX["ctx"] = ctx
    ctx.on_notification_action(on_answer)
    return router
"""

PEOPLE = {
    "max": Principal(id="max", name="Max", role=Role.MEMBER, auth="session"),
    "eve": Principal(id="eve", name="Eve", role=Role.MEMBER, auth="session"),
}


def resolver(connection):
    return PEOPLE[connection.headers.get("x-user", "max")]


@pytest.fixture
def client(tmp_path: Path):
    root = modules_root(tmp_path)
    write_module(root, "demo", MANIFEST, BACKEND)
    with TestClient(create_app(settings_for(tmp_path, root), principal_resolver=resolver)) as c:
        yield c


def test_a_module_notifies_and_the_recipient_reads_it(client: TestClient) -> None:
    sent = client.post("/api/m/demo/ask").json()
    assert sent["channels"] == ["inbox", "live"]

    inbox = client.get("/api/notifications").json()
    assert inbox["unread"] == 1
    item = inbox["notifications"][0]
    assert (item["module"], item["title"], item["link"]) == (
        "demo",
        "Deploy finished",
        "#/m/demo/main",
    )
    assert [a["id"] for a in item["actions"]] == ["ok", "comment"]

    events = client.app.state.skyloft.events
    live, _ = events.since(0, PEOPLE["max"])
    assert [e.data["id"] for e in live if e.topic == "core.notification"] == [sent["id"]]
    assert not [e for e in events.since(0, PEOPLE["eve"])[0] if e.topic == "core.notification"]
    assert client.get("/api/notifications", headers={"x-user": "eve"}).json()["notifications"] == []

    assert client.post(f"/api/notifications/{sent['id']}/read").json() == {"read": True}
    assert client.get("/api/notifications?unread=true").json()["notifications"] == []
    other = client.post(f"/api/notifications/{sent['id']}/read", headers={"x-user": "eve"})
    assert other.status_code == 404


def test_a_reply_reaches_the_sending_module(client: TestClient) -> None:
    nid = client.post("/api/m/demo/ask").json()["id"]
    base = f"/api/notifications/{nid}/actions"

    missing = client.post(f"{base}/comment", json={})
    assert missing.status_code == 422 and missing.json()["code"] == "reply_required"
    assert client.post(f"{base}/nope").json()["code"] == "invalid_action"
    assert client.post(f"{base}/ok", headers={"x-user": "eve"}).status_code == 404
    refused = client.post(f"{base}/comment", json={"reply": "refuse"})
    assert refused.json()["code"] == "refused"

    ok = client.post(f"{base}/comment", json={"reply": "ship it"})
    assert ok.json() == {"action": "comment", "reply": "ship it"}
    assert client.get("/api/m/demo/answers").json() == {"answers": [["comment", "ship it", "max"]]}
    again = client.post(f"{base}/ok")
    assert again.status_code == 409 and again.json()["code"] == "already_answered"
    item = client.get("/api/notifications").json()["notifications"][0]
    assert item["answered"] == "comment" and item["read"]


class Clock:
    def __init__(self, hour: int) -> None:
        self.now = datetime(2026, 12, 24, hour, 30, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def core(tmp_path: Path, hour: int) -> tuple[CoreNotifications, EventBus, Clock]:
    migrate_core(tmp_path)
    db = core_db_path(tmp_path)
    settings = SettingsRegistry(db)
    settings.set(INSTANCE, {"quiet_hours_start": "22:00", "quiet_hours_end": "07:00"})
    bus = EventBus(_AllowAll())
    clock = Clock(hour)
    return CoreNotifications(db, bus, settings, clock=clock), bus, clock


class _AllowAll:
    def check(self, principal, permission) -> bool:
        return True


def test_quiet_hours_hold_until_the_window_ends(tmp_path: Path) -> None:
    notes, bus, clock = core(tmp_path, hour=23)
    held = notes.send(Notification(recipient="max", title="Backup done"))
    urgent = notes.send(Notification(recipient="max", title="Disk full", level="critical"))
    assert held.channels == ("inbox",) and urgent.channels == ("inbox", "live")
    assert [n["title"] for n in notes.inbox("max")] == ["Disk full"]
    assert notes.release_held() == 0  # still quiet

    clock.now = clock.now.replace(day=25, hour=7)
    assert notes.release_held() == 1
    assert {n["title"] for n in notes.inbox("max")} == {"Disk full", "Backup done"}
    topics = [e.data["title"] for e in bus.since(0, PEOPLE["max"])[0]]
    assert topics == ["Disk full", "Backup done"]


@pytest.mark.parametrize(
    "notification",
    [
        Notification(recipient="max", title="x", link="https://evil.example/"),
        Notification(recipient="max", title="x", link="//evil.example/"),
        Notification(recipient="max", title="x", link="javascript:alert(1)"),
        Notification(recipient="max", title="x", actions=(Action("ok", "A"), Action("ok", "B"))),
        Notification(recipient="max", title="x", actions=(Action("Not Kebab", "A"),)),
        Notification(recipient="max", title="x", level="loud"),
        Notification(recipient="max", title="  "),
    ],
)
def test_bad_notifications_are_refused(tmp_path: Path, notification: Notification) -> None:
    notes, _, _ = core(tmp_path, hour=12)
    with pytest.raises(ContractCallError) as exc:
        notes.send(notification)
    assert exc.value.code == "invalid_notification"
