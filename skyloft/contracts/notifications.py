"""``notifications.transport`` 1.0 (core) — deliver a notification to a principal.

Error codes: ``unknown_recipient``, ``no_channel`` (recipient has none configured),
``invalid_notification`` (a link outside the shell, a bad action).

Quiet hours are the core's business: a non-critical message sent during them is stored
and delivered when they end. An action's answer goes back to the sending module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class Action:
    """A button on the notification. ``reply`` asks the user for a text answer."""

    id: str
    label: str
    reply: bool = False


@dataclass(frozen=True, slots=True)
class Notification:
    recipient: str  # principal id
    title: str
    body: str = ""
    level: Literal["info", "warning", "critical"] = "info"
    link: str | None = None  # a shell route, e.g. "#/m/alerts/main"; never an outside URL
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True, slots=True)
class Delivery:
    """Where it went: an empty ``channels`` means stored for the next visit only."""

    id: str
    channels: tuple[str, ...] = ()


@runtime_checkable
class NotificationsTransport(Protocol):
    """``notifications.transport`` — the sender never chooses the channel."""

    def send(self, notification: Notification) -> Delivery: ...
