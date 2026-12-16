"""Packaged, model-compatible voice catalogs for speech synthesis."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from threading import Lock

import yaml


def _nonblank(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonblank string")
    return value.strip()


def _language(value: str) -> str:
    language = _nonblank(value, "Language").replace("_", "-").lower()
    if language in {"cn", "zh", "zh-cn", "zh-hans"}:
        return "zh-CN"
    if language == "en" or language.startswith("en-"):
        return "en"
    return language


@dataclass(frozen=True)
class VoiceDefinition:
    id: str
    provider_voice_id: str
    models: tuple[str, ...]
    languages: tuple[str, ...]
    description: str = ""


@dataclass(frozen=True)
class VoiceCatalog:
    version: str
    source: str
    voices: tuple[VoiceDefinition, ...]
    default_model: str = ""
    default_voice: str = ""
    default_url: str = ""

    def __post_init__(self) -> None:
        _nonblank(self.version, "Catalog version")
        _nonblank(self.source, "Catalog source")
        if not self.voices:
            raise ValueError("Voice catalog must contain at least one voice")
        ids, provider_ids = set(), set()
        for voice in self.voices:
            _nonblank(voice.id, "Voice ID")
            _nonblank(voice.provider_voice_id, "Provider voice ID")
            if voice.id in ids or voice.provider_voice_id in provider_ids:
                raise ValueError("Duplicate voice IDs in catalog")
            if not voice.models or not voice.languages:
                raise ValueError("Each voice requires explicit models and languages")
            for model in voice.models:
                _nonblank(model, "Voice model")
            for language in voice.languages:
                _nonblank(language, "Voice language")
            ids.add(voice.id)
            provider_ids.add(voice.provider_voice_id)

    def compatible(self, model: str, language: str | None = None) -> tuple[VoiceDefinition, ...]:
        voices = tuple(voice for voice in self.voices if model in voice.models)
        if not voices:
            raise ValueError(f"Unsupported voice model: {model}")
        if language is not None:
            selected = _language(language)
            voices = tuple(voice for voice in voices if selected in voice.languages)
        if not voices:
            raise ValueError(f"No compatible voices for model {model} and language {language}")
        return voices


def _load_voice_catalog(resource) -> VoiceCatalog:
    try:
        data = yaml.safe_load(resource.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError("Invalid voice catalog YAML") from exc
    entries = data.get("voices") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("Invalid voice catalog")
    voices = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid voice catalog entry")
        models, languages = entry.get("models"), entry.get("languages")
        description = entry.get("description", "")
        if not isinstance(models, list) or not isinstance(languages, list) or not isinstance(description, str):
            raise ValueError("Invalid voice catalog entry")
        voices.append(VoiceDefinition(
            _nonblank(entry.get("id"), "Voice ID"),
            _nonblank(entry.get("provider_voice_id"), "Provider voice ID"),
            tuple(_nonblank(value, "Voice model") for value in models),
            tuple(_language(value) for value in languages),
            description,
        ))
    return VoiceCatalog(
        data.get("version"), data.get("source"), tuple(voices),
        data.get("default_model", ""), data.get("default_voice", ""), data.get("default_url", ""),
    )


def load_qwen_voice_catalog(path: Path | None = None) -> VoiceCatalog:
    return load_tts_voice_catalog("qwen_omni") if path is None else _load_voice_catalog(path)


_packaged_voice_catalogs: dict[str, VoiceCatalog] = {}
_packaged_voice_catalog_lock = Lock()


def load_tts_voice_catalog(provider: str) -> VoiceCatalog:
    """Return the process-wide immutable catalog for a packaged TTS provider."""
    if provider not in {"cosyvoice", "qwen_omni"}:
        raise ValueError(f"Unsupported TTS provider: {provider}")
    with _packaged_voice_catalog_lock:
        catalog = _packaged_voice_catalogs.get(provider)
        if catalog is None:
            catalog = _load_voice_catalog(files("jiuwenswarm").joinpath(f"resources/voices/{provider}.yaml"))
            _packaged_voice_catalogs[provider] = catalog
        return catalog
