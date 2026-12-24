"""Conformance kit for module authors: does a provider honour its contract?

    from skyloft.testing import assert_conforms
    assert_conforms("devices.inventory", Inventory())

Every contract gets the structural checks (implements the Protocol, same parameter names,
takes the ``caller`` the core passes). Contracts with observable behaviour get behavioural
checks too: DTO types, the documented error codes for unknown ids, a stream that ends.
Run it in the module's own tests; the template CI does (P09-04).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable

from skyloft.contracts import CONTRACTS, Caller, ContractCallError, ai, devices
from skyloft.core.authz import Principal, Role

OWNER = Caller(Principal(id="conformance", name="Conformance", role=Role.OWNER, auth="test"))
MISSING_ID = "__skyloft_conformance_missing__"


def _members(protocol: type) -> list[str]:
    return sorted(
        m for m, v in vars(protocol).items() if not m.startswith("_") and inspect.isfunction(v)
    )


def _structural(name: str, impl: object) -> list[str]:
    spec = CONTRACTS.get(name)
    if spec is None:
        return [f"{name}: unknown contract (known: {', '.join(sorted(CONTRACTS))})"]
    if not isinstance(impl, spec.protocol):
        missing = [m for m in _members(spec.protocol) if not callable(getattr(impl, m, None))]
        return [f"{name}: does not implement {spec.protocol.__name__} (missing {missing})"]
    problems = []
    for member in _members(spec.protocol):
        wanted = list(inspect.signature(getattr(spec.protocol, member)).parameters)[1:]
        try:
            params = inspect.signature(getattr(impl, member)).parameters
        except (TypeError, ValueError):
            continue
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            continue
        absent = [p for p in wanted if p not in params]
        if absent:
            problems.append(f"{name}.{member}: missing parameter(s) {absent}")
    return problems


def _expect_code(call: Callable[[], object], code: str, label: str) -> list[str]:
    try:
        result = call()
        if inspect.isgenerator(result):
            list(result)
    except ContractCallError as exc:
        return [] if exc.code == code else [f"{label}: raised code '{exc.code}', expected '{code}'"]
    except Exception as exc:  # the point: anything else leaks the implementation
        return [f"{label}: raised {type(exc).__name__} instead of ContractCallError('{code}')"]
    return [f"{label}: returned instead of raising ContractCallError('{code}')"]


def _devices(impl: devices.DevicesInventory, caller: Caller) -> list[str]:
    problems = []
    machines = impl.list(caller)
    if not all(isinstance(m, devices.Machine) for m in machines):
        problems.append("devices.inventory.list: every item must be a Machine")
    if machines:
        first = machines[0]
        got = impl.get(first.id, caller)
        if not isinstance(got, devices.Machine) or got.id != first.id:
            problems.append("devices.inventory.get: must return the Machine with that id")
        facts = impl.probe(first.id, caller)
        if not isinstance(facts, devices.DeviceFacts) or facts.machine_id != first.id:
            problems.append("devices.inventory.probe: must return DeviceFacts for that machine")
    problems += _expect_code(
        lambda: impl.get(MISSING_ID, caller), "unknown_machine", "devices.inventory.get"
    )
    problems += _expect_code(
        lambda: impl.probe(MISSING_ID, caller), "unknown_machine", "devices.inventory.probe"
    )
    return problems


def _ai(impl: ai.AiInference, caller: Caller) -> list[str]:
    problems = []
    models = impl.models(caller)
    if not all(isinstance(m, ai.ModelInfo) for m in models):
        problems.append("ai.inference.models: every item must be a ModelInfo")
    if models:
        request = ai.CompletionRequest(models[0].id, (ai.Message("user", "ping"),))
        chunks = list(impl.complete(request, caller))
        if not chunks or not all(isinstance(c, ai.CompletionChunk) for c in chunks):
            problems.append("ai.inference.complete: must yield CompletionChunk items")
        elif not chunks[-1].done:
            problems.append("ai.inference.complete: the last chunk must have done=True")
    bad = ai.CompletionRequest(MISSING_ID, (ai.Message("user", "ping"),))
    problems += _expect_code(
        lambda: impl.complete(bad, caller), "unknown_model", "ai.inference.complete"
    )
    return problems


BEHAVIOUR: dict[str, Callable[[object, Caller], list[str]]] = {
    "devices.inventory": _devices,  # type: ignore[dict-item]
    "ai.inference": _ai,  # type: ignore[dict-item]
}


def check_provider(name: str, impl: object, *, caller: Caller = OWNER) -> list[str]:
    """Every way ``impl`` breaks contract ``name``; empty when it conforms."""
    problems = _structural(name, impl)
    if problems or name not in BEHAVIOUR:
        return problems
    try:
        return BEHAVIOUR[name](impl, caller)
    except ContractCallError as exc:
        return [f"{name}: a happy-path call failed with '{exc.code}': {exc.message}"]


def assert_conforms(name: str, impl: object, *, caller: Caller = OWNER) -> None:
    problems = check_provider(name, impl, caller=caller)
    if problems:
        raise AssertionError("\n".join([f"{name}: {len(problems)} problem(s)", *problems]))


def contracts_with_behaviour() -> Iterable[str]:
    return sorted(BEHAVIOUR)
