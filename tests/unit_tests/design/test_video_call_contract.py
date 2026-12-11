# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Video call preparation preserves authored prose and exact dialogue."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks


_NO_MUSIC_EN = "No music, no score, no underscore, no ambient music bed."


@pytest.mark.parametrize(
    "prompt",
    [
        "镜头缓慢推近，咖啡师穿白衬衫和棕色围裙，站在吧台左侧擦拭杯子。",
        "Sam stays by the window in his grey coat. The camera holds still.",
        "PREVIOUS CLIP HAD: Sam left. YOUR ASSIGNMENT: hold on the empty doorway.",
        "STYLE LOCK: watercolor. Do not add extras. Sam reaches for the blue flask.",
        "阿岚回头。",
        "镜头缓慢推近，人物微笑。" * 300,
    ],
)
def test_authored_video_prompt_is_not_semantically_rewritten(prompt: str) -> None:
    cfg = {
        "clip_action": "A different storyboard action",
        "previous_clip_action": prompt,
        "cast_names": ["A character omitted from this framing"],
        "costume_lock": "navy sweater",
        "language_lock": "zh",
        "time_of_day_lock": {"time_of_day": "morning"},
    }
    expected = f"{prompt}\n\n{_NO_MUSIC_EN}"
    sent = apply_wan_call_locks(prompt, cfg=cfg, graph={})
    assert sent == expected
    assert cfg["last_wan_prompt"] == expected
    # Re-running the stamped prompt is idempotent (no duplicated audio clause).
    assert apply_wan_call_locks(sent, cfg=cfg, graph={}) == expected


@pytest.mark.parametrize("mode", ["i2v", "r2v"])
def test_reference_led_video_prompt_is_also_preserved(mode: str) -> None:
    prompt = "承接上一镜，女孩走出花园，镜头停在门边的风铃上。"
    cfg = {"reference_call_mode": mode, "clip_action": "different wording", "lighting": "warm"}
    assert apply_wan_call_locks(prompt, cfg=cfg) == f"{prompt}\n\n{_NO_MUSIC_EN}"


@pytest.mark.parametrize("prompt", [None, "", "  ", [], {"action": "wave"}])
def test_invalid_video_prompt_fails_before_stamping(prompt: object) -> None:
    cfg = {}
    with pytest.raises(ValueError, match="non-empty string"):
        apply_wan_call_locks(prompt, cfg=cfg)
    assert "last_wan_prompt" not in cfg


@pytest.mark.parametrize("speech", [{"char_1": ["hello"]}, ["hello"]])
def test_invalid_dialogue_structure_is_rejected(speech: object) -> None:
    with pytest.raises(ValueError, match="must be"):
        apply_wan_call_locks("Sam waves.", cfg={"speech_by_character": speech})


def test_missing_dialogue_is_appended_once_without_changing_the_original_prompt() -> None:
    prompt = '近景，阿岚微笑着说：“早上好。”镜头保持稳定。'
    graph = {"metadata": {"script_analysis": {"characters": [
        {"id": "char_1", "name": "阿岚"},
        {"id": "char_2", "name": "小林"},
    ]}}}
    cfg = {"speech_by_character": {"char_1": "早上好。", "char_2": "来一杯咖啡，谢谢。"}}
    sent = apply_wan_call_locks(prompt, cfg=cfg, graph=graph)
    assert sent == prompt + '\n\nDialogue: 小林: "来一杯咖啡，谢谢。"\n\n' + _NO_MUSIC_EN
    assert apply_wan_call_locks(sent, cfg=cfg, graph=graph) == sent


def test_serialized_speech_line_checks_words_without_the_speaker_id_prefix() -> None:
    graph = {"metadata": {"script_analysis": {"characters": [{"id": "char_1", "name": "Sam"}]}}}
    cfg = {"speech_line": "char_1: Let's go!"}
    prompt = 'Sam turns toward the door and says, "Let\'s go!"'
    assert apply_wan_call_locks(prompt, cfg=cfg, graph=graph) == f"{prompt}\n\n{_NO_MUSIC_EN}"


