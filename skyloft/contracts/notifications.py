"""``notifications.transport`` 1.0 (core) — deliver a notification to a principal.

Error codes: ``unknown_recipient``, ``no_channel`` (recipient has none configured).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class Notification:
    recipient: str  # principal id
    title: str
    body: str = ""
    level: Literal["info", "warning", "critical"] = "info"
    link: str | None = None  # a shell route, e.g. "#/m/alerts/main"


@dataclass(frozen=True, slots=True)
class Delivery:
    """Where it went: an empty ``channels`` means stored for the next visit only."""

    id: str
    channels: tuple[str, ...] = ()


@runtime_checkable
class NotificationsTransport(Protocol):
    """``notifications.transport`` — the sender never chooses the channel."""

    def send(self, notification: Notification) -> Delivery: ...
