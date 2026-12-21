"""``auth.provider`` 1.0 (``accounts``, P11) — who is behind a request.

Until a provider is installed the core runs in trusted single-user mode (ADR-012).
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from skyloft.core.authz import Principal


@runtime_checkable
class AuthProvider(Protocol):
    """``auth.provider`` — the core asks it to resolve every request's principal."""

    def authenticate(self, request: Any) -> Principal | None: ...

    def principal(self, principal_id: str) -> Principal | None: ...

    def login_url(self, next_path: str = "/") -> str: ...
