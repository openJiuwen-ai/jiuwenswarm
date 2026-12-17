# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""User-managed voice catalogs and deterministic per-member voice assignment."""

from __future__ import annotations

import os
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

import yaml

from jiuwenswarm.common.paths import get_config_dir

MAX_VOICE_CATALOG_BYTES = 256 * 1024
MAX_VOICES = 200
MAX_VOICE_NAME_CHARS = 100
MAX_VOICE_ID_CHARS = 200
MAX_DESCRIPTION_CHARS = 500
MAX_LANGUAGES = 10
MAX_MODELS = 10

_VOICE_FIELDS = frozenset({"name", "voice_id", "languages", "description", "models"})


def _nonblank(value: object, label: str) -> str:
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


def _string_list(value: object, label: str, *, required: bool, limit: int) -> tuple[str, ...]:
    if value is None:
        if required:
            raise ValueError(f"{label} is required")
        return ()
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    if required and not value:
        raise ValueError(f"{label} must not be empty")
    if len(value) > limit:
        raise ValueError(f"{label} must contain at most {limit} entries")
    values = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label} entries must be nonblank strings")
        values.append(item.strip())
    return tuple(values)


@dataclass(frozen=True)
class VoiceDefinition:
    name: str
    provider_voice_id: str
    languages: tuple[str, ...]
    models: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class VoiceCatalog:
    voices: tuple[VoiceDefinition, ...]

    def __post_init__(self) -> None:
        if not self.voices:
            raise ValueError("Voice catalog must contain at least one voice")
        names, provider_ids = set(), set()
        for voice in self.voices:
            _nonblank(voice.name, "Voice name")
            _nonblank(voice.provider_voice_id, "Voice provider ID")
            if not voice.languages:
                raise ValueError("Each voice requires at least one language")
            if voice.name in names:
                raise ValueError(f"Duplicate voice name in catalog: {voice.name}")
            if voice.provider_voice_id in provider_ids:
                raise ValueError(f"Duplicate voice ID in catalog: {voice.provider_voice_id}")
            names.add(voice.name)
            provider_ids.add(voice.provider_voice_id)

    def compatible(self, model: str, language: str | None = None) -> tuple[VoiceDefinition, ...]:
        voices = tuple(
            voice for voice in self.voices
            if not voice.models or model in voice.models
        )
        if not voices:
            raise ValueError(f"Unsupported voice model: {model}")
        if language is not None:
            selected = _language(language)
            voices = tuple(voice for voice in voices if selected in voice.languages)
        if not voices:
            raise ValueError(f"No compatible voices for model {model} and language {language}")
        return voices


def _voice_catalog_from_data(data: object) -> VoiceCatalog:
    if not isinstance(data, dict):
        raise TypeError("Voice catalog must be a mapping")
    unknown = set(data) - {"voices"}
    if unknown:
        raise ValueError(f"Voice catalog has unknown fields: {', '.join(sorted(unknown))}")
    entries = data.get("voices")
    if not isinstance(entries, list):
        raise TypeError("Voice catalog must contain a voices list")
    if not entries:
        raise ValueError("Voice catalog must contain at least one voice")
    if len(entries) > MAX_VOICES:
        raise ValueError(f"Voice catalog must contain at most {MAX_VOICES} voices")
    voices = []
    for index, entry in enumerate(entries):
        label = f"voices[{index}]"
        if not isinstance(entry, dict):
            raise TypeError(f"{label} must be a mapping")
        unknown = set(entry) - _VOICE_FIELDS
        if unknown:
            raise ValueError(f"{label} has unknown fields: {', '.join(sorted(unknown))}")
        name = _nonblank(entry.get("name"), f"{label}.name")
        if len(name) > MAX_VOICE_NAME_CHARS:
            raise ValueError(f"{label}.name must contain at most {MAX_VOICE_NAME_CHARS} characters")
        provider_voice_id = _nonblank(entry.get("voice_id"), f"{label}.voice_id")
        if len(provider_voice_id) > MAX_VOICE_ID_CHARS:
            raise ValueError(f"{label}.voice_id must contain at most {MAX_VOICE_ID_CHARS} characters")
        # Normalize and de-duplicate language tags while preserving catalog order.
        language_values = _string_list(
            entry.get("languages"), f"{label}.languages", required=True, limit=MAX_LANGUAGES,
        )
        languages_list = []
        for language in language_values:
            normalized_language = _language(language)
            if normalized_language not in languages_list:
                languages_list.append(normalized_language)
        languages = tuple(languages_list)
        description = entry.get("description", "")
        if not isinstance(description, str):
            raise TypeError(f"{label}.description must be a string")
        description = description.strip()
        if len(description) > MAX_DESCRIPTION_CHARS:
            raise ValueError(f"{label}.description must contain at most {MAX_DESCRIPTION_CHARS} characters")
        models = _string_list(
            entry.get("models"), f"{label}.models", required=False, limit=MAX_MODELS,
        )
        voices.append(VoiceDefinition(
            name=name,
            provider_voice_id=provider_voice_id,
            languages=languages,
            models=models,
            description=description,
        ))
    return VoiceCatalog(tuple(voices))


