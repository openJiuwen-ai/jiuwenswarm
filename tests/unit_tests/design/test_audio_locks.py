# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.audio_locks import (
    resolve_video_audio_request,
    video_model_supports_native_audio,
)


def test_seedance_supports_native_audio() -> None:
    assert video_model_supports_native_audio("doubao-seedance-2-5-260628")
    assert video_model_supports_native_audio("wan3.0-video")
    assert video_model_supports_native_audio("MiniMax-H3")
    assert video_model_supports_native_audio("MiniMax-H3-Max")
    assert video_model_supports_native_audio("Hailuo-02")
    assert not video_model_supports_native_audio("custom-silent-video")


def test_seedance_does_not_override_to_wan3(monkeypatch) -> None:
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "doubao-seedance-2-5-260628")
    want, override = resolve_video_audio_request(
        {
            "clip_embedded_audio": True,
            "prefer_wan3_clip_audio": True,
            "speech_line": "hello",
            "include_speech": True,
        },
        {"prefer_wan3_clip_audio": True, "audio_intent": {"include_speech": True}},
    )
    assert want is True
    assert override is None


def test_video_gen_family_label_follows_configured_model(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import video_gen_family_label

    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "doubao-seedance-2-5-260628")
    assert video_gen_family_label() == "Seedance"
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "wan3.0-video")
    assert video_gen_family_label() == "Wan"
    monkeypatch.delenv("VIDEO_GEN_MODEL_NAME", raising=False)
    assert video_gen_family_label("MiniMax-Hailuo-02") == "MiniMax"


def test_image_gen_family_label_follows_configured_model(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import image_gen_family_label

    monkeypatch.setenv("VISUAL_GEN_MODEL_NAME", "doubao-seedream-4-5-251128")
    assert image_gen_family_label() == "Seedream"
    monkeypatch.setenv("VISUAL_GEN_MODEL_NAME", "qwen-image-3.0")
    assert image_gen_family_label() == "Qwen"
    monkeypatch.delenv("VISUAL_GEN_MODEL_NAME", raising=False)
    assert image_gen_family_label("wan2.7-image") == "Wan"


def test_clip_playbook_uses_configured_video_family(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.media_model_playbook import playbook_for_role

    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "doubao-seedance-2-5-260628")
    monkeypatch.setenv("VISUAL_GEN_MODEL_NAME", "doubao-seedream-4-5-251128")
    text = playbook_for_role("clip")
    assert "R2V" in text
    assert "Qwen-Image 3.0" not in text
    assert "Prefer 480P" not in text
    assert "call_video_model" in text


def test_non_native_audio_model_does_not_swap_for_dialogue(monkeypatch) -> None:
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "custom-silent-video")
    want, override = resolve_video_audio_request(
        {"clip_embedded_audio": True, "speech_line": "hello"},
        {"prefer_wan3_clip_audio": True},
    )
    assert want is False
    assert override is None


def test_audio_nodes_not_created_when_brief_wants_bgm(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: {
            "can_speech": False,
            "can_music": False,
            "can_video_audio": True,
            "video_audio_model": "wan3.0-video",
        },
    )
    graph = build_smart_video_graph(
        project_id="p",
        prompt="情人节办公室短片，结尾烛光晚餐碰杯",
        analysis={
            "source": "llm",
            "audio": {"include_speech": True, "include_music": True, "policy": "speech_and_music"},
            "characters": [{"id": "char_1", "name": "年轻人"}],
            "scenes": [{"id": "scene_1", "name": "office"}],
            "clips": [
                {
                    "clip_index": 1,
                    "action": "自白",
                    "speech_line": "糟了，今天是情人节",
                    "character_ids": ["char_1"],
                }
            ],
        },
    )
    ids = [str(n.get("id") or "") for n in graph["nodes"]]
    assert "n_music" not in ids
    assert "n_speech" not in ids
    clip = next(
        n
        for n in graph["nodes"]
        if str((n.get("config") or {}).get("role") or "") == "clip"
        or str((n.get("config") or {}).get("pipeline") or "") == "clip"
    )
    cfg = clip.get("config") or {}
    assert cfg.get("clip_embedded_audio") is True
    assert "糟了，今天是情人节" in str(cfg.get("speech_line"))
    prompt = str((cfg.get("generate") or {}).get("prompt") or "")
    assert "LOCK" not in prompt


