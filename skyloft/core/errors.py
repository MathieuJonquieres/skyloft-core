"""Core exceptions with actionable messages.

Every error a module author can trigger must say which file, which field and what was
expected. A traceback is not a diagnostic.
"""

from __future__ import annotations


class SkyloftError(Exception):
    """Base class for errors that are reported to the operator, not raised to a traceback."""


class ManifestError(SkyloftError):
    def __init__(self, path: str, field: str, message: str, hint: str | None = None) -> None:
        self.path = path
        self.field = field
        self.message = message
        self.hint = hint
        super().__init__(self.render())

    def render(self) -> str:
        lines = [f"{self.path}: {self.field}: {self.message}"]
        if self.hint:
            lines.append(f"  hint: {self.hint}")
        return "\n".join(lines)


class ContractError(SkyloftError):
    pass


class ContractUnavailable(ContractError):
    """A required contract has no provider; the module fails, the core keeps serving."""

    def __init__(self, contract: str, required_by: str | None = None) -> None:
        self.contract = contract
        self.required_by = required_by
        who = f"required by module '{required_by}'" if required_by else "required"
        super().__init__(
            f"contract '{contract}' is not provided ({who}).\n"
            f"  hint: install a module that provides '{contract}' "
            f"(skyloft module list --provides {contract})"
        )


class SecretScopeError(SkyloftError):
    """The module asked for a secret outside its declared ``[permissions] secrets``."""

    def __init__(self, module_id: str, name: str, allowed: list[str]) -> None:
        super().__init__(
            f"module '{module_id}' requested secret '{name}' outside its declared scope.\n"
            f"  declared: {allowed or ['none']}\n"
            f"  hint: add a matching pattern to [permissions].secrets in module.toml"
        )


class SecretUnavailable(SkyloftError):
    """The secret is not set, expired, or the master key is missing (rendered as 503)."""

    pass


class Forbidden(SkyloftError):
    """The principal lacks a permission (rendered as 403)."""

    def __init__(self, permission: str, principal: str | None = None) -> None:
        self.permission = permission
        who = f" for '{principal}'" if principal else ""
        super().__init__(f"permission '{permission}' denied{who}")


class ApiError(SkyloftError):
    """A typed error a module (or the core) raises; the core renders the envelope.

    ``raise ApiError(409, "already_exists", "a folder with that name exists",
    hint="pick another name", name=name)`` → ``409 {code, message, hint, request_id, name}``.
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        headers: dict[str, str] | None = None,
        **extra: object,
    ) -> None:
        self.status, self.code, self.message, self.hint = status, code, message, hint
        self.headers, self.extra = headers or {}, extra
        super().__init__(message + (f"\n  hint: {hint}" if hint else ""))