def test_long_explicit_dialogue_is_not_truncated() -> None:
    line = "这是明确要求保留的完整台词。" * 30
    cfg = {"speech_by_character": {"narrator": line}}
    sent = apply_wan_call_locks("镜头保持稳定。", cfg=cfg)
    assert line in sent


def test_silent_clip_gets_silent_clause_and_practice_prompt_is_not_duplicated() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        compose_practice_prompt,
    )

    silent_cfg = {"audio_policy": "silent"}
    sent = apply_wan_call_locks("Sam stands in the rain.", cfg=silent_cfg)
    assert sent == "Sam stands in the rain.\n\nSound: silent — no dialogue, no effects, no music."
    assert apply_wan_call_locks(sent, cfg=silent_cfg) == sent

    practice_cfg = {"cast_names": ["Sam"], "on_screen": ["Sam"], "clip_action": "Sam pours tea."}
    seeded = compose_practice_prompt(cfg=practice_cfg, graph={}, action="Sam pours tea.")
    assert seeded.lower().count("no ambient music bed") == 1
    sent_seeded = apply_wan_call_locks(seeded, cfg=practice_cfg, graph={})
    assert sent_seeded == seeded
    assert "clip_audio_clause" not in practice_cfg
    assert apply_wan_call_locks(sent_seeded, cfg=practice_cfg, graph={}) == seeded


def test_zh_and_silent_practice_prompt_reruns_never_split_inline_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        compose_practice_prompt,
    )

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "zh",
    )
    zh_cfg = {"cast_names": ["小明"], "on_screen": ["小明"], "clip_action": "小明倒茶。"}
    seeded_zh = compose_practice_prompt(cfg=zh_cfg, graph={}, action="小明倒茶。")
    first = apply_wan_call_locks(seeded_zh, cfg=zh_cfg, graph={})
    assert first == seeded_zh
    assert "clip_audio_clause" not in zh_cfg
    # Re-running with the stamped prompt must keep the exact original sentence intact.
    second = apply_wan_call_locks(first, cfg=zh_cfg, graph={})
    third = apply_wan_call_locks(second, cfg=zh_cfg, graph={})
    assert second == seeded_zh
    assert third == seeded_zh

    # Even if a legacy config recorded the clause string, mid-sentence text is never stripped.
    zh_cfg["clip_audio_clause"] = "不要配乐、不要背景音乐、不要氛围音床。"
    assert apply_wan_call_locks(seeded_zh, cfg=zh_cfg, graph={}) == seeded_zh
    assert "clip_audio_clause" not in zh_cfg

    # Agent-authored standalone paragraph still strips cleanly when policy switches to silent.
    agent_cfg: dict = {}
    agent_first = apply_wan_call_locks("小明站在雨中。", cfg=agent_cfg, graph={})
    assert agent_first == "小明站在雨中。\n\n不要配乐、不要背景音乐、不要氛围音床。"
    agent_cfg["audio_policy"] = "silent"
    agent_silent = apply_wan_call_locks(agent_first, cfg=agent_cfg, graph={})
    assert agent_silent == "小明站在雨中。\n\n声音：静音，无对白、无音效、无音乐。"

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    silent_practice_cfg = {
        "cast_names": ["Sam"],
        "on_screen": ["Sam"],
        "clip_action": "Sam pours tea.",
        "audio_policy": "silent",
    }
    seeded_silent = compose_practice_prompt(cfg=silent_practice_cfg, graph={}, action="Sam pours tea.")
    first_silent = apply_wan_call_locks(seeded_silent, cfg=silent_practice_cfg, graph={})
    second_silent = apply_wan_call_locks(first_silent, cfg=silent_practice_cfg, graph={})
    assert first_silent == seeded_silent
    assert second_silent == seeded_silent
    assert "clip_audio_clause" not in silent_practice_cfg


def test_user_toolbar_edit_is_not_appended_with_audio_clause() -> None:
    prompt = "Custom user edit with exact sound instructions."
    cfg = {
        "user_edit_prompt": prompt,
        "generate": {"prompt": prompt, "prompt_origin": "user"},
    }
    assert apply_wan_call_locks("ignored agent text", cfg=cfg, graph={}) == prompt
