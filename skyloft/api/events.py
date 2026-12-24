"""``GET /api/events``: the event bus as Server-Sent Events.

Any principal may connect; each event is filtered for that principal by the bus. A client
that reconnects sends ``Last-Event-ID`` (browsers do it automatically) and receives what
it missed from the replay buffer. When the buffer cannot cover the gap — evicted, core
restarted, or the client too slow — the stream sends ``event: resync`` so the client
reloads its state instead of silently missing events. A comment line is sent as a
heartbeat when nothing happens, so proxies keep the connection open and a dead client is
noticed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from skyloft.core.authz import Principal
from skyloft.core.events import Event, EventBus

router = APIRouter(tags=["events"])

HEARTBEAT_S = 15.0
RETRY_MS = 3000


def format_event(event: Event, *, named: bool = True) -> str:
    """``named=False`` drops the ``event:`` line so a browser gets every topic as
    ``message`` (the UI SDK routes by ``data.topic``, wildcards included)."""
    data = json.dumps(event.to_dict(), separators=(",", ":"))
    kind = f"event: {event.topic}\n" if named else ""
    return f"id: {event.id}\n{kind}data: {data}\n\n"


def format_resync(reason: str, *, named: bool = True) -> str:
    if not named:
        return f"data: {json.dumps({'topic': 'resync', 'data': {'reason': reason}})}\n\n"
    return f"event: resync\ndata: {json.dumps({'reason': reason})}\n\n"


async def event_stream(
    bus: EventBus,
    principal: Principal,
    last_id: int | None,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat: float = HEARTBEAT_S,
    named: bool = True,
) -> AsyncIterator[str]:
    # Subscribe before replaying, then drop duplicates: nothing published in between is lost.
    sub = bus.subscribe(principal)
    try:
        yield f"retry: {RETRY_MS}\n\n"
        sent = last_id or 0
        if last_id is not None:
            missed, gap = bus.since(last_id, principal)
            if gap:
                yield format_resync("gap", named=named)
            for event in missed:
                yield format_event(event, named=named)
                sent = max(sent, event.id)
        while not await is_disconnected():
            event = await sub.get(heartbeat)
            if sub.lost:
                sub.lost = False
                yield format_resync("slow-client", named=named)
            if event is None:
                yield ": heartbeat\n\n"
                continue
            if event.id <= sent:
                continue
            yield format_event(event, named=named)
            sent = event.id
    finally:
        sub.close()


@router.get("/api/events")
async def events(
    request: Request,
    last_event_id: str | None = Header(default=None),
    since: int | None = Query(default=None, description="Same as Last-Event-ID"),
    plain: bool = Query(default=False, description="Omit `event:` lines (all as `message`)"),
) -> StreamingResponse:
    runtime = request.app.state.skyloft
    principal = runtime.resolver(request)
    last_id = since
    if last_event_id and last_event_id.strip().isdigit():
        last_id = int(last_event_id.strip())
    return StreamingResponse(
        event_stream(
            runtime.events,
            principal,
            last_id,
            request.is_disconnected,
            getattr(runtime, "heartbeat_s", HEARTBEAT_S),
            named=not plain,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