def test_director_adds_no_audio_nodes_without_music_backend(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.orchestration import assign_audio_node_agents
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    backends = {
        "can_speech": False,
        "can_music": False,
        "can_video_audio": True,
        "video_audio_model": "wan3.0-video",
    }
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: backends,
    )
    graph = build_smart_video_graph(
        project_id="p",
        prompt="office short film with a warm score",
        analysis={
            "source": "llm",
            "audio": {"include_speech": True, "include_music": True, "policy": "speech_and_music"},
            "characters": [{"id": "char_1", "name": "Lead"}],
            "scenes": [{"id": "scene_1", "name": "office"}],
            "clips": [{"clip_index": 1, "action": "monologue", "character_ids": ["char_1"]}],
        },
    )
    assign_audio_node_agents(graph)
    ids = [str(n.get("id") or "") for n in graph["nodes"]]
    assert "n_music" not in ids
    assert "n_speech" not in ids


def test_tts_node_is_never_created_even_when_backend_exists(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.designer.orchestration import assign_audio_node_agents
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: {
            "can_speech": True,
            "can_music": False,
            "can_video_audio": True,
            "video_audio_model": "wan3.0-video",
        },
    )
    graph = build_smart_video_graph(
        project_id="p",
        prompt="A character says hello over a quiet score",
        analysis={
            "source": "llm",
            "audio": {
                "include_speech": True,
                "include_music": True,
                "policy": "speech_and_music",
            },
            "characters": [{"id": "char_1", "name": "Lead"}],
            "scenes": [{"id": "scene_1", "name": "room"}],
            "clips": [
                {
                    "clip_index": 1,
                    "action": "Lead says hello",
                    "speech_line": "Hello",
                    "character_ids": ["char_1"],
                }
            ],
        },
    )
    assign_audio_node_agents(graph)
    ids = [str(n.get("id") or "") for n in graph["nodes"]]
    assert "n_speech" not in ids
    assert "n_music" not in ids
    routing = graph["metadata"]["audio_routing"]
    assert routing["clip_embedded"] is True
    assert routing["speech_nodes"] is False
    assert routing["music_nodes"] is False


def test_silent_placeholder_is_not_mixed():
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import (
        SILENT_MUSIC_PLACEHOLDER_TOKEN,
        is_silent_music_placeholder,
    )
    stub = Path(f"designer_music_run_n_music_{SILENT_MUSIC_PLACEHOLDER_TOKEN}.m4a")
    assert is_silent_music_placeholder(stub)
    assert not is_silent_music_placeholder(Path("theme.mp3"))


@pytest.mark.asyncio
async def test_music_handler_writes_silent_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_AUDIO
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import (
        SILENT_MUSIC_PLACEHOLDER_TOKEN,
        MusicNodeHandler,
    )
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.audio_nodes.graph_workspace_dir",
        lambda _graph: workspace,
    )

    async def _noop_async(*_a, **_k):
        return None, ""

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.audio_nodes._try_music_api",
        _noop_async,
    )
    result = await MusicNodeHandler().execute(
        {"id": "n_music", "type": NODE_TYPE_AUDIO, "config": {"role": "music", "film_duration_sec": 8}},
        NodeExecutionContext(
            graph={"nodes": [], "metadata": {}},
            run_id="run_ph",
            node_id="n_music",
            run={},
        ),
    )
    produced = next(workspace.iterdir())
    assert SILENT_MUSIC_PLACEHOLDER_TOKEN in produced.name
    assert "placeholder" in result.message
    assert produced.suffix.lower() in {".m4a", ".mp3"}


