"""``notifications.transport``, provided by the core: inbox, live delivery, quiet hours.

A module sends a :class:`Notification`; the core stores it in the recipient's inbox and
pushes it over SSE (``core.notification``) unless quiet hours hold it. Critical messages
ignore quiet hours. Held messages are delivered when the window ends. When the user
answers an action, the core records the answer and calls the sending module's handler
(``ctx.on_notification_action``). Outside channels (ntfy, web push) are modules that will
read the same inbox; the sender never picks a channel.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from skyloft.contracts.base import ContractCallError
from skyloft.contracts.notifications import Action, Delivery, Notification
from skyloft.core.db import connect
from skyloft.core.events import EventBus
from skyloft.core.logs import module_var
from skyloft.core.settings import INSTANCE, SettingsRegistry

log = logging.getLogger(__name__)
ACTION_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
PERMISSION = "core:notifications"  # every role may receive its own notifications
ActionHandler = Callable[["Answer"], None]


@dataclass(frozen=True, slots=True)
class Answer:
    """What a module's action handler receives."""

    notification_id: str
    action: str
    reply: str | None
    principal_id: str


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    try:
        return time.fromisoformat(value)
    except ValueError:
        return None


class CoreNotifications:
    def __init__(
        self,
        db_path: Path,
        events: EventBus,
        settings: SettingsRegistry,
        *,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.db_path = db_path
        self.events = events
        self.settings = settings
        self.clock = clock
        self._handlers: dict[str, ActionHandler] = {}

    # -- quiet hours ----------------------------------------------------------------

    def quiet_now(self) -> bool:
        values = self.settings.get(INSTANCE)
        start = _parse_hhmm(values.get("quiet_hours_start"))
        end = _parse_hhmm(values.get("quiet_hours_end"))
        if start is None or end is None or start == end:
            return False
        try:
            zone = ZoneInfo(values.get("timezone") or "UTC")
        except ZoneInfoNotFoundError:
            zone = ZoneInfo("UTC")
        local = self.clock().astimezone(zone).time()
        if start < end:
            return start <= local < end
        return local >= start or local < end  # the window crosses midnight

    # -- sending --------------------------------------------------------------------

    def send(self, notification: Notification) -> Delivery:
        _validate(notification)
        module = module_var.get() or "core"
        held = notification.level != "critical" and self.quiet_now()
        row = {
            "id": uuid.uuid4().hex,
            "recipient": notification.recipient,
            "module": module,
            "title": notification.title,
            "body": notification.body,
            "level": notification.level,
            "link": notification.link,
            "actions": json.dumps(
                [{"id": a.id, "label": a.label, "reply": a.reply} for a in notification.actions]
            ),
            "created_at": self.clock().isoformat(timespec="seconds"),
            "held": int(held),
        }
        conn = connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO notifications (id, recipient, module, title, body, level, link, "
                "actions, created_at, held) VALUES (:id, :recipient, :module, :title, :body, "
                ":level, :link, :actions, :created_at, :held)",
                row,
            )
        finally:
            conn.close()
        if held:
            return Delivery(row["id"], ("inbox",))
        self._push(row["id"])
        return Delivery(row["id"], ("inbox", "live"))

    def release_held(self) -> int:
        """Deliver what quiet hours held, once they are over. Returns how many."""
        if self.quiet_now():
            return 0
        conn = connect(self.db_path)
        try:
            ids = [r["id"] for r in conn.execute("SELECT id FROM notifications WHERE held = 1")]
            conn.execute("UPDATE notifications SET held = 0 WHERE held = 1")
        finally:
            conn.close()
        for notification_id in ids:
            self._push(notification_id)
        return len(ids)

    def _push(self, notification_id: str) -> None:
        item = self.get(notification_id)
        if item is None:
            return
        conn = connect(self.db_path)
        try:
            conn.execute(
                "UPDATE notifications SET delivered_at = ? WHERE id = ?",
                (self.clock().isoformat(timespec="seconds"), notification_id),
            )
        finally:
            conn.close()
        self.events.publish(
            "core", "core.notification", _public(item), permission=PERMISSION, to=item["recipient"]
        )

    # -- inbox ----------------------------------------------------------------------

    def get(self, notification_id: str) -> dict[str, Any] | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM notifications WHERE id = ?", (notification_id,)
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row else None

    def inbox(self, recipient: str, *, unread_only: bool = False, limit: int = 100) -> list[dict]:
        """A recipient's messages, newest first; held ones appear once delivered."""
        query = "SELECT * FROM notifications WHERE recipient = ? AND held = 0"
        if unread_only:
            query += " AND read_at IS NULL"
        conn = connect(self.db_path)
        try:
            rows = conn.execute(query + " ORDER BY created_at DESC LIMIT ?", (recipient, limit))
            return [_public(dict(row)) for row in rows]
        finally:
            conn.close()

    def mark_read(self, recipient: str, notification_id: str) -> bool:
        conn = connect(self.db_path)
        try:
            cur = conn.execute(
                "UPDATE notifications SET read_at = COALESCE(read_at, ?) "
                "WHERE id = ? AND recipient = ?",
                (self.clock().isoformat(timespec="seconds"), notification_id, recipient),
            )
        finally:
            conn.close()
        return cur.rowcount > 0

    # -- actions --------------------------------------------------------------------

    def on_action(self, module: str, handler: ActionHandler) -> None:
        self._handlers[module] = handler

    def answer(
        self, recipient: str, notification_id: str, action: str, reply: str | None
    ) -> Answer:
        item = self.get(notification_id)
        if item is None or item["recipient"] != recipient:
            raise ContractCallError("not_found", f"no notification '{notification_id}'")
        declared = {a["id"]: a for a in json.loads(item["actions"])}
        if action not in declared:
            raise ContractCallError(
                "invalid_action", f"notification has no action '{action}'",
                hint=f"one of: {', '.join(declared) or 'none'}",
            )  # fmt: skip
        if declared[action]["reply"] and not (reply or "").strip():
            raise ContractCallError("reply_required", f"action '{action}' needs a text reply")
        if item["answered_at"]:
            raise ContractCallError("already_answered", "this notification was already answered")
        answer = Answer(
            notification_id, action, reply if declared[action]["reply"] else None, recipient
        )
        handler = self._handlers.get(item["module"])
        if handler is None:
            raise ContractCallError(
                "no_handler", f"module '{item['module']}' does not take answers",
                hint="the module is not installed any more, or registers no action handler",
            )  # fmt: skip
        handler(answer)  # the module's failure surfaces as the request's error
        conn = connect(self.db_path)
        try:
            conn.execute(
                "UPDATE notifications SET action = ?, reply = ?, answered_at = ?, "
                "read_at = COALESCE(read_at, ?) WHERE id = ?",
                (
                    action,
                    answer.reply,
                    *[self.clock().isoformat(timespec="seconds")] * 2,
                    notification_id,
                ),
            )
        finally:
            conn.close()
        return answer


def _validate(notification: Notification) -> None:
    if not notification.recipient:
        raise ContractCallError("unknown_recipient", "the notification has no recipient")
    if not notification.title.strip():
        raise ContractCallError("invalid_notification", "a notification needs a title")
    if notification.level not in ("info", "warning", "critical"):
        raise ContractCallError("invalid_notification", f"unknown level '{notification.level}'")
    link = notification.link
    if link is not None and not (
        link.startswith("#/") or (link.startswith("/") and not link.startswith("//"))
    ):
        raise ContractCallError(
            "invalid_notification", f"link '{link}' leaves the shell",
            hint="use a shell route such as '#/m/<module>/<tab>'",
        )  # fmt: skip
    seen: set[str] = set()
    for action in notification.actions:
        if not isinstance(action, Action) or not ACTION_ID.match(action.id) or action.id in seen:
            raise ContractCallError(
                "invalid_notification", f"bad or duplicate action id '{getattr(action, 'id', action)}'",
                hint="ids are kebab-case and unique",
            )  # fmt: skip
        seen.add(action.id)


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "module": row["module"],
        "title": row["title"],
        "body": row["body"],
        "level": row["level"],
        "link": row["link"],
        "actions": json.loads(row["actions"])
        if isinstance(row["actions"], str)
        else row["actions"],
        "created_at": row["created_at"],
        "read": row.get("read_at") is not None,
        "answered": row.get("action"),
    }
