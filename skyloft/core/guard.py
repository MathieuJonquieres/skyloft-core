"""Per-module request guard: resolves the principal and enforces the declared permission.

A route that declares no permission is operator-only, so an author who forgets the
decorator loses access instead of leaking it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request

from skyloft.core.authz import Authorizer, PrincipalResolver, Role, declared_permission


def make_guard(
    *,
    module_id: str,
    authz: Authorizer,
    resolver: PrincipalResolver,
) -> Callable[[Request], Awaitable[None]]:
    async def guard(request: Request) -> None:
        principal = resolver(request)
        request.state.principal = principal

        route = request.scope.get("route")
        endpoint = getattr(route, "endpoint", None) or request.scope.get("endpoint")
        required = declared_permission(endpoint)

        if required is None:
            if principal.role is not Role.OWNER:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "forbidden",
                        "reason": "route declares no permission; operator only",
                        "module": module_id,
                    },
                )
            return

        if not authz.check(principal, required):
            raise HTTPException(
                status_code=403,
                detail={"code": "forbidden", "permission": required, "module": module_id},
            )

    return guard
