"""Rate limiting: token buckets per key, in memory, enforced by the core.

Two defaults, both settings:

- **public routes**: ``SKYLOFT_PUBLIC_RATE_PER_MINUTE`` (30) per module and per token —
  the first path parameter of the route (a share token, a webhook id), else the client
  address. A guessed or leaked token cannot be hammered.
- **guarded routes**: ``SKYLOFT_PRINCIPAL_RATE_PER_MINUTE`` (600) per principal.

A refused request gets ``429`` with ``Retry-After``. Buckets live in memory: a restart
resets them, which is acceptable for throttling (it is not a quota).
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from fastapi import HTTPException


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    def __init__(self, per_minute: int, *, burst: int | None = None, clock=time.monotonic) -> None:
        self.rate = per_minute / 60.0
        self.capacity = float(burst if burst is not None else per_minute)
        self.clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> float:
        """Take one token for ``key``. Returns 0 when allowed, else seconds to wait."""
        now = self.clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = self._buckets[key] = _Bucket(self.capacity, now)
            bucket.tokens = min(self.capacity, bucket.tokens + (now - bucket.updated) * self.rate)
            bucket.updated = now
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                return 0.0
            if len(self._buckets) > 100_000:  # bound memory under a key-spraying attack
                self._buckets = {k: b for k, b in self._buckets.items() if b.tokens < self.capacity}
            return (1 - bucket.tokens) / self.rate

    def enforce(self, key: str) -> None:
        wait = self.hit(key)
        if wait:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "rate_limited",
                    "message": "too many requests",
                    "retry_after": math.ceil(wait),
                },
                headers={"Retry-After": str(math.ceil(wait))},
            )
