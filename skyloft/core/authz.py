"""Identity and authorization seam (ADR-012).

The seam exists from M1 even though every caller is the owner: modules must ask the core
for the current principal and for permission checks, so the ``accounts`` module can be
added later without touching them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict

from skyloft.core.errors import Forbidden

F = TypeVar("F", bound=Callable[..., object])
PERMISSION_ATTR = "__skyloft_permission__"


class Role(StrEnum):
    """Principal roles, lowest to highest: guest, member, admin, owner."""

    GUEST = "guest"
    MEMBER = "member"
    ADMIN = "admin"
    OWNER = "owner"


ROLE_RANK: dict[Role, int] = {
    Role.GUEST: 0,
    Role.MEMBER: 1,
    Role.ADMIN: 2,
    Role.OWNER: 3,
}


class Principal(BaseModel):
    """The identity attached to a request. Exactly one per request, always."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = "owner"
    name: str = "Operator"
    role: Role = Role.OWNER
    auth: str = "trusted"
    groups: tuple[str, ...] = ()


TRUSTED_PRINCIPAL = Principal()

PrincipalResolver = Callable[[Request], Principal]


def trusted_resolver(_request: Request) -> Principal:
    """Single-user mode: the caller is the owner (ADR-012, mode ``trusted``)."""
    return TRUSTED_PRINCIPAL


def permission(name: str) -> Callable[[F], F]:
    """Declare the permission an endpoint requires.

    A route without this decorator is operator-only, so forgetting it fails closed.
    """

    def decorate(func: F) -> F:
        setattr(func, PERMISSION_ATTR, name)
        return func

    return decorate


def declared_permission(endpoint: object | None) -> str | None:
    if endpoint is None:
        return None
    value = getattr(endpoint, PERMISSION_ATTR, None)
    return value if isinstance(value, str) else None


class Authorizer:
    def check(self, principal: Principal, permission: str, resource: str | None = None) -> bool:
        raise NotImplementedError

    def require(self, principal: Principal, permission: str, resource: str | None = None) -> None:
        if not self.check(principal, permission, resource):
            raise Forbidden(permission, principal.id)

    def grants(self) -> Mapping[str, Role]:
        raise NotImplementedError

    def grant(self, permissions: Mapping[str, Role]) -> None:
        raise NotImplementedError


class DefaultAuthorizer(Authorizer):
    """Deny by default, role based.

    ``owner`` is always allowed. Every other role needs an explicit floor, declared by the
    module in ``[access]`` and registered at load time.
    """

    def __init__(self, grants: Mapping[str, Role] | None = None) -> None:
        self._grants: dict[str, Role] = dict(grants or {})

    def grant(self, permissions: Mapping[str, Role]) -> None:
        self._grants.update(permissions)

    def grants(self) -> Mapping[str, Role]:
        return dict(self._grants)

    def check(self, principal: Principal, permission: str, resource: str | None = None) -> bool:
        del resource  # resource-scoped grants arrive with the accounts module (P11)
        if principal.role is Role.OWNER:
            return True
        floor = self._grants.get(permission)
        if floor is None:
            return False
        return ROLE_RANK[principal.role] >= ROLE_RANK[floor]
