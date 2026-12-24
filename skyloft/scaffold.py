"""``skyloft module new``: a module repository that passes its own tests on day one.

Templates live in ``skyloft/templates``: ``base`` holds what every module repository has
(README, CI, dev ``pyproject.toml``, ``.gitignore``), and each template adds its own files
on top. Every file ends in ``.tmpl``; a path part starting with ``dot-`` becomes a dot
file, so the templates stay visible to packaging and invisible to the core's own linters.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from skyloft import SDK_VERSION
from skyloft.core.errors import SkyloftError
from skyloft.core.manifest import KEBAB

TEMPLATES = Path(__file__).parent / "templates"
CHOICES = ("minimal", "tab-job")
SKYLOFT_GIT = "https://github.com/MathieuJonquieres/Skyloft-Public"


class ScaffoldError(SkyloftError):
    pass


@dataclass(frozen=True)
class Scaffold:
    root: Path
    files: list[Path]


def _target_name(relative: Path) -> Path:
    parts = [("." + p[4:]) if p.startswith("dot-") else p for p in relative.parts]
    parts[-1] = parts[-1].removesuffix(".tmpl")
    return Path(*parts)


def _render(text: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def new_module(
    module_id: str,
    target: Path,
    *,
    template: str = "minimal",
    name: str | None = None,
) -> Scaffold:
    """Write a module repository for ``module_id`` into ``target`` (absent or empty)."""
    if not KEBAB.match(module_id):
        raise ScaffoldError(
            f"{module_id}: id: must be kebab-case (a-z, 0-9, '-'), starting with a letter\n"
            "  hint: for example 'weather' or 'home-energy'"
        )
    if template not in CHOICES:
        raise ScaffoldError(
            f"{template}: template: unknown\n  hint: choose one of {', '.join(CHOICES)}"
        )
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ScaffoldError(
            f"{target}: target: exists and is not empty\n"
            "  hint: pick a new directory; nothing is ever overwritten"
        )
    major, minor, _ = SDK_VERSION.split(".", 2)
    values = {
        "id": module_id,
        "name": name or module_id.replace("-", " ").title(),
        "version": "0.1.0",
        "sdk": f"^{major}.{minor}",
        "template": template,
        "skyloft_git": SKYLOFT_GIT,
    }
    sources: dict[Path, Path] = {}
    for layer in ("base", template):
        for path in sorted((TEMPLATES / layer).rglob("*.tmpl")):
            sources[_target_name(path.relative_to(TEMPLATES / layer))] = path
    written = []
    for relative, source in sorted(sources.items()):
        out = target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_render(source.read_text(encoding="utf-8"), values), encoding="utf-8")
        written.append(out)
    return Scaffold(root=target, files=written)
