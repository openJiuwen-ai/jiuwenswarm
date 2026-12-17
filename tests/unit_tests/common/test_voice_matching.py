# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from jiuwenswarm.common import voice_matching
from jiuwenswarm.common.voice_matching import MemberVoiceRegistry

DEFAULT_MODEL = "tts-model"
DEFAULT_CATALOG = """voices:
  - name: Anna
    voice_id: provider-anna
    languages: [en, zh-CN]
    models: [tts-model]
  - name: Bella
    voice_id: provider-bella
    languages: [en, zh-CN]
    models: [tts-model]
  - name: Claire
    voice_id: provider-claire
    languages: [en, zh-CN]
    models: [tts-model]
  - name: Alex
    voice_id: provider-alex
    languages: [en, zh-CN]
    models: [tts-model]
"""
CUSTOM_CATALOG = """voices:
  - name: Custom
    voice_id: custom-voice
    languages: [en, zh-CN]
"""


@pytest.fixture(autouse=True)
def _isolate_voice_catalog(monkeypatch, tmp_path) -> None:
    (tmp_path / "voice_catalog.yaml").write_text(DEFAULT_CATALOG, encoding="utf-8")
    monkeypatch.setattr(
        voice_matching,
        "user_voice_catalog_path",
        lambda: tmp_path / "voice_catalog.yaml",
    )


def test_user_catalog_loads_compatible_voices() -> None:
    catalog = voice_matching.load_tts_voice_catalog()

    assert [voice.name for voice in catalog.voices] == ["Anna", "Bella", "Claire", "Alex"]
    assert catalog.compatible(DEFAULT_MODEL)


def test_missing_catalog_reports_error(tmp_path) -> None:
    (tmp_path / "voice_catalog.yaml").unlink()

    with pytest.raises(FileNotFoundError):
        voice_matching.load_tts_voice_catalog()


def test_invalid_catalog_file_is_reported(tmp_path) -> None:
    (tmp_path / "voice_catalog.yaml").write_text("voices: []\n", encoding="utf-8")

    with pytest.raises(ValueError):
        voice_matching.load_tts_voice_catalog()


def test_save_voice_catalog_persists_and_reloads_catalog(tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"

    catalog = voice_matching.save_voice_catalog(CUSTOM_CATALOG)

    assert path.read_text(encoding="utf-8") == CUSTOM_CATALOG
    assert catalog.voices[0].provider_voice_id == "custom-voice"
    assert [voice.name for voice in voice_matching.load_tts_voice_catalog().voices] == ["Custom"]


def test_save_voice_catalog_rejects_invalid_catalog_without_replacing(tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"
    voice_matching.save_voice_catalog(CUSTOM_CATALOG)
    original = path.read_text(encoding="utf-8")

    with pytest.raises((TypeError, ValueError)):
        voice_matching.save_voice_catalog("voices: []\n")

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("content", [
    "version: 1\nvoices: []\n",
    "voices:\n  - name: A\n    voice_id: a\n    languages: [en]\n    unknown: value\n",
    "voices:\n  - name: A\n    voice_id: a\n    languages: []\n",
])
def test_voice_catalog_rejects_invalid_schema(content) -> None:
    with pytest.raises((TypeError, ValueError)):
        voice_matching.load_voice_catalog_text(content)


def test_voice_catalog_rejects_duplicate_voice_ids() -> None:
    content = """voices:
  - name: First
    voice_id: shared-id
    languages: [en]
  - name: Second
    voice_id: shared-id
    languages: [en]
"""

    with pytest.raises(ValueError):
        voice_matching.load_voice_catalog_text(content)


def test_member_voice_registry_assigns_stable_distinct_voices() -> None:
    registry = MemberVoiceRegistry("session-1", "team-1", DEFAULT_MODEL)

    registry.assign_roster(["leader", "alpha", "beta"], leader_id="leader")
    assignments = [registry.get_voice(member) for member in ("leader", "alpha", "beta")]

    assert len({assignment.provider_voice_id for assignment in assignments}) == 3
    assert registry.get_voice("alpha") == registry.get_voice("alpha")


def test_member_voice_registry_honors_preference_and_language() -> None:
    catalog = voice_matching.load_tts_voice_catalog()
    preferred = catalog.compatible(DEFAULT_MODEL, "zh-CN")[-1]
    registry = MemberVoiceRegistry("session-2", "team-2", DEFAULT_MODEL)

    assignment = registry.assign_voice(
        "leader", preference=preferred.provider_voice_id, language="zh-CN"
    )

    assert assignment.provider_voice_id == preferred.provider_voice_id
    assert registry.get_voice("leader") == assignment


def test_member_voice_registry_accepts_wildcard_voice_models(tmp_path) -> None:
    (tmp_path / "voice_catalog.yaml").write_text(CUSTOM_CATALOG, encoding="utf-8")
    registry = MemberVoiceRegistry("session-3", "team-3", "any-configured-model")

    assignment = registry.assign_voice("leader")

    assert assignment.provider_voice_id == "custom-voice"


def test_member_voice_registry_rejects_unknown_member() -> None:
    registry = MemberVoiceRegistry("session-4", "team-4", DEFAULT_MODEL)

    with pytest.raises(ValueError):
        registry.get_voice("missing")