def load_voice_catalog_text(text: str) -> VoiceCatalog:
    """Validate a YAML voice catalog without persisting it."""
    if not isinstance(text, str):
        raise TypeError("Voice catalog must be text")
    if len(text.encode("utf-8")) > MAX_VOICE_CATALOG_BYTES:
        raise ValueError(f"Voice catalog must be at most {MAX_VOICE_CATALOG_BYTES} bytes")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError("Invalid voice catalog YAML") from exc
    return _voice_catalog_from_data(data)


def load_voice_catalog_file(path: Path) -> VoiceCatalog:
    return load_voice_catalog_text(Path(path).read_text(encoding="utf-8"))


def user_voice_catalog_path() -> Path:
    return get_config_dir() / "voice_catalog.yaml"


def load_tts_voice_catalog() -> VoiceCatalog:
    """Load the user-managed voice catalog."""
    path = user_voice_catalog_path()
    if not path.is_file():
        raise FileNotFoundError(f"No voice catalog configured at {path}")
    return load_voice_catalog_file(path)


def load_voice_catalog(model: str) -> VoiceCatalog:
    """Return the active catalog when it supports ``model``."""
    catalog = load_tts_voice_catalog()
    catalog.compatible(model)
    return catalog


def save_voice_catalog(content: str) -> VoiceCatalog:
    """Validate and atomically persist a user-provided voice catalog."""
    catalog = load_voice_catalog_text(content)
    path = user_voice_catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".voice_catalog.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return catalog


@dataclass(frozen=True)
class VoiceAssignment:
    session_id: str
    team_name: str
    member_id: str
    voice_id: str
    provider_voice_id: str
    model: str
    languages: tuple[str, ...]


class MemberVoiceRegistry:
    """Atomic deterministic assignments within one trusted native Team scope.

    ``assign_voice`` admits a member from the host's roster/creation path.
    ``get_voice`` only resolves existing bindings, including departed members
    with queued speech. Selection: explicit preference, unused, then least-used;
    catalog order breaks ties. Existing objects never change voice implicitly.
    """

    def __init__(
        self, session_id: str, team_name: str, model: str, *,
        catalog: VoiceCatalog | None = None,
    ) -> None:
        self._session_id = _nonblank(session_id, "Session ID")
        self._team_name = _nonblank(team_name, "Team name")
        self._model = _nonblank(model, "Model")
        self._catalog = catalog or load_voice_catalog(model)
        self._catalog.compatible(self.model)
        self._bindings: dict[str, VoiceAssignment] = {}
        self._lock = RLock()

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def team_name(self) -> str:
        return self._team_name

    @property
    def model(self) -> str:
        return self._model

    def assign_voice(
        self, member_id: str, preference: str | None = None, *, language: str | None = None,
    ) -> VoiceAssignment:
        member_id = _nonblank(member_id, "Member ID")
        if preference is not None:
            preference = _nonblank(preference, "Voice preference")
        with self._lock:
            existing = self._bindings.get(member_id)
            if existing is not None:
                if preference is not None and preference not in {existing.voice_id, existing.provider_voice_id}:
                    raise ValueError("Member already has a stable voice assignment")
                if language is not None and _language(language) not in existing.languages:
                    raise ValueError("Assigned voice does not support the requested language")
                return existing
            candidates = self._catalog.compatible(self.model, language)
            if preference is not None:
                candidates = tuple(
                    voice for voice in candidates
                    if preference in {voice.name, voice.provider_voice_id}
                )
                if len(candidates) != 1:
                    raise ValueError("Explicit voice preference is unknown or incompatible")
            usage = Counter(binding.provider_voice_id for binding in self._bindings.values())
            voice = min(candidates, key=lambda candidate: usage[candidate.provider_voice_id])
            assignment = VoiceAssignment(
                self.session_id, self.team_name, member_id, voice.name,
                voice.provider_voice_id, self.model, voice.languages,
            )
            self._bindings[member_id] = assignment
            return assignment

    def assign_roster(self, member_ids: Iterable[str], *, leader_id: str) -> None:
        members = {_nonblank(member, "Member ID") for member in member_ids}
        if leader_id not in members:
            raise ValueError("Leader must belong to the canonical roster")
        with self._lock:
            for member in [leader_id, *sorted(members - {leader_id})]:
                self.assign_voice(member)

    def get_voice(self, member_id: str) -> VoiceAssignment:
        with self._lock:
            assignment = self._bindings.get(_nonblank(member_id, "Member ID"))
            if assignment is None:
                raise ValueError("Unknown member voice; assign through the trusted member path first")
            return assignment

    def update_catalog(self, catalog: VoiceCatalog) -> None:
        """Only future assignments see catalog edits; queued bindings stay valid."""
        catalog.compatible(self.model)
        with self._lock:
            self._catalog = catalog
