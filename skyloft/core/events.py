"""In-process event bus with permission filtering.

The core and modules publish; only the core subscribes on behalf of a principal (the SSE
endpoint in P05-02, websockets in P05-03). A module has ``ctx.publish`` and nothing else:
there is no module-to-module subscription, contracts are the only way modules talk.

Every event names the permission needed to receive it, checked with the same authorizer as
HTTP routes. A module that does not name one gets ``<module>:events``, which nobody but the
owner holds until the module grants it in ``[access]``: deny by default. An event can also
be addressed to one principal id.

A ring buffer keeps the latest events so a reconnecting client can replay what it missed
(``since``), filtered again for the principal asking. Ids increase monotonically, also
across restarts (they start from the clock), so ``Last-Event-ID`` never goes backwards.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from skyloft.core.authz import Authorizer, Principal
from skyloft.core.errors import SkyloftError

TOPIC = re.compile(r"^[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
BUFFER = 1000
QUEUE = 256


class EventError(SkyloftError):
    pass


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    topic: str
    source: str
    permission: str
    data: dict[str, Any]
    created_at: str
    to: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "topic": self.topic,
            "source": self.source,
            "data": self.data,
            "created_at": self.created_at,
        }


@dataclass(eq=False)
class Subscription:
    principal: Principal
    _bus: EventBus = field(repr=False)
    _loop: asyncio.AbstractEventLoop = field(repr=False)
    _queue: asyncio.Queue[Event] = field(repr=False)
    lost: bool = False  # set when the client was too slow and events were dropped
    closed: bool = False

    async def get(self, timeout: float | None = None) -> Event | None:
        """Next event, or ``None`` on timeout (the SSE endpoint sends a heartbeat then)."""
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return None

    def _offer(self, event: Event) -> None:
        if self.closed:
            return
        if self._queue.full():
            self._queue.get_nowait()
            self.lost = True
        self._queue.put_nowait(event)

    def close(self) -> None:
        self.closed = True
        self._bus._unsubscribe(self)


class EventBus:
    def __init__(self, authz: Authorizer, *, buffer: int = BUFFER, queue: int = QUEUE) -> None:
        self.authz = authz
        self.queue_size = queue
        self._buffer: deque[Event] = deque(maxlen=buffer)
        self._subs: set[Subscription] = set()
        self._lock = threading.Lock()
        self._ids = itertools.count(time.time_ns() // 1000)

    def allowed(self, principal: Principal, event: Event) -> bool:
        if event.to is not None and event.to != principal.id:
            return False
        return self.authz.check(principal, event.permission)

    def publish(
        self,
        source: str,
        topic: str,
        data: dict[str, Any] | None = None,
        *,
        permission: str | None = None,
        to: str | None = None,
    ) -> Event:
        """Publish ``topic`` (``<source>.<name>``). Safe to call from any thread."""
        if not TOPIC.match(topic) or topic.split(".", 1)[0] != source:
            raise EventError(
                f"event: topic: '{topic}' is not in the '{source}.' namespace\n"
                f"  hint: use '{source}.<name>', lowercase, e.g. '{source}.updated'"
            )
        with self._lock:
            event = Event(
                id=next(self._ids),
                topic=topic,
                source=source,
                permission=permission or f"{source}:events",
                data=dict(data or {}),
                created_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
                to=to,
            )
            self._buffer.append(event)
            targets = [s for s in self._subs if self.allowed(s.principal, event)]
        for sub in targets:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is sub._loop:
                sub._offer(event)
            elif not sub._loop.is_closed():
                sub._loop.call_soon_threadsafe(sub._offer, event)
        return event

    def subscribe(self, principal: Principal) -> Subscription:
        """Must be called from the event loop that will read the subscription."""
        sub = Subscription(
            principal=principal,
            _bus=self,
            _loop=asyncio.get_running_loop(),
            _queue=asyncio.Queue(self.queue_size),
        )
        with self._lock:
            self._subs.add(sub)
        return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subs.discard(sub)

    def since(self, last_id: int, principal: Principal) -> tuple[list[Event], bool]:
        """Events after ``last_id`` this principal may see, and whether some were evicted."""
        with self._lock:
            events = list(self._buffer)
        gap = bool(events) and events[0].id > last_id + 1
        visible = [e for e in events if e.id > last_id and self.allowed(principal, e)]
        return visible, gap

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)