def test_clip_audio_is_dialogue_only() -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import (
        should_request_video_audio,
    )
    from jiuwenswarm.server.runtime.designer.pipeline.video_call_contract import (
        render_clip_audio_clause,
    )

    assert should_request_video_audio(
        {"include_music": True, "bgm_lock": {"mood": "warm"}},
        {"audio_intent": {"include_music": True, "include_speech": False}},
    ) is False
    assert should_request_video_audio(
        {"speech_line": "糟了，今天是情人节"},
        {"audio_intent": {"include_speech": True, "include_music": True}},
    ) is True
    # Clips always carry a no-music clause regardless of session-level music settings.
    assert render_clip_audio_clause({}, {"metadata": {"bgm_lock": {"mood": "tender romantic"}}}, lang="en") == (
        "No music, no score, no underscore, no ambient music bed."
    )
    assert render_clip_audio_clause({}, {"metadata": {"bgm_lock": {"mood": "温柔浪漫"}}}, lang="zh") == (
        "不要配乐、不要背景音乐、不要氛围音床。"
    )


def test_speech_is_default_unless_mime_or_silence() -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import (
        apply_default_speech_policy,
        ensure_audio_locks_on_analysis,
    )
    from jiuwenswarm.server.runtime.designer.skills_loader import detect_audio_intent

    crosstalk = detect_audio_intent("生成一段15秒的相声，两个人在舞台上身着长袍，气氛轻松愉快")
    assert crosstalk["include_speech"] is True
    # Music is opt-in: a film the user did not score stays unscored.
    assert crosstalk["policy"] == "speech"
    assert crosstalk["include_music"] is False
    assert crosstalk["language_lock"] == "zh"

    mime = detect_audio_intent("一段默剧，两个人在舞台上")
    assert mime["include_speech"] is False
    assert mime["policy"] != "silent"
    assert mime["include_music"] is False

    silent = detect_audio_intent("请做一支无声短片")
    assert silent["include_speech"] is False
    assert silent["include_music"] is False
    assert silent["policy"] == "silent"

    kept = ensure_audio_locks_on_analysis(
        {"audio": {"policy": "silent", "include_speech": False, "include_music": False}},
        "A bear waves in a forest.",
    )
    assert kept["audio"]["include_speech"] is False
    assert kept["audio"]["policy"] == "silent"

    opened = apply_default_speech_policy(
        {"policy": "optional_music", "include_speech": False, "include_music": True},
        "生成一段15秒的相声",
    )
    assert opened["include_speech"] is True
    assert opened["policy"] == "speech_and_music"


def test_optional_music_policy_alone_never_asks_for_a_score() -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import (
        resolve_audio_intent_flags,
        stamp_audio_fields_on_clip_config,
    )

    meta = {"audio_intent": {"policy": "optional_music", "include_music": False}}
    cfg: dict[str, object] = {"clip_index": 1, "bgm_lock": {"mood": "warm"}, "include_music": True}
    stamp_audio_fields_on_clip_config(cfg, meta=meta)
    # Clips never carry bgm_lock or include_music; BGM belongs to session metadata only.
    assert "bgm_lock" not in cfg
    assert "include_music" not in cfg
    assert cfg["audio_policy"] == "optional_music"
    assert resolve_audio_intent_flags(meta, {"clip_index": 1})["include_music"] is False


def test_silent_policy_drops_shot_cues_from_the_clip_prompt() -> None:
    from jiuwenswarm.server.runtime.designer.audio_locks import (
        stamp_audio_fields_on_clip_config,
    )
    from jiuwenswarm.server.runtime.designer.pipeline.video_call_contract import (
        render_clip_audio_clause,
    )

    meta = {"audio_intent": {"policy": "silent", "include_speech": False, "include_music": False}}
    shot = {"sfx": ["rain on the roof", "distant thunder"]}
    cfg: dict[str, object] = {"clip_index": 1}
    stamp_audio_fields_on_clip_config(cfg, shot=shot, meta=meta)
    assert cfg["sfx"] == []
    assert cfg["audio_policy"] == "silent"
    clause = render_clip_audio_clause(cfg, lang="en")
    assert "silent" in clause.lower()
    assert "no music" in clause.lower()
    assert "room tone" not in clause.lower()


