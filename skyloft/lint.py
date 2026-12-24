"""``skyloft module lint``: what the core would refuse, or regret, before it ships.

Runs in the template CI and again on the unpacked artifact before install or update: an
error blocks, a warning is printed. Every finding says ``path: field: message`` and how to
fix it. Checks:

- the manifest parses and validates (the same parser the core uses);
- the SDK range admits this core's SDK and has an upper bound;
- every contract is known, at a version this core knows;
- the UI does not bundle its own React and imports only what the shell's import map shares;
- the backend imports ``skyloft.sdk`` / ``skyloft.contracts`` only, never another module;
- every ``@permission`` the backend names has a floor in ``[access]`` (warning);
- the artifact stays small.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from skyloft import SDK_VERSION
from skyloft.contracts import CONTRACTS
from skyloft.contracts.base import satisfies
from skyloft.core.artifacts import files_to_pack
from skyloft.core.errors import ManifestError
from skyloft.core.manifest import ModuleManifest, normalize_sdk, parse_manifest

ALLOWED_SKYLOFT = ("skyloft.sdk", "skyloft.contracts")
SHARED_SPECIFIERS = frozenset(
    {"react", "react/jsx-runtime", "react-dom", "react-dom/client", "@skyloft/sdk"}
)
# Strings only a copy of React itself contains.
REACT_MARKERS = (
    "__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED",
    "__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE",
    "__SERVER_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE",
)
JS_IMPORT = re.compile(
    r"""(?:\bimport\s*(?:[\w*{}\s,$]+\s*from\s*)?|\bexport\s*[\w*{}\s,$]*\s*from\s*|\bimport\s*\(\s*)"""
    r"""['"]([^'"]+)['"]"""
)
MAX_TOTAL = 25 * 1024 * 1024
WARN_TOTAL = 5 * 1024 * 1024
MAX_FILE = 10 * 1024 * 1024


@dataclass(frozen=True)
class Finding:
    path: str
    field: str
    message: str
    hint: str
    level: Literal["error", "warning"] = "error"

    def render(self) -> str:
        return f"{self.level}: {self.path}: {self.field}: {self.message}\n  hint: {self.hint}"


@dataclass(frozen=True)
class LintReport:
    module_dir: Path
    findings: list[Finding]

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warning"]

    def render(self) -> str:
        return "\n".join(f.render() for f in self.findings)


def lint_module(module_dir: Path) -> LintReport:
    module_dir = module_dir.resolve()
    manifest_path = module_dir / "module.toml"
    rel = _relative(module_dir)
    if not manifest_path.is_file():
        finding = Finding(rel("module.toml"), "<file>", "missing", "run `skyloft module new`")
        return LintReport(module_dir, [finding])
    try:
        manifest, warnings = parse_manifest(
            manifest_path.read_text(encoding="utf-8"), Path(rel("module.toml"))
        )
    except ManifestError as exc:
        field, hint = exc.field, exc.hint or "see docs/planning/module-format.md"
        if "requires SDK" in exc.message:
            field, hint = "module.sdk", f'use sdk = "^{_mm()}"'
        return LintReport(module_dir, [Finding(exc.path, field, exc.message, hint)])
    findings = [
        Finding(rel("module.toml"), "manifest", w, "fix the manifest", "warning")
        for w in warnings
        if not w.startswith("unknown contract")
    ]
    findings += _sdk(manifest, rel)
    findings += _contracts(manifest, rel)
    findings += _ui(manifest, module_dir, rel)
    findings += _python(module_dir, rel, set(manifest.access))
    findings += _size(module_dir, rel)
    return LintReport(module_dir, findings)


def _relative(root: Path):
    def rel(path: str | Path) -> str:
        path = Path(path)
        return (path.relative_to(root) if path.is_absolute() else path).as_posix()

    return rel


def _sdk(manifest: ModuleManifest, rel) -> list[Finding]:
    where, raw = rel("module.toml"), manifest.module.sdk
    try:
        spec = SpecifierSet(normalize_sdk(raw))
    except (InvalidSpecifier, ValueError) as exc:
        return [Finding(where, "module.sdk", str(exc), f'use a caret range: sdk = "^{_mm()}"')]
    findings = []
    if Version(SDK_VERSION) not in spec:
        findings.append(
            Finding(
                where, "module.sdk", f"'{raw}' excludes this core's SDK {SDK_VERSION}",
                f'use sdk = "^{_mm()}"',
            )
        )  # fmt: skip
    if not any(s.operator in {"<", "<=", "==", "~=", "==="} for s in spec):
        findings.append(
            Finding(
                where, "module.sdk", f"'{raw}' has no upper bound: a future major would load it",
                f'use a caret range: sdk = "^{_mm()}"',
            )
        )  # fmt: skip
    return findings


def _mm() -> str:
    major, minor, _ = SDK_VERSION.split(".", 2)
    return f"{major}.{minor}"


def _contracts(manifest: ModuleManifest, rel) -> list[Finding]:
    where, findings = rel("module.toml"), []
    known = ", ".join(sorted(CONTRACTS))
    sides = (("provides", manifest.provides), ("requires", manifest.requires))
    for side, block in sides:
        for name in block.contracts:
            spec = CONTRACTS.get(name)
            if spec is None:
                findings.append(
                    Finding(where, side, f"unknown contract '{name}'", f"known: {known}")
                )
                continue
            wanted = block.versions.get(name)
            if not wanted:
                continue
            if side == "provides" and wanted != spec.version:
                findings.append(
                    Finding(
                        where, side, f"{name}@{wanted}: this core defines version {spec.version}",
                        f'provide "{name}@{spec.version}"',
                    )
                )  # fmt: skip
            if side == "requires" and not satisfies(spec.version, wanted):
                findings.append(
                    Finding(
                        where, side, f"{name}@{wanted} excludes the only version that exists, "
                        f"{spec.version}", f'require "{name}@^{spec.major}.0"',
                    )
                )  # fmt: skip
    return findings


def _ui(manifest: ModuleManifest, module_dir: Path, rel) -> list[Finding]:
    entry = manifest.ui.entry
    if not entry:
        return []
    entry_path = module_dir / entry
    if not entry_path.is_file():
        return [
            Finding(
                rel("module.toml"), "ui.entry", f"'{entry}' does not exist",
                "build the UI first, or fix the path",
            )
        ]  # fmt: skip
    findings = []
    for path in sorted(entry_path.parent.rglob("*")):
        if path.suffix not in {".js", ".mjs"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(marker in text for marker in REACT_MARKERS):
            findings.append(
                Finding(
                    rel(path), "ui", "bundles its own copy of React",
                    "mark react, react-dom and @skyloft/sdk external in the bundler",
                )
            )  # fmt: skip
        for spec in JS_IMPORT.findall(text):
            problem = _js_specifier(spec, manifest.id)
            if problem:
                findings.append(
                    Finding(rel(path), "ui import", f"'{spec}': {problem[0]}", problem[1])
                )
    return findings


def _js_specifier(spec: str, module_id: str) -> tuple[str, str] | None:
    if spec.startswith(("./", "../")):
        return None
    if spec.startswith(("http://", "https://", "//")):
        return ("remote import, blocked by the shell's CSP", "bundle the dependency")
    if spec.startswith("/"):
        if spec.startswith(f"/api/m/{module_id}/"):
            return None
        return ("reaches outside this module", "use a contract through the backend instead")
    if spec not in SHARED_SPECIFIERS:
        shared = ", ".join(sorted(SHARED_SPECIFIERS))
        return ("not in the shell's import map", f"bundle it; only these are shared: {shared}")
    return None


def _python(module_dir: Path, rel, declared: set[str]) -> list[Finding]:
    findings = []
    for path in files_to_pack(module_dir):
        if path.suffix != ".py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            findings.append(
                Finding(rel(path), f"line {exc.lineno}", f"syntax error: {exc.msg}", "fix the code")
            )
            continue
        depth = len(path.relative_to(module_dir).parts) - 1
        for node in ast.walk(tree):
            used = _permission_name(node)
            if used is not None and used not in declared:
                findings.append(
                    Finding(
                        rel(path), f"line {node.lineno}",
                        f"permission '{used}' is not in [access]: only the owner may call it",
                        f'declare a floor: "{used}" = "member" under [access]', "warning",
                    )
                )  # fmt: skip
            for name, level in _imports(node):
                problem = _py_import(name, level, depth)
                if problem:
                    findings.append(
                        Finding(
                            rel(path),
                            f"line {node.lineno}",
                            f"import '{'.' * level}{name}': {problem[0]}",
                            problem[1],
                        )
                    )
    return findings


def _permission_name(node: ast.AST) -> str | None:
    """``permission("x:read")`` (or ``sdk.permission(...)``) → ``"x:read"``."""
    if not isinstance(node, ast.Call) or not node.args:
        return None
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    first = node.args[0]
    if name == "permission" and isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _imports(node: ast.AST) -> list[tuple[str, int]]:
    if isinstance(node, ast.Import):
        return [(alias.name, 0) for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = node.module or ""
        if node.level == 0 and base == "skyloft":
            return [(f"skyloft.{alias.name}", 0) for alias in node.names]
        return [(base, node.level)]
    return []


def _py_import(name: str, level: int, depth: int) -> tuple[str, str] | None:
    if level:
        if level > depth:
            return ("climbs out of the module", "import from your own package only")
        return None
    top = name.split(".", 1)[0]
    if top == "skyloft" and not any(
        name == allowed or name.startswith(allowed + ".") for allowed in ALLOWED_SKYLOFT
    ):
        return ("core internals are not part of the SDK", "import it from skyloft.sdk")
    if top == "modules" or top.startswith(("skyloft_mod_", "skyloft_module_")):
        return ("modules never import other modules", "require a contract in module.toml")
    return None


def _size(module_dir: Path, rel) -> list[Finding]:
    files = files_to_pack(module_dir)
    findings = []
    total = 0
    for path in files:
        size = path.stat().st_size
        total += size
        if size > MAX_FILE:
            findings.append(
                Finding(
                    rel(path), "size", f"{size // 1024 // 1024} MB, over {MAX_FILE // 1024 // 1024} MB",
                    "download large data at runtime into the module state instead",
                )
            )  # fmt: skip
    if total > MAX_TOTAL:
        findings.append(
            Finding(
                ".", "size", f"artifact is {total // 1024 // 1024} MB, over {MAX_TOTAL // 1024 // 1024} MB",
                "leave build inputs and data out of the module directory",
            )
        )  # fmt: skip
    elif total > WARN_TOTAL:
        findings.append(
            Finding(
                ".", "size", f"artifact is {total // 1024 // 1024} MB",
                "check nothing unneeded is packed", "warning",
            )
        )  # fmt: skip
    return findings
