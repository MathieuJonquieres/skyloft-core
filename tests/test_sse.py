"""P05-02: SSE endpoint with heartbeat, reconnect and resync."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from skyloft.api.events import event_stream
from skyloft.app import create_app
from skyloft.core.authz import DefaultAuthorizer, Principal, Role
from skyloft.core.events import EventBus
from tests.helpers import modules_root, settings_for

OWNER = Principal()
GUEST = Principal(id="gus", role=Role.GUEST)


def bus(**kwargs) -> EventBus:
    return EventBus(DefaultAuthorizer({"demo:read": Role.GUEST}), **kwargs)


class Disconnect:
    """is_disconnected() that turns true after ``after`` calls."""

    def __init__(self, after: int) -> None:
        self.calls, self.after = 0, after

    async def __call__(self) -> bool:
        self.calls += 1
        return self.calls > self.after


async def collect(stream, limit: int = 50) -> list[str]:
    chunks = []
    async for chunk in stream:
        chunks.append(chunk)
        if len(chunks) >= limit:
            break
    await stream.aclose()
    return chunks


def ids(chunks: list[str]) -> list[int]:
    return [int(c.split("\n")[0][4:]) for c in chunks if c.startswith("id: ")]


def test_live_events_are_filtered_and_formatted() -> None:
    b = bus()

    async def scenario() -> list[str]:
        stream = event_stream(b, GUEST, None, Disconnect(3), heartbeat=0.05)
        first = await stream.__anext__()  # subscribes
        b.publish("demo", "demo.public", {"n": 1}, permission="demo:read")
        b.publish("demo", "demo.private")
        return [first, *await collect(stream)]

    chunks = asyncio.run(scenario())
    assert chunks[0] == "retry: 3000\n\n"
    events = [c for c in chunks if c.startswith("id: ")]
    assert len(events) == 1
    lines = events[0].splitlines()
    assert lines[1] == "event: demo.public"
    payload = json.loads(lines[2][6:])
    assert payload["data"] == {"n": 1} and payload["topic"] == "demo.public"


def test_heartbeat_when_idle() -> None:
    chunks = asyncio.run(collect(event_stream(bus(), OWNER, None, Disconnect(2), heartbeat=0.01)))
    assert chunks.count(": heartbeat\n\n") == 2


def test_reconnect_resumes_after_last_id() -> None:
    b = bus()
    first = b.publish("demo", "demo.a", permission="demo:read")
    second = b.publish("demo", "demo.b", permission="demo:read")
    third = b.publish("demo", "demo.c", permission="demo:read")
    chunks = asyncio.run(collect(event_stream(b, GUEST, first.id, Disconnect(0))))
    assert ids(chunks) == [second.id, third.id]
    assert not any(c.startswith("event: resync") for c in chunks)


def test_gap_sends_resync() -> None:
    b = bus(buffer=2)
    first = b.publish("demo", "demo.a")
    for name in "bcd":
        b.publish("demo", f"demo.{name}")
    chunks = asyncio.run(collect(event_stream(b, OWNER, first.id, Disconnect(0))))
    assert chunks[1].startswith("event: resync")
    assert '"gap"' in chunks[1]
    assert len(ids(chunks)) == 2


def test_slow_client_gets_resync() -> None:
    b = bus(queue=1)

    async def scenario() -> list[str]:
        stream = event_stream(b, OWNER, None, Disconnect(2), heartbeat=0.05)
        await stream.__anext__()
        for name in "abc":
            b.publish("demo", f"demo.{name}")
        return await collect(stream)

    chunks = asyncio.run(scenario())
    assert any("slow-client" in c for c in chunks)


def test_no_subscription_leaks_on_disconnect() -> None:
    b = bus()
    asyncio.run(collect(event_stream(b, OWNER, None, Disconnect(1), heartbeat=0.01)))
    assert b.subscriber_count == 0

    async def abandoned() -> None:  # client gone mid-stream: generator closed early
        stream = event_stream(b, OWNER, None, Disconnect(100), heartbeat=0.01)
        await stream.__anext__()
        assert b.subscriber_count == 1
        await stream.aclose()

    asyncio.run(abandoned())
    assert b.subscriber_count == 0


def test_endpoint_streams_with_last_event_id(tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path, modules_root(tmp_path)))
    runtime = app.state.skyloft
    runtime.heartbeat_s = 0.01
    first = runtime.events.publish("core", "core.started")
    second = runtime.events.publish("core", "core.ready")

    with (
        TestClient(app) as client,
        client.stream("GET", "/api/events", headers={"Last-Event-ID": str(first.id)}) as response,
    ):
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        lines = []
        for line in response.iter_lines():
            lines.append(line)
            if line.startswith("data: "):
                break
    assert f"id: {second.id}" in lines
    assert "event: core.ready" in lines
