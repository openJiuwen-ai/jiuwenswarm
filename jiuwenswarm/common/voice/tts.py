"""Supplied-text speech synthesis through SiliconFlow."""

from __future__ import annotations

from dataclasses import dataclass

from .config import TtsConfig

MAX_TTS_TEXT_CHARS = 800
MAX_AUDIO_BYTES = 8 * 1024 * 1024


class TtsError(RuntimeError):
    """A failed synthesis never returns partial audio."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TtsAudio:
    audio: bytes
    transcript: str | None
    voice: str
    model: str
    first_audio_ms: float
    synthesis_ms: float
    audio_mime: str
    sample_rate: int | None


class TtsSession:
    """One consumer-owned session, with explicit per-utterance voice selection."""

    def __init__(self, config: TtsConfig | None = None):
        from .providers.siliconflow import SiliconFlowTtsSession

        self.config = config if config is not None else TtsConfig.from_environment()
        self.config.validate()
        self._provider = SiliconFlowTtsSession(self.config)

    async def start(self) -> None:
        await self._provider.start()

    async def synthesize(self, text: str, voice: str) -> TtsAudio:
        return await self._provider.synthesize(text, voice)

    async def aclose(self) -> None:
        await self._provider.aclose()
