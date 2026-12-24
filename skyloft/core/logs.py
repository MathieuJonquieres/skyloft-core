"""Structured logs and request ids.

Every request gets an id: the incoming ``X-Request-ID`` when it is sane, else a new one.
It is returned in the response header, stored in the audit row and attached to every log
record emitted while the request is handled, together with the module id. One id
correlates the three; the UI shows it in its error toast.

Records carry ``request_id``, ``module`` and (on access lines) ``duration_ms``. The text
format prints them as ``key=value``; ``SKYLOFT_LOG_FORMAT=json`` prints one JSON object
per line for a log collector.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import Response

from skyloft.core.current import principal_var

REQUEST_ID_HEADER = "X-Request-ID"
_SANE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_MODULE_LOGGER = re.compile(r"^skyloft\.modules\.(?P<module>[a-z][a-z0-9-]*)")

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)
module_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("module", default=None)

access_log = logging.getLogger("skyloft.access")
_installed = False


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def _install_record_factory() -> None:
    """Attach request_id and module to every record, whatever handler receives it."""
    global _installed
    if _installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = base(*args, **kwargs)
        record.request_id = getattr(record, "request_id", None) or request_id_var.get()
        module = module_var.get()
        if module is None:
            match = _MODULE_LOGGER.match(record.name)
            module = match["module"] if match else None
        record.module_id = module
        current = principal_var.get()
        record.principal_id = current.id if current is not None else None
        return record

    logging.setLogRecordFactory(factory)
    _installed = True


def _principal(record: logging.LogRecord) -> str | None:
    """The access line passes ``principal`` explicitly; any other line gets the current one."""
    return getattr(record, "principal", None) or getattr(record, "principal_id", None)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = f"{record.levelname} {record.name}: {record.getMessage()}"
        extras = [
            f"{key}={value}"
            for key, value in (
                ("request_id", getattr(record, "request_id", None)),
                ("module", getattr(record, "module_id", None)),
                ("principal", _principal(record)),
                ("duration_ms", getattr(record, "duration_ms", None)),
            )
            if value is not None
        ]
        if extras:
            line += " | " + " ".join(extras)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "at": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "module": getattr(record, "module_id", None),
        }
        data["principal"] = _principal(record)
        for key in ("duration_ms", "method", "path", "status"):
            if hasattr(record, key):
                data[key] = getattr(record, key)
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps({k: v for k, v in data.items() if v is not None})


def configure_logging(level: str = "info", fmt: str = "text") -> None:
    """Idempotent: one Skyloft handler on the root logger, replaced on reconfiguration."""
    _install_record_factory()
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_skyloft", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler()
    handler._skyloft = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())


def request_id_middleware() -> Callable[
    [Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]
]:
    async def middleware(request: Request, call_next) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = incoming if _SANE.match(incoming) else new_request_id()
        request.state.request_id = request_id
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers[REQUEST_ID_HEADER] = request_id
            return response
        finally:
            if request.url.path.startswith("/api/"):
                principal = getattr(request.state, "principal", None)
                access_log.info(
                    "%s %s %s",
                    request.method,
                    request.url.path,
                    status,
                    extra={
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "method": request.method,
                        "path": request.url.path,
                        "status": status,
                        "principal": principal.id if principal else None,
                    },
                )
            request_id_var.reset(token)

    return middleware
