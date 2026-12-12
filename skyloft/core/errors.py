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
    def __init__(self, module_id: str, name: str, allowed: list[str]) -> None:
        super().__init__(
            f"module '{module_id}' requested secret '{name}' outside its declared scope.\n"
            f"  declared: {allowed or ['none']}\n"
            f"  hint: add a matching pattern to [permissions].secrets in module.toml"
        )


class SecretUnavailable(SkyloftError):
    pass


class Forbidden(SkyloftError):
    def __init__(self, permission: str, principal: str | None = None) -> None:
        self.permission = permission
        who = f" for '{principal}'" if principal else ""
        super().__init__(f"permission '{permission}' denied{who}")
