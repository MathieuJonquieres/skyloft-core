"""Webhook signatures: HMAC-SHA256, timestamp, replay window, constant-time compare.

Two schemes, because providers differ:

- **Skyloft scheme** (``X-Skyloft-Signature: t=<unix>,v1=<hex>``): the signed payload is
  ``"<t>.<body>"``; a timestamp outside ``tolerance`` (5 min) is refused, and a signature
  already accepted is refused as a replay for the rest of the window.
- **GitHub scheme** (``X-Hub-Signature-256: sha256=<hex>`` + ``X-GitHub-Delivery``): no
  timestamp, so replay protection uses the delivery id, kept 24 h.

Replays are remembered in the core database (``webhook_seen``), so a restart does not
reopen the window. Every refusal is the same ``401`` without saying which check failed.
Used from a ``[public]`` route: ``ctx.webhooks.verify(secret, body, header)``.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException

from skyloft.core.db import connect

TOLERANCE_S = 300
GITHUB_REPLAY = timedelta(hours=24)


class WebhookRefused(HTTPException):
    def __init__(self, reason: str) -> None:
        self.reason = reason  # for logs and tests; never sent to the caller
        super().__init__(
            status_code=401, detail={"code": "invalid_signature", "message": "signature refused"}
        )


def _hmac(secret: str | bytes, payload: bytes) -> str:
    key = secret.encode() if isinstance(secret, str) else secret
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def sign(secret: str | bytes, body: bytes, timestamp: int | None = None) -> str:
    """Build a Skyloft signature header value (for tests and outgoing webhooks)."""
    ts = int(time.time()) if timestamp is None else timestamp
    return f"t={ts},v1={_hmac(secret, str(ts).encode() + b'.' + body)}"


class ReplayCache:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def first_time(
        self, module: str, key: str, ttl: timedelta, now: datetime | None = None
    ) -> bool:
        """Remember ``key``; False if it was already seen and has not expired."""
        now = now or datetime.now(UTC)
        conn = connect(self.db_path)
        try:
            conn.execute("DELETE FROM webhook_seen WHERE expires_at <= ?", (now.isoformat(),))
            inserted = conn.execute(
                "INSERT OR IGNORE INTO webhook_seen (module, key, expires_at) VALUES (?, ?, ?)",
                (module, key, (now + ttl).isoformat()),
            ).rowcount
        finally:
            conn.close()
        return inserted == 1


@dataclass(frozen=True, slots=True)
class ModuleWebhooks:
    """``ctx.webhooks``: verification bound to the module's replay namespace."""

    module: str
    replay: ReplayCache

    def verify(
        self,
        secret: str | bytes,
        body: bytes,
        header: str | None,
        *,
        tolerance: int = TOLERANCE_S,
        now: float | None = None,
    ) -> None:
        if not header or not secret:
            raise WebhookRefused("missing header or secret")
        parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
        ts, given = parts.get("t", ""), parts.get("v1", "")
        if not ts.isdigit() or not given:
            raise WebhookRefused("malformed header")
        current = time.time() if now is None else now
        if abs(current - int(ts)) > tolerance:
            raise WebhookRefused("timestamp outside the window")
        expected = _hmac(secret, ts.encode() + b"." + body)
        if not hmac.compare_digest(expected, given):
            raise WebhookRefused("signature mismatch")
        at = datetime.fromtimestamp(current, UTC)
        if not self.replay.first_time(
            self.module, f"v1:{given}", timedelta(seconds=2 * tolerance), at
        ):
            raise WebhookRefused("replayed")

    def verify_github(
        self,
        secret: str | bytes,
        body: bytes,
        signature: str | None,
        delivery: str | None,
    ) -> None:
        if not signature or not delivery or not secret or not signature.startswith("sha256="):
            raise WebhookRefused("missing or malformed GitHub headers")
        if not hmac.compare_digest(_hmac(secret, body), signature.removeprefix("sha256=")):
            raise WebhookRefused("signature mismatch")
        if not self.replay.first_time(self.module, f"gh:{delivery}", GITHUB_REPLAY):
            raise WebhookRefused("replayed delivery")
