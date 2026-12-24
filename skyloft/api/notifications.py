"""Core API: the caller's own notifications — list, mark read, answer an action."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from skyloft.contracts.base import ContractCallError
from skyloft.core.current import principal_var
from skyloft.core.errors import ApiError

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
STATUS = {"not_found": 404, "already_answered": 409, "no_handler": 409}


class AnswerBody(BaseModel):
    reply: str | None = None


def _recipient(request: Request) -> str:
    principal = request.app.state.skyloft.resolver(request)
    request.state.principal = principal
    principal_var.set(principal)
    return principal.id


def _fail(exc: ContractCallError) -> ApiError:
    return ApiError(STATUS.get(exc.code, 422), exc.code, exc.message, hint=exc.hint)


@router.get("")
def inbox(request: Request, unread: bool = False) -> dict[str, object]:
    who = _recipient(request)
    items = request.app.state.skyloft.notifications.inbox(who, unread_only=unread)
    return {"notifications": items, "unread": sum(1 for item in items if not item["read"])}


@router.post("/{notification_id}/read")
def mark_read(request: Request, notification_id: str) -> dict[str, bool]:
    who = _recipient(request)
    if not request.app.state.skyloft.notifications.mark_read(who, notification_id):
        raise ApiError(404, "not_found", f"no notification '{notification_id}'")
    return {"read": True}


@router.post("/{notification_id}/actions/{action}")
def answer(
    request: Request, notification_id: str, action: str, body: AnswerBody | None = None
) -> dict[str, object]:
    who = _recipient(request)
    try:
        result = request.app.state.skyloft.notifications.answer(
            who, notification_id, action, body.reply if body else None
        )
    except ContractCallError as exc:
        raise _fail(exc) from None
    return {"action": result.action, "reply": result.reply}
