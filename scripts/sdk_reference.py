"""Generate ``docs/reference/sdk.md`` from the SDK itself (Python and JavaScript).

    uv run python scripts/sdk_reference.py           # write
    uv run python scripts/sdk_reference.py --check   # exit 1 when the file is stale

Python: every name in ``skyloft.sdk.__all__`` with its signature and the first paragraph
of its docstring; the public methods and properties of the classes a module receives.
JavaScript: the exports of ``@skyloft/sdk`` with the comment line above each.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "reference" / "sdk.md"
# Classes whose members are part of the contract, not only their name.
DETAILED = ("ModuleContext", "ModuleStorage", "ModuleUploads", "ModuleWebhooks", "JobRun")


# Third-party re-exports: one line of our own instead of their long docstrings.
EXTERNAL = {
    "APIRouter": "FastAPI router a module's register() returns; mounted under /api/m/<id>.",
    "HTTPException": "FastAPI HTTP error; rendered in the core's error envelope.",
    "WebSocket": "Starlette WebSocket, for routes under the module guard.",
    "Request": "The incoming HTTP request (FastAPI); pass it to caller_from().",
    "WebSocketDisconnect": "Raised when the client closes a WebSocket.",
}


def _first_paragraph(obj: object) -> str:
    # Own docstring only: an inherited one describes the parent, not this name.
    doc = obj.__dict__.get("__doc__") if inspect.isclass(obj) else inspect.getdoc(obj)
    doc = inspect.cleandoc(doc or "")
    if inspect.isclass(obj) and doc.startswith(f"{obj.__name__}("):
        return ""  # dataclass auto-doc
    return " ".join(doc.split("\n\n", 1)[0].split())


def _signature(obj: object) -> str:
    try:
        text = str(inspect.signature(obj))
    except (TypeError, ValueError):
        return ""
    return re.sub(r"\s+", " ", text)


def _members(cls: type) -> list[str]:
    lines = []
    for name, member in sorted(vars(cls).items()):
        if name.startswith("_"):
            continue
        if isinstance(member, property):
            lines.append(f"  - `{name}` (property): {_first_paragraph(member.fget)}".rstrip(": "))
        elif inspect.isfunction(member):
            lines.append(
                f"  - `{name}{_signature(member)}`: {_first_paragraph(member)}".rstrip(": ")
            )
    return lines


def python_section() -> list[str]:
    import skyloft.sdk as sdk

    lines = [
        "## Python: `skyloft.sdk`",
        "",
        f"SDK version {sdk.SDK_VERSION}. Import only from `skyloft.sdk`; nothing else is public.",
        "",
    ]
    for name in sorted(sdk.__all__, key=str.lower):
        obj = getattr(sdk, name)
        if inspect.isclass(obj):
            kind = "class"
        elif callable(obj) and not hasattr(obj, "__origin__"):
            kind = "function"
        else:
            kind = "value"
        if name == "BlobDeleter":
            kind = "type"
        head = f"- **`{name}`** ({kind})"
        if kind == "function":
            head = f"- **`{name}{_signature(obj)}`** (function)"
        summary = EXTERNAL.get(name) or (_first_paragraph(obj) if kind != "value" else "")
        lines.append(f"{head}: {summary}" if summary else head)
        if name in DETAILED:
            lines += _members(obj)
    if sdk.DEPRECATED:
        lines += ["", "### Deprecated", ""]
        for old, (new, removal) in sorted(sdk.DEPRECATED.items()):
            lines.append(f"- `{old}` → `{new}`, removed in {removal}")
    else:
        lines += ["", "Nothing is deprecated."]
    return lines


def contracts_section() -> list[str]:
    from skyloft.contracts import CONTRACTS

    lines = [
        "## Contracts: `skyloft.sdk.contracts`",
        "",
        'Declare `"name@1.0"` in `[provides]` and `"name@^1.0"` in `[requires]`; a plain name',
        "means the current version. Methods taking a `caller` get the `Caller` the core derived.",
        "",
    ]
    for name in sorted(CONTRACTS):
        spec = CONTRACTS[name]
        module = inspect.getmodule(spec.protocol)
        lines.append(
            f"### `{name}` {spec.version} — {spec.summary} (provided by {spec.provided_by})"
        )
        lines.append("")
        lines.append(f"`{module.__name__.removeprefix('skyloft.')}.{spec.protocol.__name__}`:")
        for member, func in sorted(vars(spec.protocol).items()):
            if not member.startswith("_") and inspect.isfunction(func):
                lines.append(f"- `{member}{_signature(func)}`")
        dtos = [
            obj.__name__
            for obj in vars(module).values()
            if dataclasses.is_dataclass(obj) and obj.__module__ == module.__name__
        ]
        if dtos:
            lines.append(f"- DTOs: {', '.join(f'`{d}`' for d in sorted(dtos))}")
        codes = re.search(r"[Ee]rror codes: (.+?)(?:\.\n|\.$)", inspect.getdoc(module) or "", re.S)
        if codes:
            lines.append(f"- Error codes: {' '.join(codes[1].split())}")
        lines.append("")
    return lines


JS_EXPORT = re.compile(r"^export (?:async )?(?:function|const|class) (\w+)", re.M)


def javascript_section() -> list[str]:
    from skyloft.shell import SHELL_DIR, import_map

    url = import_map(SHELL_DIR / "assets")["imports"]["@skyloft/sdk"]
    text = (SHELL_DIR / "assets" / url.rsplit("/", 1)[1]).read_text(encoding="utf-8")
    lines = [
        "## JavaScript: `@skyloft/sdk`",
        "",
        "Resolved by the shell's import map; mark it external in a module build.",
        "",
    ]
    source_lines = text.splitlines()
    for match in JS_EXPORT.finditer(text):
        name = match[1]
        index = text[: match.start()].count("\n")
        comments = []
        for line in reversed(source_lines[:index]):
            if not line.startswith("//"):
                break
            comments.insert(0, line.lstrip("/ ").strip())
        summary = " ".join(comments)
        lines.append(f"- **`{name}`**" + (f": {summary}" if summary else ""))
    return lines


def render() -> str:
    lines = [
        "# SDK reference",
        "",
        "<!-- Generated by scripts/sdk_reference.py — do not edit by hand. -->",
        "",
        "The public surface a module may use, frozen for 1.x (ADR-015). Anything not listed",
        "is core-internal and may change without notice.",
        "",
        *python_section(),
        "",
        *contracts_section(),
        *javascript_section(),
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != text:
            print(
                f"{TARGET.relative_to(ROOT)}: stale\n  hint: uv run python scripts/sdk_reference.py"
            )
            return 1
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
