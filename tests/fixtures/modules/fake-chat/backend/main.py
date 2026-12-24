"""Consumer of ai.inference: asks the first model and returns the whole answer."""

from __future__ import annotations

from skyloft.sdk import (
    ApiError,
    APIRouter,
    ContractCallError,
    Request,
    caller_from,
    contracts,
    permission,
)

ai = contracts.ai
router = APIRouter()
_ctx = None


@router.post("/ask")
@permission("fake-chat:ask")
def ask(request: Request, body: dict) -> dict:
    inference = _ctx.contract("ai.inference")
    caller = caller_from(request)
    try:
        available = inference.models(caller)
        if not available:
            raise ApiError(503, "no_model", "no model is reachable", hint="wake a machine")
        model = available[0].id
        message = ai.Message("user", str(body.get("text", "")))
        chunks = list(inference.complete(ai.CompletionRequest(model, (message,)), caller))
    except ContractCallError as exc:
        raise ApiError(503, exc.code, exc.message, hint=exc.hint) from None
    return {"model": model, "answer": "".join(c.text for c in chunks).strip()}


def register(ctx):
    global _ctx
    _ctx = ctx
    return router
