"""``files.storage`` 1.0 (provided by ``drive``) and ``files.backend`` 1.0 (storage adapters).

``files.storage`` is what modules use: paths are virtual, access is checked for the
caller. ``files.backend`` is what ``drive`` uses to put bytes somewhere (S3, WebDAV...):
no caller, no permissions, just storage. Error codes: ``not_found``, ``exists``,
``forbidden``, ``quota_exceeded``, ``conflict`` (etag mismatch).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from skyloft.contracts.base import Caller


@dataclass(frozen=True, slots=True)
class FileEntry:
    """A file or folder: virtual path, size, modification time and an etag for conflicts."""

    path: str
    name: str
    kind: Literal["file", "dir"]
    size: int = 0
    modified: datetime | None = None
    etag: str | None = None
    media_type: str | None = None


@dataclass(frozen=True, slots=True)
class Quota:
    """Bytes used and, if the backend has one, the limit."""

    used: int
    total: int | None = None


@runtime_checkable
class FilesStorage(Protocol):
    """``files.storage`` — user-facing files, permission-checked for the caller."""

    def list(self, path: str, caller: Caller) -> Sequence[FileEntry]: ...

    def stat(self, path: str, caller: Caller) -> FileEntry: ...

    def read(self, path: str, caller: Caller) -> Iterator[bytes]: ...

    def write(
        self, path: str, chunks: Iterable[bytes], caller: Caller, *, if_match: str | None = None
    ) -> FileEntry: ...

    def mkdir(self, path: str, caller: Caller) -> FileEntry: ...

    def delete(self, path: str, caller: Caller) -> None: ...


@runtime_checkable
class FilesBackend(Protocol):
    """``files.backend`` — raw storage behind ``drive``; never exposed to a browser."""

    def list(self, path: str) -> Sequence[FileEntry]: ...

    def stat(self, path: str) -> FileEntry: ...

    def read(self, path: str, offset: int = 0, length: int | None = None) -> Iterator[bytes]: ...

    def write(self, path: str, chunks: Iterable[bytes]) -> FileEntry: ...

    def mkdir(self, path: str) -> FileEntry: ...

    def delete(self, path: str) -> None: ...

    def quota(self) -> Quota: ...
