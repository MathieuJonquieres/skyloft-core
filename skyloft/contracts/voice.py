"""``voice.transcription`` 1.0 and ``voice.synthesis`` 1.0 (provided by ``voice``).

Error codes: ``unsupported_media``, ``unavailable``, ``too_long``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from skyloft.contracts.base import Caller


@dataclass(frozen=True, slots=True)
class Transcript:
    text: str
    language: str | None = None
    duration_s: float | None = None


@dataclass(frozen=True, slots=True)
class Audio:
    media_type: str
    data: bytes


@runtime_checkable
class VoiceTranscription(Protocol):
    """``voice.transcription`` — speech to text."""

    def transcribe(
        self, audio: Audio, caller: Caller, *, language: str | None = None
    ) -> Transcript: ...


@runtime_checkable
class VoiceSynthesis(Protocol):
    """``voice.synthesis`` — text to speech."""

    def synthesize(self, text: str, caller: Caller, *, voice: str | None = None) -> Audio: ...
