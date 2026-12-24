"""One error shape for every 4xx and 5xx: ``{code, message, hint?, request_id, ...}``.

Modules raise typed errors (``ApiError``, ``HTTPException``, core ``SkyloftError``
subclasses); the core renders them. An unhandled exception becomes a ``500`` envelope
naming the module, never a stack trace or an HTML page; the traceback goes to the log,
with the same request id, so the id in the UI toast finds it.
"""

from __future__ import annotations

import logging
import re
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from skyloft.core.errors import ApiError, Forbidden, SecretUnavailable, SkyloftError
from skyloft.core.logs import REQUEST_ID_HEADER, new_request_id, request_id_var

log = logging.getLogger("skyloft.errors")
MODULE_PATH = re.compile(r"^/api/m/(?P<module>[a-z][a-z0-9-]*)(?:/|$)")


def _code_for(status: int) -> str:
    try:
        return HTTPStatus(status).phrase.lower().replace(" ", "_").replace("-", "_")
    except ValueError:
        return "error"


def _split_hint(text: str) -> tuple[str, str | None]:
    lines = [line.strip() for line in text.strip().splitlines()]
    hint = next(
        (line.removeprefix("hint:").strip() for line in lines if line.startswith("hint:")), None
    )
    message = " ".join(line for line in lines if not line.startswith("hint:")) or "error"
    return message, hint


def envelope(
    request: Request,
    status: int,
    code: str,
    message: str,
    hint: str | None = None,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or new_request_id()
    body: dict[str, Any] = {"code": code, "message": message}
    if hint:
        body["hint"] = hint
    body["request_id"] = request_id
    for key, value in extra.items():
        if key not in body and value is not None:
            body[key] = value
    return JSONResponse(
        body, status_code=status, headers={**(headers or {}), REQUEST_ID_HEADER: request_id}
    )


def install(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            data = dict(detail)
            code = str(data.pop("code", _code_for(exc.status_code)))
            message = str(
                data.pop("message", None)
                or data.pop("reason", None)
                or _code_for(exc.status_code).replace("_", " ")
            )
            hint = data.pop("hint", None)
            return envelope(request, exc.status_code, code, message, hint, exc.headers, **data)
        message, hint = (
            _split_hint(str(detail))
            if detail
            else (_code_for(exc.status_code).replace("_", " "), None)
        )
        return envelope(
            request, exc.status_code, _code_for(exc.status_code), message, hint, exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(p) for p in e.get("loc", ()) if p != "body"),
                "message": e.get("msg", ""),
            }
            for e in exc.errors()
        ]
        first = errors[0] if errors else {"field": "", "message": "invalid request"}
        return envelope(
            request, 422, "invalid_request", f"{first['field']}: {first['message']}".lstrip(": "),
            "check the request against /api/docs", errors=errors,
        )  # fmt: skip

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return envelope(
            request, exc.status, exc.code, exc.message, exc.hint, exc.headers, **exc.extra
        )

    @app.exception_handler(SkyloftError)
    async def skyloft_error(request: Request, exc: SkyloftError) -> JSONResponse:
        status = getattr(exc, "status", None)
        if isinstance(exc, Forbidden):
            status, code = 403, "forbidden"
        elif isinstance(exc, SecretUnavailable):
            status, code = 503, "secret_unavailable"
        elif status is not None:
            code = getattr(exc, "code", _code_for(status))
        else:
            status, code = 500, type(exc).__name__.removesuffix("Error").lower() or "error"
        message, hint = _split_hint(str(exc))
        if status >= 500:
            log.error("%s: %s", type(exc).__name__, message)
        return envelope(request, status, code, message, hint, getattr(exc, "headers", None))

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        match = MODULE_PATH.match(request.url.path)
        where = f"module '{match['module']}'" if match else "the core"
        # Runs in ServerErrorMiddleware, after the request middleware reset the id.
        token = request_id_var.set(getattr(request.state, "request_id", None))
        try:
            log.exception("unhandled error in %s on %s %s", where, request.method, request.url.path)
        finally:
            request_id_var.reset(token)
        if match:
            runtime = getattr(request.app.state, "skyloft", None)
            if runtime is not None:
                runtime.registry.note_error(
                    match["module"], "route", f"{type(exc).__name__}: {exc}".strip()
                )
        return envelope(
            request, 500, "internal_error", f"unexpected error in {where}",
            "the request id finds the traceback in the server log",
            module=match["module"] if match else None,
        )  # fmt: skip
