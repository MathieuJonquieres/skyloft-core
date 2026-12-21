"""``projects.workspace`` 1.0 (``projects``) and ``vcs.remote`` 1.0 (``github`` or another forge).

Error codes: ``unknown_project``, ``unknown_repository``, ``forbidden``, ``remote_unavailable``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from skyloft.contracts.base import Caller


@dataclass(frozen=True, slots=True)
class Project:
    """A workspace: a folder of ``files.storage`` and optionally a remote repository."""

    id: str
    name: str
    root: str  # virtual path in files.storage
    repository: str | None = None  # vcs.remote repository id
    updated: datetime | None = None


@runtime_checkable
class ProjectsWorkspace(Protocol):
    """``projects.workspace`` — projects the caller may open."""

    def list(self, caller: Caller) -> Sequence[Project]: ...

    def get(self, project_id: str, caller: Caller) -> Project: ...


@dataclass(frozen=True, slots=True)
class Repository:
    """A repository on a forge."""

    id: str
    name: str
    default_branch: str = "main"
    private: bool = True
    web_url: str | None = None


@dataclass(frozen=True, slots=True)
class PullRequest:
    """A change request on a repository."""

    id: str
    title: str
    state: Literal["open", "closed", "merged"]
    source: str
    target: str
    web_url: str | None = None


@runtime_checkable
class VcsRemote(Protocol):
    """``vcs.remote`` — a forge, so ``projects`` never depends on GitHub itself."""

    def repositories(self, caller: Caller) -> Sequence[Repository]: ...

    def clone_url(self, repository_id: str, caller: Caller) -> str: ...

    def pull_requests(self, repository_id: str, caller: Caller) -> Sequence[PullRequest]: ...