def test_bgm_lock_stays_at_session_level_and_never_reaches_clips(monkeypatch) -> None:
    from jiuwenswarm.common.schema.designer_graph import node_pipeline
    from jiuwenswarm.server.runtime.designer.orchestration import Director
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: {"can_speech": False, "can_music": True, "can_video_audio": True},
    )
    graph = build_smart_video_graph(
        project_id="p",
        prompt="A cozy cafe film with warm acoustic music",
        analysis={
            "source": "llm",
            "bgm_lock": {"mood": "warm", "style": "solo piano", "instruments": "piano, cello"},
            "audio": {"include_speech": True, "include_music": True, "policy": "speech_and_music"},
            "characters": [{"id": "char_1", "name": "Mia"}],
            "scenes": [{"id": "scene_1", "name": "cafe"}],
            "clips": [
                {
                    "clip_index": 1,
                    "action": "Mia pours coffee",
                    "sfx": ["coffee pouring"],
                    "character_ids": ["char_1"],
                }
            ],
        },
    )
    assert graph["metadata"]["bgm_lock"]["instruments"] == "piano, cello"
    clip = next(n for n in graph["nodes"] if node_pipeline(n) == "clip")
    cfg = clip["config"]
    assert "bgm_lock" not in cfg
    assert "include_music" not in cfg
    # audio_policy & sfx were stamped *before* compose_practice_prompt seeded generate.prompt.
    assert "coffee pouring" in cfg["generate"]["prompt"]
    assert "no music" in cfg["generate"]["prompt"].lower()
    assert "piano, cello" not in cfg["generate"]["prompt"]

    # validate_plan_structure must not overwrite the seeded generate.prompt with shot_brief_prompt.
    Director.__new__(Director).validate_plan_structure(graph)
    assert "coffee pouring" in clip["config"]["generate"]["prompt"]
    assert "no music" in clip["config"]["generate"]["prompt"].lower()

    # User-added clip reviewed by Director must never get a conflicting BGM LOCK prompt block.
    user_clip = {
        "id": "n_user_clip",
        "type": "video",
        "label": "Extra clip",
        "config": {
            "role": "clip",
            "pipeline": "clip",
            "clip_index": 2,
            "user_added": True,
            "prompt": "Mia opens the wooden door.",
            "generate": {"prompt": "Mia opens the wooden door."},
        },
    }
    graph["nodes"].append(user_clip)
    Director.__new__(Director).review_leaf_media_prompt(graph, user_clip)
    assert "BGM LOCK" not in user_clip["config"]["generate"]["prompt"]
    assert "piano, cello" not in user_clip["config"]["generate"]["prompt"]
    assert "bgm_lock" not in user_clip["config"]


def test_silent_smart_graph_stamps_silent_policy_before_seeding_prompt(monkeypatch) -> None:
    from jiuwenswarm.common.schema.designer_graph import node_pipeline
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: {"can_speech": False, "can_music": False, "can_video_audio": True},
    )
    graph = build_smart_video_graph(
        project_id="p",
        prompt="Make a silent short film of Mia walking in the park",
        analysis={
            "source": "llm",
            "audio": {"include_speech": False, "include_music": False, "policy": "silent"},
            "characters": [{"id": "char_1", "name": "Mia"}],
            "scenes": [{"id": "scene_1", "name": "park"}],
            "clips": [{"clip_index": 1, "action": "Mia walks along the path", "character_ids": ["char_1"]}],
        },
    )
    clip = next(n for n in graph["nodes"] if node_pipeline(n) == "clip")
    assert clip["config"]["audio_policy"] == "silent"
    assert "silent" in clip["config"]["generate"]["prompt"].lower()
    assert "room tone" not in clip["config"]["generate"]["prompt"].lower()
