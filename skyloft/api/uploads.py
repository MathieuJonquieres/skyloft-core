"""``/api/uploads``: resumable uploads (see ``skyloft.core.uploads``)."""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from skyloft.core.uploads import UploadError

router = APIRouter(prefix="/api/uploads", tags=["uploads"])


class NewUpload(BaseModel):
    module: str
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0)
    space: str = "default"


def _principal(request: Request, template: str = "/api/uploads/{upload_id}"):
    runtime = request.app.state.skyloft
    request.state.route_template = template  # for the audit row
    principal = runtime.resolver(request)
    request.state.principal = principal
    return runtime, principal


def _error(exc: UploadError) -> JSONResponse:
    body = {"code": exc.code, "message": exc.message, **({"hint": exc.hint} if exc.hint else {})}
    headers = {}
    if "offset" in exc.extra:
        headers["Upload-Offset"] = str(exc.extra["offset"])
        body["offset"] = exc.extra["offset"]
    return JSONResponse(body, status_code=exc.status, headers=headers)


def _owned(runtime, principal, upload_id: str):
    upload = runtime.uploads.get(upload_id)
    if upload.principal != principal.id:
        raise UploadError(
            404, "upload_not_found", f"upload '{upload_id}' does not exist or expired"
        )
    return upload


@router.post("", status_code=201)
def create(request: Request, body: NewUpload):
    runtime, principal = _principal(request, "/api/uploads")
    permission = f"{body.module}:upload"
    if runtime.registry.get(body.module) is None:
        return _error(
            UploadError(404, "unknown_module", f"module '{body.module}' is not installed")
        )
    if not runtime.authz.check(principal, permission):
        raise HTTPException(status_code=403, detail={"code": "forbidden", "permission": permission})
    try:
        upload = runtime.uploads.create(
            module=body.module,
            principal=principal.id,
            filename=body.filename,
            size=body.size,
            space=body.space,
        )
    except UploadError as exc:
        return _error(exc)
    return JSONResponse(
        upload.to_dict(),
        status_code=201,
        headers={"Upload-Offset": "0", "Location": f"/api/uploads/{upload.id}"},
    )


@router.head("/{upload_id}")
def head(request: Request, upload_id: str):
    runtime, principal = _principal(request)
    try:
        upload = _owned(runtime, principal, upload_id)
    except UploadError as exc:
        return Response(status_code=exc.status)
    return Response(
        headers={
            "Upload-Offset": str(upload.offset),
            "Upload-Length": str(upload.size),
            "Cache-Control": "no-store",
        }
    )


@router.patch("/{upload_id}")
async def append(
    request: Request,
    upload_id: str,
    upload_offset: int = Header(alias="Upload-Offset"),
    content_length: int | None = Header(default=None),
):
    runtime, principal = _principal(request)
    try:
        _owned(runtime, principal, upload_id)
        upload = await runtime.uploads.append(
            upload_id, upload_offset, content_length, request.stream()
        )
    except UploadError as exc:
        return _error(exc)
    return JSONResponse(upload.to_dict(), headers={"Upload-Offset": str(upload.offset)})
