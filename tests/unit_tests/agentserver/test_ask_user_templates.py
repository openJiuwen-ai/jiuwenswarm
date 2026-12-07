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
from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest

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
    """契约来源在 relay-claw 仓库（OfficeClaw web 前端，不在本仓）：
    packages/web/src/components/AskUserQuestionCard.tsx 的 detectTwostepMode。
    前端按纯结构识别两步卡：第 1 题的选项 label 是后续各题 header 的前缀，
    且题数 = 第 1 题选项数 + 1；满足时拆成「方向卡 + 细化卡」两张卡，
    细化卡只展示用户所选大类对应的那道题。
    """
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


# ---------------------------------------------------------------------------
# resolve_interrupt 展开模板
# ---------------------------------------------------------------------------


def _make_tool_call(arguments: dict) -> ToolCall:
    return ToolCall(
        id="tc_ask",
        type="function",
        name="ask_user",
        arguments=json.dumps(arguments, ensure_ascii=False),
    )


async def _resolve(rail: StructuredAskUserRail, arguments: dict, user_input=None):
    return await rail.resolve_interrupt(MagicMock(), _make_tool_call(arguments), user_input)


@pytest.mark.asyncio
async def test_template_call_interrupts_with_expanded_questions():
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    decision = await _resolve(rail, {"query": "请选择再改方向", "template_id": REVISE_TEMPLATE_ID})

    assert isinstance(decision, InterruptResult)
    assert decision.request.questions == _expand()

    # 走真实链路：中断处理器用原始 tool_call 包成 ToolCallInterruptRequest，
    # 展开后的题目经 request.questions 到达前端（interrupt_helpers 优先读它）。
    wrapped = ToolCallInterruptRequest.from_tool_call(
        request=decision.request,
        tool_call=_make_tool_call({"query": "请选择再改方向", "template_id": REVISE_TEMPLATE_ID}),
    )
    interaction = MagicMock()
    interaction.id = "req_ask"
    interaction.value = wrapped
    payload = convert_interactions_to_ask_user_question([interaction])
    assert payload is not None
    assert payload["source"] == "ask_user_interrupt"
    assert [q["question"] for q in payload["questions"]] == [q["question"] for q in _expand()]
    # _build_multi_questions 会给每题追加"其他"，这里只校验模板给出的前 4 个大类。
    assert [o["label"] for o in payload["questions"][0]["options"]][: len(CATEGORY_LABELS)] == list(
        CATEGORY_LABELS
    )


@pytest.mark.asyncio
async def test_template_call_uses_model_follow_up_options_when_given():
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    decision = await _resolve(
        rail,
        {
            "query": "请选择再改方向",
            "template_id": REVISE_TEMPLATE_ID,
            "follow_up_options": {"设计": [{"label": "换成深色"}, {"label": "图表重画"}]},
        },
    )

    assert isinstance(decision, InterruptResult)
    questions = decision.request.questions
    assert [o["label"] for o in questions[2]["options"]] == ["换成深色", "图表重画"]
    assert [o["label"] for o in questions[1]["options"]] == ["论点补充", "数据更新", "案例替换", "受众侧重"]


@pytest.mark.asyncio
async def test_template_call_answer_path_matches_handwritten_questions():
    """作答路径：模板调用与模型自己传 questions 得到完全相同的 tool_result。"""
    expanded = _expand()
    user_input = {
        "status": "answered",
        "answers": [
            {
                "question": expanded[0]["question"],
                "selected_options": ["内容", "设计"],
                "custom_input": None,
            }
        ],
    }
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)
    template_args = {"query": "请选择再改方向", "template_id": REVISE_TEMPLATE_ID}
    handwritten_args = {"query": "请选择再改方向", "questions": expanded}

    for return_json in (False, True):
        template_decision = await _resolve(rail, {**template_args, "return_json": return_json}, user_input)
        handwritten_decision = await _resolve(rail, {**handwritten_args, "return_json": return_json}, user_input)

        assert isinstance(template_decision, RejectResult)
        assert template_decision.tool_result == handwritten_decision.tool_result
        assert "内容" in template_decision.tool_result
        assert "设计" in template_decision.tool_result


@pytest.mark.asyncio
async def test_template_takes_precedence_over_handwritten_questions():
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)
    handwritten = [{"question": "手写题", "options": [{"label": "A"}, {"label": "B"}]}]

    decision = await _resolve(
        rail, {"query": "x", "template_id": REVISE_TEMPLATE_ID, "questions": handwritten}
    )

    assert isinstance(decision, InterruptResult)
    assert decision.request.questions == _expand()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template_id", ["Revise", "nope", 1, ["revise"], {"id": "revise"}, None, True]
)
async def test_unknown_or_non_string_template_id_is_rejected(template_id):
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    decision = await _resolve(rail, {"query": "x", "template_id": template_id})

    assert isinstance(decision, RejectResult)
    assert decision.tool_result == (
        f"[INVALID_ARGUMENT] template_id must be one of: revise; received {template_id!r}."
    )


