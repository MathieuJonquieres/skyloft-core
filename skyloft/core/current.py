"""Request-scoped context: who is calling, for logs and for module handlers.

Set by the guard once the principal is resolved; read by the log record factory
(``principal`` on every line of the request) and by ``ctx.principal``.
"""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from skyloft.core.authz import Principal

principal_var: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    "principal", default=None
)
