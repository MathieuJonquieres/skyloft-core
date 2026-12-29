"""P09-01: the SDK is frozen, complete for what a module receives, and documented."""

from __future__ import annotations

import ast
import importlib.util
import inspect
import re
import typing
import warnings

import pytest

import skyloft.sdk as sdk
from skyloft.shell import SHELL_DIR, import_map
from tests.helpers import REPO

FROZEN_PY = {
    "SDK_VERSION", "WS_FORBIDDEN", "WS_REVOKED", "APIRouter", "Address", "ApiError",
    "BlobDeleter", "Caller", "ContractCallError", "ContractUnavailable",
    "ContractVersionMismatch", "caller_from", "contracts", "DeviceFacts", "DevicesInventory", "Endpoint",
    "Forbidden", "HTTPException", "JobError", "JobRun", "Machine", "ModuleContext",
    "ModuleStorage", "ModuleUploads", "ModuleWebhooks", "Principal", "QuotaExceeded", "Request", "Role",
    "SecretScopeError", "SecretUnavailable", "ServicesRegistry", "Upload", "UploadError",
    "Usage", "UnsafeUrl", "check_url", "WebSocket", "WebSocketDisconnect", "WebhookRefused", "permission", "sign",
    "stream_response",
}  # fmt: skip
FROZEN_JS = {
    "SDK_VERSION", "ApiError", "api", "usePrincipal", "usePermission", "useSettings", "toast",
    "confirm", "subscribe", "useEvent", "useJob", "pickFile", "upload", "Stack", "Row", "Card",
    "PageTitle", "Badge", "Icon",
    "Button", "Field", "getTheme", "setTheme", "copyText", "CopyButton",
}  # fmt: skip


def _reference():
    spec = importlib.util.spec_from_file_location(
        "sdk_reference", REPO / "scripts" / "sdk_reference.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_python_surface_is_frozen() -> None:
    # Adding a name is a minor release, removing one a major: either way, update this set
    # on purpose.
    assert set(sdk.__all__) == FROZEN_PY
    for name in sdk.__all__:
        assert hasattr(sdk, name)


def test_javascript_surface_is_frozen() -> None:
    url = import_map(SHELL_DIR / "assets")["imports"]["@skyloft/sdk"]
    text = (SHELL_DIR / "assets" / url.rsplit("/", 1)[1]).read_text(encoding="utf-8")
    exported = set(re.findall(r"^export (?:async )?(?:function|const|class) (\w+)", text, re.M))
    assert exported == FROZEN_JS


def _skyloft_types(annotation: object) -> set[type]:
    found: set[type] = set()
    stack = [annotation]
    while stack:
        item = stack.pop()
        if inspect.isclass(item) and item.__module__.startswith("skyloft."):
            found.add(item)
        stack.extend(typing.get_args(item))
    return found


def test_everything_a_module_receives_is_exported() -> None:
    exported = {getattr(sdk, name) for name in sdk.__all__}
    reachable: set[type] = set()
    for cls in (
        sdk.ModuleContext,
        sdk.ModuleStorage,
        sdk.ModuleUploads,
        sdk.ModuleWebhooks,
        sdk.JobRun,
    ):
        for name, member in vars(cls).items():
            if name.startswith("_"):
                continue
            func = member.fget if isinstance(member, property) else member
            if not callable(func):
                continue
            hints = typing.get_type_hints(func, globalns=vars(inspect.getmodule(cls)))
            for hint in hints.values():
                reachable |= _skyloft_types(hint)
    missing = sorted(t.__name__ for t in reachable - exported)
    assert missing == [], f"reachable from the SDK but not exported: {missing}"


def test_modules_import_only_the_sdk() -> None:
    offenders = []
    for path in (REPO / "modules").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            for name in names:
                if name.startswith("skyloft") and name != "skyloft.sdk":
                    offenders.append(f"{path.relative_to(REPO)}: {name}")
    assert offenders == []


def test_private_names_are_refused_with_a_pointer() -> None:
    with pytest.raises(
        AttributeError, match=r"not part of the public SDK \(see docs/reference/sdk.md\)"
    ):
        sdk.SecretStore  # noqa: B018


def test_deprecated_names_keep_working_with_a_warning(monkeypatch) -> None:
    monkeypatch.setitem(sdk.DEPRECATED, "Context", ("ModuleContext", "2.0"))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert sdk.Context is sdk.ModuleContext
    assert "goes away in 2.0; use ModuleContext" in str(caught[0].message)


def test_reference_is_generated_and_current() -> None:
    assert _reference().main(["--check"]) == 0, "uv run python scripts/sdk_reference.py"
    text = (REPO / "docs" / "reference" / "sdk.md").read_text(encoding="utf-8")
    for name in FROZEN_PY | FROZEN_JS:
        assert f"`{name}" in text
