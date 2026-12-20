"""P05-01: event bus with permission filtering."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from skyloft.app import create_app
from skyloft.core.authz import DefaultAuthorizer, Principal, Role
from skyloft.core.events import EventBus, EventError
from tests.helpers import modules_root, settings_for, write_module

OWNER = Principal()
ADMIN = Principal(id="ada", role=Role.ADMIN)
MEMBER = Principal(id="max", role=Role.MEMBER)
GUEST = Principal(id="gus", role=Role.GUEST)


def bus(**kwargs) -> EventBus:
    return EventBus(
        DefaultAuthorizer({"devices:read": Role.GUEST, "devices:power": Role.ADMIN}), **kwargs
    )


async def drain(sub, timeout: float = 0.05) -> list[str]:
    topics = []
    while (event := await sub.get(timeout)) is not None:
        topics.append(event.topic)
    return topics


def test_guest_never_receives_an_admin_event() -> None:
    b = bus()

    async def scenario() -> None:
        subs = {p.id: b.subscribe(p) for p in (OWNER, ADMIN, MEMBER, GUEST)}
        b.publish("devices", "devices.status", {"up": 3}, permission="devices:read")
        b.publish("devices", "devices.powered", {"host": "x"}, permission="devices:power")
        b.publish("devices", "devices.internal")  # no permission: owner only
        got = {pid: await drain(sub) for pid, sub in subs.items()}
        assert got["owner"] == ["devices.status", "devices.powered", "devices.internal"]
        assert got["ada"] == ["devices.status", "devices.powered"]
        assert got["max"] == ["devices.status"]
        assert got["gus"] == ["devices.status"]

    asyncio.run(scenario())


def test_event_addressed_to_one_principal() -> None:
    b = bus()

    async def scenario() -> None:
        max_sub, gus_sub = b.subscribe(MEMBER), b.subscribe(GUEST)
        b.publish("devices", "devices.mine", permission="devices:read", to="max")
        assert await drain(max_sub) == ["devices.mine"]
        assert await drain(gus_sub) == []

    asyncio.run(scenario())


def test_topic_must_be_in_the_publisher_namespace() -> None:
    with pytest.raises(EventError, match=r"hint: use 'devices\.<name>'"):
        bus().publish("devices", "chat.message")
    with pytest.raises(EventError):
        bus().publish("devices", "devices")


def test_publish_from_a_worker_thread() -> None:
    b = bus()

    async def scenario() -> None:
        sub = b.subscribe(GUEST)
        thread = threading.Thread(
            target=b.publish,
            args=("devices", "devices.from-thread"),
            kwargs={"permission": "devices:read"},
        )
        thread.start()
        thread.join()
        event = await sub.get(1.0)
        assert event is not None and event.topic == "devices.from-thread"

    asyncio.run(scenario())


def test_replay_since_is_filtered_and_reports_gaps() -> None:
    b = bus(buffer=3)
    first = b.publish("devices", "devices.a", permission="devices:read")
    b.publish("devices", "devices.b", permission="devices:power")
    b.publish("devices", "devices.c", permission="devices:read")

    events, gap = b.since(first.id, GUEST)
    assert [e.topic for e in events] == ["devices.c"] and not gap
    events, gap = b.since(first.id, ADMIN)
    assert [e.topic for e in events] == ["devices.b", "devices.c"]

    b.publish("devices", "devices.d", permission="devices:read")  # evicts devices.a
    b.publish("devices", "devices.e", permission="devices:read")  # evicts devices.b
    _, gap = b.since(first.id, GUEST)
    assert gap


def test_ids_increase_across_buses() -> None:
    a = bus().publish("devices", "devices.x").id
    b = bus().publish("devices", "devices.x").id  # a new process after a restart
    assert b > a


def test_slow_subscriber_drops_oldest_and_is_flagged() -> None:
    b = bus(queue=2)

    async def scenario() -> None:
        sub = b.subscribe(OWNER)
        for name in ("one", "two", "three"):
            b.publish("devices", f"devices.{name}")
        assert sub.lost
        assert await drain(sub) == ["devices.two", "devices.three"]

    asyncio.run(scenario())


def test_closed_subscription_receives_nothing() -> None:
    b = bus()

    async def scenario() -> None:
        sub = b.subscribe(OWNER)
        sub.close()
        assert b.subscriber_count == 0
        b.publish("devices", "devices.x")
        assert await drain(sub) == []

    asyncio.run(scenario())


MODULE = """
[module]
id = "beacon"
name = "Beacon"
version = "0.1.0"
api = "1"
sdk = "^1.0"
description = "Test module that publishes."

[entry]
runtime = "python"
backend = "backend.main:register"

[access]
"beacon:read" = "guest"
"""

BACKEND = """
from skyloft.sdk import APIRouter

router = APIRouter()


def register(ctx):
    ctx.publish("beacon.ready", {"ok": True}, permission="beacon:read")
    ctx.publish("beacon.secret")
    return router
"""


def test_module_publishes_in_its_namespace_through_the_app(tmp_path: Path) -> None:
    root = modules_root(tmp_path)
    write_module(root, "beacon", MODULE, BACKEND)
    app = create_app(settings_for(tmp_path, root))
    events = app.state.skyloft.events

    guest_view, _ = events.since(0, GUEST)
    owner_view, _ = events.since(0, OWNER)
    assert [e.topic for e in guest_view] == ["beacon.ready"]
    assert [e.topic for e in owner_view] == ["beacon.ready", "beacon.secret"]
    assert owner_view[0].to_dict()["data"] == {"ok": True}
    assert "permission" not in owner_view[0].to_dict()
