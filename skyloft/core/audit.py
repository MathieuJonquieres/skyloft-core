"""Audit log: every mutating request and every secret access, attributable.

A row says who (principal and role), where (module or ``core``), what (action and
target), and how it ended (``ok``, ``denied``, ``error``). It never holds a value: no
request body, no secret, no setting value — names and metadata only.

Mutating HTTP requests (POST, PUT, PATCH, DELETE under ``/api/``) are recorded by a
middleware, after the response, so a refused request is recorded as ``denied`` with the
principal the guard resolved. Secret reads and writes are recorded by the secret store.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from skyloft.core.db import connect

log = logging.getLogger(__name__)

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
MODULE_PATH = re.compile(r"^/api/m/(?P<module>[a-z][a-z0-9-]*)(?:/|$)")
SYSTEM = "system"  # principal for actions taken by the core itself or a module's code


def outcome_for(status: int) -> str:
    if status in (401, 403):
        return "denied"
    return "ok" if status < 400 else "error"


class AuditLog:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def record(
        self,
        *,
        principal: str,
        module: str,
        action: str,
        outcome: str,
        target: str | None = None,
        role: str | None = None,
        status: int | None = None,
        request_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Append a row. An audit failure is logged loudly but never breaks the action."""
        try:
            conn = connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO audit (at, principal, role, module, action, target, outcome, "
                    "status, request_id, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        datetime.now(UTC).isoformat(timespec="milliseconds"),
                        principal,
                        role,
                        module,
                        action,
                        target,
                        outcome,
                        status,
                        request_id,
                        json.dumps(detail) if detail else None,
                    ),
                )
            finally:
                conn.close()
        except Exception:
            log.exception("audit: could not record %s %s", action, target)

    def query(
        self,
        *,
        principal: str | None = None,
        module: str | None = None,
        action: str | None = None,
        outcome: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Newest first. ``action`` matches a prefix (``secret.`` finds every secret access)."""
        clauses, params = [], []
        for column, value in (("principal", principal), ("module", module), ("outcome", outcome)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        if action:
            clauses.append("action LIKE ? ESCAPE '\\'")
            params.append(
                action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            )
        if since:
            clauses.append("at >= ?")
            params.append(since)
        if until:
            clauses.append("at < ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                f"SELECT * FROM audit {where} ORDER BY id DESC LIMIT ?", (*params, limit)
            ).fetchall()
        finally:
            conn.close()
        return [
            dict(r) | {"detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows
        ]


def audit_middleware(
    audit: AuditLog,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    async def middleware(request: Request, call_next) -> Response:
        response = await call_next(request)
        if request.method in MUTATING and request.url.path.startswith("/api/"):
            principal = getattr(request.state, "principal", None)
            match = MODULE_PATH.match(request.url.path)
            # Set by the guard: mount prefix + route pattern, e.g. /api/system/settings/{scope}.
            template = getattr(request.state, "route_template", None) or request.url.path
            audit.record(
                principal=principal.id if principal else "anonymous",
                role=str(principal.role) if principal else None,
                module=match["module"] if match else "core",
                action=f"{request.method} {template}",
                target=request.url.path,
                outcome=outcome_for(response.status_code),
                status=response.status_code,
                request_id=getattr(request.state, "request_id", None),
            )
        return response

    return middleware
