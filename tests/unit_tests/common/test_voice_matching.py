from __future__ import annotations

import pytest

from jiuwenswarm.common.voice_matching import (
    MemberVoiceRegistry,
    load_tts_voice_catalog,
)


def test_cosyvoice_catalog_loads_compatible_voices() -> None:
    catalog = load_tts_voice_catalog()

    assert catalog.default_model
    assert catalog.default_voice
    assert len(catalog.compatible(catalog.default_model)) >= 2


def test_member_voice_registry_assigns_stable_distinct_voices() -> None:
    catalog = load_tts_voice_catalog()
    registry = MemberVoiceRegistry("session-1", "team-1", catalog.default_model)

    registry.assign_roster(["leader", "alpha", "beta"], leader_id="leader")
    assignments = [registry.get_voice(member) for member in ("leader", "alpha", "beta")]

    assert len({assignment.provider_voice_id for assignment in assignments}) == 3
    assert registry.get_voice("alpha") == registry.get_voice("alpha")


def test_member_voice_registry_honors_preference_and_language() -> None:
    catalog = load_tts_voice_catalog()
    preferred = catalog.compatible(catalog.default_model, "zh-CN")[-1]
    registry = MemberVoiceRegistry("session-2", "team-2", catalog.default_model)

    assignment = registry.assign_voice(
        "leader", preference=preferred.provider_voice_id, language="zh-CN"
    )

    assert assignment.provider_voice_id == preferred.provider_voice_id
    assert registry.get_voice("leader") == assignment


def test_member_voice_registry_rejects_unknown_member() -> None:
    catalog = load_tts_voice_catalog()
    registry = MemberVoiceRegistry("session-3", "team-3", catalog.default_model)

    with pytest.raises(ValueError):
        registry.get_voice("missing")
