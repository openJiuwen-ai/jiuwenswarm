"""Occupancy + shot-budget guards (domain-agnostic)."""

from __future__ import annotations

from jiuwenswarm.server.runtime.designer.pipeline.director_contract import (
    _explicit_clip_count_from_prompt,
    infer_shot_budget,
)
from jiuwenswarm.server.runtime.designer.script_analysis import (
    resolve_cast_token_list,
)


PROMPT_3 = (
    "帮我创作一个三分镜15秒的竖屏视频。内容是一位年轻人在即将下班时突然意识到"
    "当天是情人节，不得不匆忙安排约会。第一镜他自白；第二镜用手机订餐厅；"
    "视频结尾是他和他的伴侣烛光晚餐碰杯。"
)


def test_explicit_shot_count_cn_三分镜():
    assert _explicit_clip_count_from_prompt(PROMPT_3) == 3
    assert infer_shot_budget(PROMPT_3, {}) == 3


def test_explicit_shot_count_en():
    assert _explicit_clip_count_from_prompt("Make a 3-shot vertical video") == 3
    assert _explicit_clip_count_from_prompt("four-shot sequence") == 4


def test_explicit_count_overrides_longer_authored_plan():
    assert infer_shot_budget(PROMPT_3, {"target_clip_count": 7}) == 3


def test_single_authored_shot_preserves_multiple_people():
    prompt = "A man at a pulpit addresses a crowd while a woman and a child listen."
    assert infer_shot_budget(prompt, {"clips": [{"on_screen": ["a", "b", "c"]}]}) == 1


def test_smart_graph_shot_budget_ceiling():
    from jiuwenswarm.server.runtime.designer.smart_graph import _shot_budget

    analysis = {"target_clip_count": 3, "user_prompt": PROMPT_3}
    shots = [{"clip_index": i} for i in range(1, 6)]
    assert _shot_budget(analysis, shots) == 3


def test_infer_shot_budget_trusts_llm_above_four():
    """LLM-owned N must not be clamped back to the old 2–4 heuristic ceiling."""
    analysis = {
        "target_clip_count": 6,
        "clips": [{"clip_index": i} for i in range(1, 7)],
    }
    assert infer_shot_budget("A multi-beat story with several settings.", analysis) == 6


def test_normalize_llm_owns_shot_count_not_heuristic_ceiling():
    from jiuwenswarm.server.runtime.designer.script_analysis import _normalize_llm_analysis

    base = {"user_prompt": "A short film about two friends walking through a market then sitting by a lake."}
    parsed = {
        "story_name": "Market Lake",
        "characters": [
            {"id": "char_1", "name": "Alex", "description": "blue jacket; jeans; sneakers"},
            {"id": "char_2", "name": "Sam", "description": "green coat; dark trousers; boots"},
        ],
        "target_clip_count": 5,
        "scenes": [
            {"id": "set_1", "name": "busy street market", "description": "stalls and awnings"},
            {"id": "set_2", "name": "quiet lakeside bench", "description": "still water at dusk"},
        ],
        "clips": [
            {
                "clip_index": i,
                "title": f"Shot {i}",
                "action": f"action {i}",
                "camera": "medium / eye-level",
                "on_screen": ["char_1", "char_2"],
                "setting_id": "set_1" if i < 4 else "set_2",
                "clip_prompt": f"frame {i}",
                "timeline": f"{(i - 1) * 3}-{i * 3}s",
            }
            for i in range(1, 6)
        ],
    }
    out = _normalize_llm_analysis(parsed, base)
    assert out is not None
    assert int(out["target_clip_count"]) == 5
    assert len(out["clips"]) == 5
