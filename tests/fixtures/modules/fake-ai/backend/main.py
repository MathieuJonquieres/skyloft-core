"""ai.inference built on devices.inventory: shows down, timeout and partial handling."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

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
PROBE_TIMEOUT_S = 0.3
_pool = ThreadPoolExecutor(max_workers=4)
_ctx = None


class Inference:
    """Models = reachable machines. Slow or silent machines are skipped, not waited for."""

    def __init__(self, inventory):
        self.inventory = inventory
        self.degraded: list[str] = []

    def models(self, caller):
        machines = self.inventory.list(caller)  # ContractCallError propagates: inventory down
        futures = {m.id: _pool.submit(self.inventory.probe, m.id, caller) for m in machines}
        found, degraded = [], []
        for machine_id, future in futures.items():
            try:
                facts = future.result(timeout=PROBE_TIMEOUT_S)
            except FutureTimeout:
                degraded.append(f"{machine_id}: timeout")
                continue
            if facts.reachable:
                found.append(
                    ai.ModelInfo(f"echo@{machine_id}", f"Echo on {machine_id}", loaded=True)
                )
            else:
                degraded.append(f"{machine_id}: unknown")
        self.degraded = degraded
        return found

    def complete(self, request, caller):
        known = {m.id for m in self.models(caller)}
        if request.model not in known:
            raise ContractCallError("unknown_model", f"no model '{request.model}'")
        text = request.messages[-1].content
        for word in text.split():
            yield ai.CompletionChunk(word + " ")
        yield ai.CompletionChunk(
            "", done=True, input_tokens=len(text.split()), output_tokens=len(text.split())
        )


_provider: Inference | None = None


def provider():
    return _provider


router = APIRouter()


@router.get("/models")
@permission("fake-ai:read")
def models(request: Request) -> dict:
    try:
        found = _provider.models(caller_from(request))
    except ContractCallError as exc:
        raise ApiError(503, exc.code, exc.message, hint=exc.hint) from None
    return {"models": [m.id for m in found], "degraded": _provider.degraded}


def register(ctx):
    global _ctx, _provider
    _ctx = ctx
    _provider = Inference(ctx.contract("devices.inventory"))
    return router
