"""Request size limits and resumable uploads, owned by the core.

**Body limit.** Every request body is capped (``SKYLOFT_MAX_BODY_BYTES``, 10 MiB). A
``Content-Length`` above the cap is answered ``413`` before the application reads a byte;
a chunked body is counted as it arrives and cut at the cap. Upload chunks have their own
cap.

**Resumable uploads** (a small subset of the tus idea, same origin, behind the guard):

1. ``POST /api/uploads`` ``{module, filename, size, space?}`` → ``{id, offset: 0}``.
   Needs ``<module>:upload``; refused when ``size`` passes the upload cap or the module's
   quota for that space.
2. ``PATCH /api/uploads/{id}`` with ``Upload-Offset: <n>`` and the next bytes. A wrong
   offset is ``409`` with the current one; a chunk that would pass the declared size is
   ``413`` before anything is written. Bytes are streamed to ``state/uploads/<id>.part``.
3. ``HEAD /api/uploads/{id}`` → ``Upload-Offset``: where to resume after a lost connection.
4. When ``offset == size`` the upload is complete; the module calls
   ``ctx.uploads.claim(id, dest)`` to move the file into its state directory.

Unfinished uploads expire (``SKYLOFT_UPLOAD_TTL_HOURS``) and ``purge_expired`` removes
their bytes; no module parses multipart by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from skyloft.core.db import connect
from skyloft.core.errors import SkyloftError
from skyloft.core.logs import _SANE as _SANE_ID
from skyloft.core.logs import new_request_id

UPLOAD_PATH = "/api/uploads/"


class UploadError(SkyloftError):
    """An upload cannot be read or claimed; carries the HTTP status and envelope code."""

    def __init__(
        self, status: int, code: str, message: str, hint: str | None = None, **extra: Any
    ) -> None:
        self.status, self.code, self.message, self.hint, self.extra = (
            status,
            code,
            message,
            hint,
            extra,
        )
        super().__init__(message + (f"\n  hint: {hint}" if hint else ""))


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


async def _send_413(send: Send, limit: int, request_id: str) -> None:
    # Outside FastAPI (nothing has read the body yet), so the envelope is built here.
    body = json.dumps(
        {
            "code": "payload_too_large",
            "message": f"request body larger than {limit} bytes",
            "hint": "use a resumable upload (POST /api/uploads) for large files",
            "request_id": request_id,
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"x-request-id", request_id.encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodyLimitMiddleware:
    """Pure ASGI, so nothing upstream has buffered the body when the limit applies."""

    def __init__(self, app: ASGIApp, *, max_body: int, max_chunk: int) -> None:
        self.app, self.max_body, self.max_chunk = app, max_body, max_chunk

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.max_chunk if scope["path"].startswith(UPLOAD_PATH) else self.max_body
        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _SANE_ID.match(incoming) else new_request_id()
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await _send_413(send, limit, request_id)
            return

        received = 0
        started = responded = False

        async def counting_receive() -> Message:
            nonlocal received, responded
            if responded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    if not started:
                        await _send_413(send, limit, request_id)
                    responded = True
                    # The app sees a client that went away; whatever it answers is dropped.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if responded:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        await self.app(scope, counting_receive, guarded_send)


@dataclass(frozen=True, slots=True)
class Upload:
    """A resumable upload: owner, size, received bytes and completion."""

    id: str
    module: str
    principal: str
    space: str
    filename: str
    size: int
    offset: int
    state: str
    expires_at: str

    @property
    def complete(self) -> bool:
        return self.offset >= self.size

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__slots__}


class Uploads:
    def __init__(
        self,
        db_path: Path,
        root: Path,
        *,
        max_bytes: int,
        ttl: timedelta,
        quota_check=None,
    ) -> None:
        self.db_path, self.root, self.max_bytes, self.ttl = db_path, root, max_bytes, ttl
        self.quota_check = quota_check  # callable(module, space, size) raising on excess

    def _part(self, upload_id: str) -> Path:
        return self.root / f"{upload_id}.part"

    def create(
        self, *, module: str, principal: str, filename: str, size: int, space: str = "default"
    ) -> Upload:
        if size < 0:
            raise UploadError(422, "invalid_size", "size must be zero or more")
        if size > self.max_bytes:
            raise UploadError(
                413, "upload_too_large", f"{size} bytes is above the upload limit of {self.max_bytes}",
                "raise SKYLOFT_UPLOAD_MAX_BYTES if this is intended",
            )  # fmt: skip
        if self.quota_check is not None:
            try:
                self.quota_check(module, space, size)
            except SkyloftError as exc:
                raise UploadError(
                    413, "quota_exceeded", str(exc).splitlines()[0], "free space first"
                ) from None
        name = Path(filename).name or "upload"
        upload_id = uuid.uuid4().hex
        now = _now()
        self.root.mkdir(parents=True, exist_ok=True)
        self._part(upload_id).touch()
        conn = connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO uploads (id, module, principal, space, filename, size, created_at, "
                "updated_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    upload_id,
                    module,
                    principal,
                    space,
                    name,
                    size,
                    _iso(now),
                    _iso(now),
                    _iso(now + self.ttl),
                ),
            )
        finally:
            conn.close()
        return self.get(upload_id)

    def get(self, upload_id: str) -> Upload:
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, module, principal, space, filename, size, offset, state, expires_at "
                "FROM uploads WHERE id = ?",
                (upload_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise UploadError(
                404, "upload_not_found", f"upload '{upload_id}' does not exist or expired"
            )
        return Upload(**dict(row))

    async def append(self, upload_id: str, offset: int, length: int | None, chunks) -> Upload:
        """Write the next bytes at ``offset``; refuse before writing when they cannot fit."""
        upload = self.get(upload_id)
        if upload.state != "open":
            raise UploadError(
                409, "upload_closed", f"upload is {upload.state}", offset=upload.offset
            )
        if offset != upload.offset:
            raise UploadError(
                409, "offset_mismatch", f"offset {offset} does not match {upload.offset}",
                "HEAD the upload and resume from Upload-Offset", offset=upload.offset,
            )  # fmt: skip
        if length is not None and offset + length > upload.size:
            raise UploadError(
                413, "chunk_too_large", f"chunk passes the declared size of {upload.size} bytes"
            )
        written = 0
        part = self._part(upload_id)
        with part.open("r+b") as handle:
            handle.seek(offset)
            try:
                async for chunk in chunks:
                    if offset + written + len(chunk) > upload.size:
                        raise UploadError(
                            413,
                            "chunk_too_large",
                            f"chunk passes the declared size of {upload.size} bytes",
                        )
                    handle.write(chunk)
                    written += len(chunk)
            finally:
                handle.truncate(
                    offset + written
                )  # a cut or refused chunk keeps what fit, nothing more
                handle.flush()
                os.fsync(handle.fileno())
                new_offset = offset + written
                state = "complete" if new_offset >= upload.size else "open"
                conn = connect(self.db_path)
                try:
                    conn.execute(
                        "UPDATE uploads SET offset = ?, state = ?, updated_at = ? WHERE id = ?",
                        (new_offset, state, _iso(_now()), upload_id),
                    )
                finally:
                    conn.close()
        return self.get(upload_id)

    def claim(self, module: str, upload_id: str, dest: Path) -> Path:
        """Move a complete upload of ``module`` to ``dest`` (inside the module's state)."""
        upload = self.get(upload_id)
        if upload.module != module:
            raise UploadError(
                404, "upload_not_found", f"upload '{upload_id}' does not exist or expired"
            )
        if upload.state != "complete":
            raise UploadError(
                409, "upload_incomplete", f"{upload.offset} of {upload.size} bytes received"
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(self._part(upload_id), dest)
        conn = connect(self.db_path)
        try:
            conn.execute(
                "UPDATE uploads SET state = 'claimed', updated_at = ? WHERE id = ?",
                (_iso(_now()), upload_id),
            )
        finally:
            conn.close()
        return dest

    def purge_expired(self, now: datetime | None = None) -> int:
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id FROM uploads WHERE state != 'claimed' AND expires_at <= ?",
                (_iso(now or _now()),),
            ).fetchall()
            for row in rows:
                self._part(row["id"]).unlink(missing_ok=True)
                conn.execute("DELETE FROM uploads WHERE id = ?", (row["id"],))
        finally:
            conn.close()
        return len(rows)


@dataclass(frozen=True, slots=True)
class ModuleUploads:
    """``ctx.uploads``: claim complete uploads into the module's state directory."""

    module: str
    state_dir: Path
    _uploads: Uploads

    def get(self, upload_id: str) -> Upload:
        upload = self._uploads.get(upload_id)
        if upload.module != self.module:
            raise UploadError(
                404, "upload_not_found", f"upload '{upload_id}' does not exist or expired"
            )
        return upload

    def claim(self, upload_id: str, relative: str | Path) -> Path:
        dest = (self.state_dir / relative).resolve()
        if not dest.is_relative_to(self.state_dir.resolve()):
            raise UploadError(
                422, "invalid_destination", "destination must stay in the module's state"
            )
        return self._uploads.claim(self.module, upload_id, dest)