@pytest.mark.asyncio
async def test_double_encoded_template_id_is_rejected():
    """多包一层 JSON 的 template_id（值为 '"revise"'）不能被当成合法 id。"""
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    decision = await _resolve(rail, {"query": "x", "template_id": json.dumps(REVISE_TEMPLATE_ID)})

    assert isinstance(decision, RejectResult)
    assert "template_id must be one of: revise" in decision.tool_result


@pytest.mark.asyncio
async def test_template_id_on_rail_without_templates_is_rejected():
    rail = StructuredAskUserRail(language="cn")

    decision = await _resolve(rail, {"query": "x", "template_id": REVISE_TEMPLATE_ID})

    assert isinstance(decision, RejectResult)
    assert decision.tool_result == (
        "[INVALID_ARGUMENT] template_id is not supported by this agent; pass `questions` instead."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("follow_up_options", "fragment"),
    [
        ("[]", "follow_up_options must be an object"),
        ('{"配色": [{"label": "a"}, {"label": "b"}]}', "unknown keys: '配色'"),
        ('{"内容": [{"label": "a"}]}', "follow_up_options.内容 must contain 2-4 items; received 1"),
        ('{"内容": [{"label": "a"}, {"description": "b"}]}', "follow_up_options.内容[1].label"),
        ({"内容": [{"label": {"nested": "x"}}, {"label": "b"}]}, "follow_up_options.内容[0].label"),
    ],
)
async def test_invalid_follow_up_options_are_rejected(follow_up_options, fragment):
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)

    decision = await _resolve(
        rail,
        {
            "query": "x",
            "template_id": REVISE_TEMPLATE_ID,
            "follow_up_options": follow_up_options,
        },
    )

    assert isinstance(decision, RejectResult)
    assert decision.tool_result.startswith("[INVALID_ARGUMENT] ")
    assert fragment in decision.tool_result


@pytest.mark.asyncio
async def test_valid_follow_up_options_as_json_string_are_accepted():
    rail = StructuredAskUserRail(language="cn", templates=ASK_USER_TEMPLATES)
    follow_up = json.dumps({"细节": [{"label": "统一称谓"}, {"label": "精简长句"}]}, ensure_ascii=False)

    decision = await _resolve(
        rail,
        {"query": "x", "template_id": REVISE_TEMPLATE_ID, "follow_up_options": follow_up},
    )

    assert isinstance(decision, InterruptResult)
    assert [o["label"] for o in decision.request.questions[4]["options"]] == ["统一称谓", "精简长句"]


@pytest.mark.asyncio
async def test_skill_turbo_rail_is_untouched_by_templates():
    from jiuwenswarm.server.runtime.skill_turbo.rails.ask_user_rail import (
        SkillTurboAskUserRail,
    )

    rail = SkillTurboAskUserRail(language="cn")

    assert rail.template_ids == ()
    assert "template_id" not in _registered_tool(rail).card.input_params["properties"]

    decision = await _resolve(rail, {"query": "x", "template_id": REVISE_TEMPLATE_ID})

    # SkillTurbo 重写了 resolve_interrupt、不经父类入口：与改动前一样正常中断，
    # 既不展开模板，也不报 [INVALID_ARGUMENT]。
    assert isinstance(decision, InterruptResult)
    assert decision.request.questions == []


# ---------------------------------------------------------------------------
# 适配器装配：deep / flash 传模板表，code 沿用自己的构建方法、不传
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("module_name", "adapter_class", "expected_template_ids"),
    [
        (
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep",
            "JiuWenSwarmDeepAdapter",
            (REVISE_TEMPLATE_ID,),
        ),
        (
            "jiuwenswarm.server.runtime.agent_adapter.interface_flash",
            "JiuwenSwarmFlashAdapter",
            (REVISE_TEMPLATE_ID,),
        ),
        (
            "jiuwenswarm.server.runtime.agent_adapter.interface_code",
            "JiuwenSwarmCodeAdapter",
            (),
        ),
    ],
)
def test_adapter_wires_templates_only_for_deep_and_flash(monkeypatch, module_name, adapter_class, expected_template_ids):
    adapter = object.__new__(getattr(importlib.import_module(module_name), adapter_class))
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")

    rail = adapter._build_structured_ask_user_rail()

    assert rail is not None
    assert rail.template_ids == expected_template_ids
