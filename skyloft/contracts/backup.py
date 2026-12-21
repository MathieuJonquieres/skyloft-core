"""``backup.target`` 1.0 (``backup-restic``, USB, S3...) — where snapshots go.

The core engine produces and verifies archives; a target only stores them. Error codes:
``unavailable``, ``not_found``, ``quota_exceeded``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class StoredSnapshot:
    name: str
    size: int
    stored_at: datetime | None = None


@runtime_checkable
class BackupTarget(Protocol):
    """``backup.target`` — copy archives off the machine and back."""

    def put(self, archive: Path) -> StoredSnapshot: ...

    def list(self) -> Sequence[StoredSnapshot]: ...

    def get(self, name: str, dest_dir: Path) -> Path: ...

    def delete(self, name: str) -> None: ...
