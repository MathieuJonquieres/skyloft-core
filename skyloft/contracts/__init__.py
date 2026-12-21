"""Every contract of the inventory: name, version, Protocol, DTOs and error codes.

A contract is the only way two modules interact (ADR-009). Each has a ``MAJOR.MINOR``
version: a provider declares the version it implements (``"devices.inventory@1.0"`` in
``[provides]``), a consumer the range it accepts (``"devices.inventory@^1.0"`` in
``[requires]``). A plain name means the current version / its major. The core refuses a
provider outside the consumer's range with a message naming both sides.

A new capability is a new contract or a minor version adding optional members, never a
semantic change of an existing one (P09-02).
"""

from __future__ import annotations

from skyloft.contracts import (
    ai,
    auth,
    backup,
    devices,
    files,
    notifications,
    projects,
    services,
    voice,
)
from skyloft.contracts.base import (
    Caller,
    ContractCallError,
    ContractSpec,
    ContractVersionMismatch,
    Network,
    caller_from,
    network_of,
    redact,
    satisfies,
)

CONTRACTS: dict[str, ContractSpec] = {
    spec.name: spec
    for spec in (
        ContractSpec(
            "devices.inventory", "1.0", devices.DevicesInventory, "module",
            "machines and their live facts", wrap=devices.RedactingInventory,
        ),
        ContractSpec(
            "services.registry", "1.0", services.ServicesRegistry, "core",
            "where a machine's service is reachable, for this caller",
        ),
        ContractSpec("files.storage", "1.0", files.FilesStorage, "module", "user files"),
        ContractSpec("files.backend", "1.0", files.FilesBackend, "module", "raw storage behind drive"),
        ContractSpec(
            "projects.workspace", "1.0", projects.ProjectsWorkspace, "module", "project workspaces"
        ),
        ContractSpec("vcs.remote", "1.0", projects.VcsRemote, "module", "a code forge"),
        ContractSpec("ai.inference", "1.0", ai.AiInference, "module", "models and completion"),
        ContractSpec(
            "voice.transcription", "1.0", voice.VoiceTranscription, "module", "speech to text"
        ),
        ContractSpec("voice.synthesis", "1.0", voice.VoiceSynthesis, "module", "text to speech"),
        ContractSpec(
            "notifications.transport", "1.0", notifications.NotificationsTransport, "core",
            "deliver a notification to a principal",
        ),
        ContractSpec("backup.target", "1.0", backup.BackupTarget, "module", "off-machine snapshots"),
        ContractSpec("auth.provider", "1.0", auth.AuthProvider, "module", "request authentication"),
    )
}  # fmt: skip


def parse_ref(ref: str) -> tuple[str, str | None]:
    """``"devices.inventory@^1.0"`` → ``("devices.inventory", "^1.0")``."""
    name, _, version = ref.partition("@")
    return name.strip(), (version.strip() or None)


def default_range(name: str) -> str:
    spec = CONTRACTS.get(name)
    return f"^{spec.major}.0" if spec else "*"


def default_version(name: str) -> str:
    spec = CONTRACTS.get(name)
    return spec.version if spec else "1.0"


__all__ = [
    "CONTRACTS",
    "Caller",
    "ContractCallError",
    "ContractSpec",
    "ContractVersionMismatch",
    "Network",
    "ai",
    "auth",
    "backup",
    "caller_from",
    "default_range",
    "default_version",
    "devices",
    "files",
    "network_of",
    "notifications",
    "parse_ref",
    "projects",
    "redact",
    "satisfies",
    "services",
    "voice",
]
