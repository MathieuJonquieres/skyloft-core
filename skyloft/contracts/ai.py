"""``ai.inference`` 1.0 (provided by ``ai``) — model listing and completion.

Error codes: ``unknown_model``, ``unavailable`` (no machine can serve it now),
``rejected`` (input refused), ``timeout``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from skyloft.contracts.base import Caller


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """A model the caller may use, and whether it is loaded right now."""

    id: str
    label: str
    context_tokens: int | None = None
    loaded: bool = False
    capabilities: tuple[str, ...] = ()  # e.g. "chat", "vision", "tools"


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["system", "user", "assistant", "tool"]
    content: str


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    model: str
    messages: tuple[Message, ...]
    max_tokens: int | None = None
    temperature: float | None = None
    options: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CompletionChunk:
    """One piece of a streamed answer; the last one has ``done`` and the token counts."""

    text: str
    done: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None


@runtime_checkable
class AiInference(Protocol):
    """``ai.inference`` — chosen machine and model routing are the provider's business."""

    def models(self, caller: Caller) -> Sequence[ModelInfo]: ...

    def complete(self, request: CompletionRequest, caller: Caller) -> Iterator[CompletionChunk]: ...
