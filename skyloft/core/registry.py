"""Runtime state of every discovered module."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from skyloft.core.manifest import ModuleManifest


class ModuleState(StrEnum):
    OK = "ok"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


@dataclass(slots=True)
class LoadedModule:
    module_id: str
    path: Path
    manifest: ModuleManifest | None = None
    state: ModuleState = ModuleState.FAILED
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    last_error: dict[str, str] | None = None  # the latest route or job failure since boot

    @property
    def health(self) -> str:
        """``ok``, ``degraded`` (serving, but a route or job failed) or the load state."""
        if self.state is not ModuleState.OK:
            return self.state.value
        return "degraded" if self.last_error else "ok"

    @property
    def version(self) -> str | None:
        return self.manifest.version if self.manifest else None

    @property
    def provides(self) -> list[str]:
        return list(self.manifest.provides.contracts) if self.manifest else []

    @property
    def requires(self) -> list[str]:
        return list(self.manifest.requires.contracts) if self.manifest else []

    @property
    def tabs(self) -> list[dict[str, object]]:
        if not self.manifest:
            return []
        entry = self.manifest.ui.entry
        # Served by the loader from the entry's directory: /api/m/<id>/ui/<file>.
        url = f"/api/m/{self.module_id}/ui/{entry.rsplit('/', 1)[-1]}" if entry else None
        return [
            {
                "id": f"{self.module_id}:{tab.id}",
                "tab": tab.id,
                "entry": url,
                "label": tab.label,
                "group": tab.group,
                "icon": tab.icon,
                "order": tab.order,
                "audience": tab.audience,
                "module": self.module_id,
            }
            for tab in self.manifest.ui.tabs
        ]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.module_id,
            "version": self.version,
            "state": self.state.value,
            "error": self.error,
            "health": self.health,
            "last_error": self.last_error,
            "warnings": self.warnings,
            "runtime": self.manifest.entry.runtime if self.manifest else None,
            "provides": self.provides,
            "requires": self.requires,
            "tabs": self.tabs,
            "path": str(self.path),
        }


class ModuleRegistry:
    def __init__(self) -> None:
        self._modules: dict[str, LoadedModule] = {}

    def add(self, module: LoadedModule) -> None:
        self._modules[module.module_id] = module

    def get(self, module_id: str) -> LoadedModule | None:
        return self._modules.get(module_id)

    def all(self) -> list[LoadedModule]:
        return sorted(self._modules.values(), key=lambda item: item.module_id)

    def note_error(self, module_id: str, where: str, message: str) -> None:
        """Remember the latest failure of a loaded module (``where``: route, job, background)."""
        module = self._modules.get(module_id)
        if module is None:
            return
        module.last_error = {
            "where": where,
            "message": message[:500],
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }

    def clear_error(self, module_id: str, where: str) -> None:
        """Forget the latest failure if it came from ``where``, which works again."""
        module = self._modules.get(module_id)
        if module is not None and module.last_error and module.last_error["where"] == where:
            module.last_error = None

    def ok(self) -> list[LoadedModule]:
        return [module for module in self.all() if module.state is ModuleState.OK]

    def tabs(self) -> list[dict[str, object]]:
        tabs: list[dict[str, object]] = []
        for module in self.ok():
            tabs.extend(module.tabs)
        return sorted(
            tabs, key=lambda tab: (tab["group"] != "main", tab["group"], tab["order"], tab["id"])
        )
