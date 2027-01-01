# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Domain-agnostic shot consistency contract tests."""

from __future__ import annotations


def _two_clip_graph() -> dict:
    return {
        "nodes": [
            {
                "id": "n_clip_1",
                "config": {
                    "role": "clip",
                    "setting_id": "set_a",
                    "clip_index": 1,
                    "clip_action": "Alex turns to look at the calendar",
                    "speech_line": "Oh no, it's Valentine's Day!",
                    "camera": "medium shot",
                    "on_screen": ["char_alex"],
                },
            },
            {
                "id": "n_clip_2",
                "config": {
                    "role": "clip",
                    "setting_id": "set_a",
                    "clip_index": 2,
                    "clip_action": "Alex walks to the window",
                    "speech_line": "Oh no, it's Valentine's Day!",
                    "camera": "tracking shot",
                    "on_screen": ["char_alex"],
                },
            },
        ]
    }


def test_intentionally_repeated_speech_survives_same_setting_and_legacy_suppression() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.shot_consistency_contract import (
        enforce_speech_uniqueness,
        merge_storyboard_consistency,
    )

    graph = _two_clip_graph()
    cfg = dict(graph["nodes"][1]["config"])
    out, notes = merge_storyboard_consistency(cfg, graph=graph)
    assert out == cfg and notes == []
    assert "already_done" not in out and "end_state" not in out
    assert "forbidden_speech" not in out

    # Direct enforce path
    cfg2 = dict(graph["nodes"][1]["config"])
    cfg2["previous_clip_speech"] = "Oh no, it's Valentine's Day!"
    cfg2["forbidden_speech"] = ["Oh no, it's Valentine's Day!"]
    cleared, n2 = enforce_speech_uniqueness(cfg2, graph=graph)
    assert cleared == cfg and n2 == []


def test_cross_setting_does_not_carry_speech() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.shot_consistency_contract import (
        merge_storyboard_consistency,
    )

    graph = _two_clip_graph()
    graph["nodes"][1]["config"]["setting_id"] = "set_b"
    cfg = dict(graph["nodes"][1]["config"])
    out, _notes = merge_storyboard_consistency(cfg, graph=graph)
    # Different setting: speech uniqueness should not clear from set_a.
    assert str(out.get("speech_line") or "") == "Oh no, it's Valentine's Day!"
