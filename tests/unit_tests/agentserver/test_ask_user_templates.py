# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ask_user 模板引用（template_id）单元测试。"""

from __future__ import annotations

import importlib
import json
import re
from unittest.mock import MagicMock

import pytest
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.harness.rails.interrupt.interrupt_base import InterruptResult, RejectResult

from jiuwenswarm.agents.harness.common.rails.ask_user_rail import (
    EXTENDED_INPUT_PARAMS_CN,
    EXTENDED_INPUT_PARAMS_EN,
    StructuredAskUserRail,
    StructuredAskUserTool,
)
from jiuwenswarm.agents.harness.common.rails.ask_user_templates import (
    ASK_USER_TEMPLATES,
    FOLLOW_UP_OPTION_ITEM_SCHEMA,
    REVISE_TEMPLATE_ID,
    AskUserTemplateError,
    normalize_follow_up_options,
    template_input_properties,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
)

CATEGORY_LABELS = ("内容", "设计", "结构", "细节")


def _expand(raw_follow_up_options=None) -> list[dict]:
    return ASK_USER_TEMPLATES[REVISE_TEMPLATE_ID].expand(raw_follow_up_options)


# ---------------------------------------------------------------------------
# 模板结构与前端两卡契约
# ---------------------------------------------------------------------------


def test_revise_template_matches_frontend_twostep_contract():
    """契约来源：packages/web/src/components/AskUserQuestionCard.tsx detectTwostepMode。"""
    questions = _expand()

    assert len(questions) == 1 + len(CATEGORY_LABELS)
    intro, follow_ups = questions[0], questions[1:]
    assert [option["label"] for option in intro["options"]] == list(CATEGORY_LABELS)
    assert intro["question"] == "你想再改哪些方面？（可多选）"
    assert intro["header"] == "再改方向"
    assert intro["multi_select"] is True
    for label, follow_up in zip(CATEGORY_LABELS, follow_ups, strict=True):
        assert follow_up["header"] == f"{label}细化"
        assert follow_up["header"].startswith(label)
        assert follow_up["question"] == f"「{label}」类想再改哪些小点？（可多选）"
        assert follow_up["multi_select"] is True
        assert 2 <= len(follow_up["options"]) <= 4


def test_revise_template_expand_returns_fresh_copies():
    template = ASK_USER_TEMPLATES[REVISE_TEMPLATE_ID]

    first = template.expand()
    second = template.expand()

    assert [q["options"][0]["label"] for q in first[1:]] == [
        "论点补充",
        "风格切换",
        "章节增删",
        "措辞润色",
    ]
    first[1]["options"][0]["label"] = "被改动的副本"
    assert second[1]["options"][0]["label"] == "论点补充", "每次展开必须是独立副本"
    assert template.default_follow_up_options[0][0]["label"] == "论点补充"


def test_normalize_follow_up_options_merges_model_and_default_options():
    template = ASK_USER_TEMPLATES[REVISE_TEMPLATE_ID]

    normalized = normalize_follow_up_options(
        {"内容": [{"label": "补充季度数据"}, {"label": "换成客户案例"}]},
        template,
    )

    assert normalized["内容"] == [{"label": "补充季度数据"}, {"label": "换成客户案例"}]
    for label in ("设计", "结构", "细节"):
        expected = [dict(o) for o in template.default_follow_up_options[CATEGORY_LABELS.index(label)]]
        assert normalized[label] == expected


