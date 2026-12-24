"""Optional metrics, off by default, never sent anywhere.

``SKYLOFT_METRICS=true`` exposes ``/api/system/metrics`` (operator only) in the Prometheus
text format: requests by status class, module states, jobs by state, uptime. Off, the
route answers 404 and no counter is kept.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import Response


class Metrics:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.requests: Counter[str] = Counter()

    def middleware(
        self,
    ) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
        async def count(request: Request, call_next) -> Response:
            response = await call_next(request)
            self.requests[f"{response.status_code // 100}xx"] += 1
            return response

        return count

    def render(self, runtime: Any) -> str:
        lines = [
            "# HELP skyloft_uptime_seconds Seconds since the core started.",
            "# TYPE skyloft_uptime_seconds gauge",
            f"skyloft_uptime_seconds {time.monotonic() - self.started:.0f}",
            "# HELP skyloft_http_requests_total HTTP responses by status class.",
            "# TYPE skyloft_http_requests_total counter",
        ]
        lines += [
            f'skyloft_http_requests_total{{status="{status}"}} {count}'
            for status, count in sorted(self.requests.items())
        ]
        states = Counter(str(m.state) for m in runtime.registry.all())
        lines += ["# HELP skyloft_modules Modules by state.", "# TYPE skyloft_modules gauge"]
        lines += [f'skyloft_modules{{state="{state}"}} {n}' for state, n in sorted(states.items())]
        jobs = runtime.jobs.counts()
        lines += ["# HELP skyloft_jobs Jobs by state.", "# TYPE skyloft_jobs gauge"]
        lines += [f'skyloft_jobs{{state="{state}"}} {n}' for state, n in sorted(jobs.items())]
        return "\n".join(lines) + "\n"
