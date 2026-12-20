"""``skyloft doctor``: checks an instance from the outside, as a browser would see it.

Each check returns a :class:`Check`; the worst level decides the exit code (0 clean,
1 warnings, 2 errors) so a script can gate on it. P07-06 brings the transport check;
P08-06 adds the rest.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from skyloft.core.edge import DEGRADED_ON_HTTP, secure_context

Level = Literal["ok", "warn", "error"]
EXIT = {"ok": 0, "warn": 1, "error": 2}
Fetch = Callable[[str], dict[str, object]]


@dataclass(frozen=True)
class Check:
    name: str
    level: Level
    message: str
    hint: str | None = None
    details: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [f"[{self.level}] {self.name}: {self.message}"]
        lines += [f"  - {item}" for item in self.details]
        if self.hint:
            lines.append(f"  hint: {self.hint}")
        return "\n".join(lines)


def fetch_json(url: str, timeout: float = 5.0) -> dict[str, object]:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read())


def check_transport(url: str, fetch: Fetch | None = None) -> Check:
    """Plain HTTP to a non-loopback host degrades features; say which ones."""
    fetch = fetch or fetch_json
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return Check(
            "transport", "error", f"'{url}' is not an http(s) URL",
            hint="pass the address the browser uses, e.g. https://skyloft.example",
        )  # fmt: skip
    try:
        health = fetch(f"{parts.scheme}://{parts.netloc}/api/health")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return Check(
            "transport", "error", f"{url}: unreachable ({exc})",
            hint="is the core running and the proxy forwarding to it?",
        )  # fmt: skip

    if not secure_context(parts.scheme, parts.netloc):
        return Check(
            "transport", "warn", "plain HTTP: the browser disables these features",
            hint="serve the instance through the HTTPS reverse proxy (Caddy)",
            details=list(DEGRADED_ON_HTTP),
        )  # fmt: skip
    seen = health.get("scheme")
    if parts.scheme == "https" and seen != "https":
        return Check(
            "transport", "warn",
            f"browser uses HTTPS but the core sees '{seen}': forwarded headers are not trusted",
            hint="send X-Forwarded-Proto from the proxy and list its address in "
            "SKYLOFT_TRUSTED_PROXIES",
        )  # fmt: skip
    return Check("transport", "ok", f"{parts.scheme.upper()}, secure context")


def run(url: str, fetch: Fetch | None = None) -> tuple[list[Check], int]:
    checks = [check_transport(url, fetch)]
    return checks, max(EXIT[check.level] for check in checks)
