"""Restart policy after a module is installed, updated, rolled back or removed.

Modules are mounted at boot, so a lifecycle change needs a core restart. Under a
supervisor (systemd sets ``INVOCATION_ID``; containers set ``SKYLOFT_SUPERVISED=1``) the
core restarts itself: it answers the request, then sends itself SIGTERM and the
supervisor starts it again. Without one, nothing would bring it back, so it only flags
``restart_required`` (shown by ``/api/system/info``) and the operator restarts it.
"""

from __future__ import annotations

import logging
import os
import signal
import threading

log = logging.getLogger(__name__)
DELAY_S = 1.0


def supervised() -> bool:
    return bool(os.environ.get("INVOCATION_ID")) or os.environ.get("SKYLOFT_SUPERVISED") == "1"


def request_restart(runtime: object, reason: str, *, delay: float | None = None) -> str:
    """Returns ``"restarting"`` or ``"restart_required"``."""
    runtime.restart_required = reason  # type: ignore[attr-defined]
    if not supervised():
        log.warning("restart required: %s (no supervisor: restart the core yourself)", reason)
        return "restart_required"
    delay = DELAY_S if delay is None else delay
    log.warning("restarting in %.0f s: %s", delay, reason)
    timer = threading.Timer(delay, os.kill, args=(os.getpid(), signal.SIGTERM))
    timer.daemon = True
    timer.start()
    return "restarting"
