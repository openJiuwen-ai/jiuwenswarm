# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.server.runtime.designer.pipeline.clip_prompt_handoff import (
    handoff_clause_for_prompt,
    stamp_wan_prompt_handoff,
)
from jiuwenswarm.server.runtime.designer.pipeline.character_consistency import (
    character_consistency_clause,
    character_consistency_from_prior,
)
from jiuwenswarm.server.runtime.designer.audio_locks import (
    resolve_video_audio_request,
    video_model_supports_native_audio,
)


def test_prior_action_never_creates_forbidden_beats():
    assert character_consistency_from_prior(prior_action="the man starts running toward the door") == (
        character_consistency_from_prior(prior_action="the man stands still")
    )


def test_optional_helper_only_uses_independent_architecture():
    card = character_consistency_from_prior(
        prior_action="woman begins walking away from the altar",
        prior_prompt="HUGE FULL WAN PROMPT " * 80,
        clip_index=1,
        node_id="n_clip_1", bible={"scene_name": "Blue hall"},
    )
    clause = character_consistency_clause(card)
    assert "Blue hall" in clause
    assert "ALREADY_DONE" not in clause and "altar" not in str(card) and "WAN" not in str(card)


def test_stamp_handoff_saves_own_prompt_and_does_not_stamp_next_clip():
    graph = {
        "nodes": [
            {
                "id": "n_clip_1",
                "type": "video",
                "config": {"role": "clip", "clip_index": 1, "clip_action": "man starts running"},
            },
            {
                "id": "n_clip_2",
                "type": "video",
                "config": {"role": "clip", "clip_index": 2, "continuity_clip_node_id": "n_clip_1"},
            },
        ],
        "metadata": {},
    }
    big = "SHOT1_ONLY_IDENTITY_MARKER " + ("style lock dump " * 40)
    notes = stamp_wan_prompt_handoff(
        graph,
        clip_index=1,
        prompt=big,
        node_id="n_clip_1",
        clip_action="man starts running",
    )
    assert notes
    c1 = graph["nodes"][0]["config"]
    c2 = graph["nodes"][1]["config"]
    assert c1["last_wan_prompt"].startswith("SHOT1_ONLY_IDENTITY_MARKER")
    assert "handoff_artifact_ready" not in c1 and "clip_wan_prompt_log" not in graph["metadata"]
    assert "previous_clip_action" not in c2
    assert "previous_clip_wan_prompt" not in c2
    clause = handoff_clause_for_prompt(
        [
            {
                "clip_index": 1,
                "node_id": "n_clip_1",
                "clip_action": "man starts running",
                "wan_prompt": big,
            }
        ],
        this_clip_index=2,
        this_action="man enters the hallway",
    )
    assert "PREVIOUS CLIP HAD" not in clause
    assert "YOUR ASSIGNMENT" in clause
    assert "SHOT1_ONLY_IDENTITY_MARKER" not in clause
    assert "man starts running" not in clause
    assert "man enters the hallway" in clause
    assert "do not" in clause.lower() or "do NOT" in clause


def test_audio_request_never_overrides_model(monkeypatch):
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "custom-silent-video")
    monkeypatch.delenv("VIDEO_GEN_NATIVE_AUDIO", raising=False)
    assert not video_model_supports_native_audio("custom-silent-video")
    want, override = resolve_video_audio_request(
        {"clip_embedded_audio": True, "include_speech": True, "speech_line": "hello"},
        {"prefer_clip_native_audio": True},
        current_model="custom-silent-video",
    )
    assert want is False
    assert override is None

    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "wan3.0-video")
    want2, override2 = resolve_video_audio_request(
        {"clip_embedded_audio": True, "include_speech": True, "speech_line": "hello"},
        {"prefer_clip_native_audio": True},
        current_model="wan3.0-video",
    )
    assert want2 is True
    assert override2 is None