def test_normalize_follow_up_options_accepts_partial_override_and_json_string():
    template = ASK_USER_TEMPLATES[REVISE_TEMPLATE_ID]
    raw = json.dumps(
        {
            "内容": [
                {"label": " 补充季度数据 ", "description": "补 Q3 数字"},
                {"label": "换成客户案例"},
            ]
        },
        ensure_ascii=False,
    )

    normalized = normalize_follow_up_options(raw, template)

    assert normalized["内容"] == [
        {"label": "补充季度数据", "description": "补 Q3 数字"},
        {"label": "换成客户案例"},
    ]
    assert normalized["设计"] == [dict(o) for o in template.default_follow_up_options[1]]


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ([], "follow_up_options must be an object"),
        ("not json", "follow_up_options must be a JSON object"),
        ('{"内容": []}', "follow_up_options.内容 must contain 2-4 items; received 0"),
        ({"内容": [{"label": f"点{i}"} for i in range(5)]}, "follow_up_options.内容 must contain 2-4 items; received 5"),
        ({"内容": "补充数据, 更换案例"}, "follow_up_options.内容 must be an array"),
        ({"内容": None}, "follow_up_options.内容 must be an array"),
        ({"内容": ["补充数据", {"label": "更换案例"}]}, "follow_up_options.内容[0] must be an object"),
        ({"内容": [{"label": {"nested": "x"}}, {"label": "更换案例"}]}, "follow_up_options.内容[0].label"),
        ({"内容": [{"label": "   "}, {"label": "更换案例"}]}, "follow_up_options.内容[0].label"),
        ({"内容": [{"label": "补充数据"}, {"label": "更换案例", "description": ["x"]}]}, "follow_up_options.内容[1].description"),
        ({"配色": [{"label": "a"}, {"label": "b"}]}, "follow_up_options has unknown keys: '配色'"),
        ({1: [{"label": "a"}, {"label": "b"}]}, "follow_up_options has unknown keys: 1"),
    ],
)
def test_normalize_follow_up_options_rejects_invalid_shapes(raw, fragment):
    template = ASK_USER_TEMPLATES[REVISE_TEMPLATE_ID]

    # 错误文案含 "[0]" 这类正则元字符，按字面匹配。
    with pytest.raises(AskUserTemplateError, match=re.escape(fragment)):
        normalize_follow_up_options(raw, template)


def test_template_input_properties_follow_question_item_limits():
    properties = template_input_properties(ASK_USER_TEMPLATES, "cn")

    assert set(properties) == {"template_id", "follow_up_options"}
    assert properties["template_id"]["enum"] == [REVISE_TEMPLATE_ID]
    follow_up = properties["follow_up_options"]
    assert follow_up["type"] == "object"
    assert set(follow_up["properties"]) == set(CATEGORY_LABELS)
    for category_schema in follow_up["properties"].values():
        assert category_schema["minItems"] == 2
        assert category_schema["maxItems"] == 4
        assert category_schema["items"] is FOLLOW_UP_OPTION_ITEM_SCHEMA
    assert template_input_properties({}, "cn") == {}


# ---------------------------------------------------------------------------
# 工具定义只在有模板时暴露新参数
# ---------------------------------------------------------------------------


def _registered_tool(rail: StructuredAskUserRail) -> StructuredAskUserTool:
    rail.init(MagicMock())
    return rail.get_structured_tools()[0]


def test_tool_without_templates_keeps_original_schema():
    tool = StructuredAskUserTool(language="cn", agent_id="test")

    assert set(tool.card.input_params["properties"]) == {"query", "questions", "return_json"}
    assert "template_id" not in tool.card.description
    assert tool.card.input_params["required"] == ["query"]


def test_tool_with_templates_exposes_template_reference_params():
    tool = StructuredAskUserTool(language="cn", agent_id="test", templates=ASK_USER_TEMPLATES)
    properties = tool.card.input_params["properties"]

    assert properties["template_id"]["enum"] == [REVISE_TEMPLATE_ID]
    assert set(properties["follow_up_options"]["properties"]) == set(CATEGORY_LABELS)
    assert "template_id" in tool.card.description
    assert "模板引用" in tool.card.description
    # questions 仍然可用：不传 template_id 的调用与现在一致。
    assert "questions" in properties


@pytest.mark.parametrize("language", ["cn", "en"])
def test_tool_with_templates_does_not_mutate_shared_schema(language):
    shared = {"cn": EXTENDED_INPUT_PARAMS_CN, "en": EXTENDED_INPUT_PARAMS_EN}[language]

    StructuredAskUserTool(language=language, agent_id="test", templates=ASK_USER_TEMPLATES)

    assert "template_id" not in shared["properties"]


def test_rail_exposes_template_ids_to_its_tool():
    plain_rail = StructuredAskUserRail(language="cn")

    assert plain_rail.template_ids == ()
    assert set(_registered_tool(plain_rail).card.input_params["properties"]) == {
        "query",
        "questions",
        "return_json",
    }

    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    assert rail.template_ids == (REVISE_TEMPLATE_ID,)
    assert "template_id" in _registered_tool(rail).card.input_params["properties"]
