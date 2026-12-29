"""Counters modules put on their tabs in the menu (``ctx.badge``).

A badge is live state, not data: it is kept in memory, and a module sets it again when it
starts. It has a shared value, for everyone who may open the tab, and optional values for
single principals, which win over the shared one. A change publishes ``core.tab.badge``
without the value: each shell asks for its own (``/api/shell/badges``), so a personal
count never travels to somebody else.
"""

from __future__ import annotations

import threading

from skyloft.core.authz import ROLE_RANK, Principal, Role
from skyloft.core.errors import SkyloftError
from skyloft.core.events import EventBus
from skyloft.core.registry import ModuleRegistry

TOPIC = "core.tab.badge"
# One permission per tab audience, granted to that role: a change on a member tab is not
# announced to a guest.
AUDIENCE_PERMISSIONS = {f"core:tabs.{role.value}": role for role in Role}


class Badges:
    def __init__(self, events: EventBus) -> None:
        self.events = events
        self._shared: dict[str, int] = {}
        self._personal: dict[tuple[str, str], int] = {}  # (tab id, principal id)
        self._lock = threading.Lock()

    def set(
        self, module: str, tab: str, count: int | None, *, audience: str, to: str | None = None
    ) -> None:
        """Set (``None``: remove) a count. Nothing is published when it does not change."""
        if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
            raise SkyloftError(
                f"badge on '{module}:{tab}': {count!r} is not a count\n"
                "  hint: pass a whole number, or None to remove the badge"
            )
        if count is not None and count < 0:
            raise SkyloftError(f"badge on '{module}:{tab}': {count} is negative")
        tab_id = f"{module}:{tab}"
        store, key = (self._shared, tab_id) if to is None else (self._personal, (tab_id, to))
        with self._lock:
            if store.get(key) == count:
                return
            if count is None:
                store.pop(key, None)
            else:
                store[key] = count
        self.events.publish(
            "core", TOPIC, {"tab": tab_id}, permission=f"core:tabs.{audience}", to=to
        )

    def visible(self, principal: Principal, registry: ModuleRegistry) -> dict[str, int]:
        """Non-zero counts on the tabs this principal may open."""
        rank = ROLE_RANK[principal.role]
        found: dict[str, int] = {}
        for tab in registry.tabs():
            if rank < ROLE_RANK[Role(tab["audience"])]:
                continue
            tab_id = str(tab["id"])
            with self._lock:
                count = self._personal.get((tab_id, principal.id), self._shared.get(tab_id))
            if count:
                found[tab_id] = count
        return found
