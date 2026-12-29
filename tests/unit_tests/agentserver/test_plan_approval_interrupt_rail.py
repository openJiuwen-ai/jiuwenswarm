# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""PlanApprovalInterruptRail reject feedback wrapping."""

from types import SimpleNamespace

import pytest
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, RejectResult

from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_CONTENT_METADATA_KEY,
    PLAN_EXECUTE_CTX_KEY,
    PLAN_LANGUAGE_METADATA_KEY,
    wrap_plan_revision_feedback,
)
from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
    PlanApprovalInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
)


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        extra={},
        session=None,
        request_force_finish=lambda _payload: None,
    )


def _tool_call() -> SimpleNamespace:
    return SimpleNamespace(name="exit_plan_mode", arguments="{}")


def test_wrap_plan_revision_feedback_keeps_user_text() -> None:
    wrapped = wrap_plan_revision_feedback("制作5页PPT", "cn")
    assert "尚未批准" in wrapped or "用户要求修订计划" in wrapped
    assert "exit_plan_mode" in wrapped
    assert "制作5页PPT" in wrapped


def test_wrap_plan_revision_feedback_keeps_braces_in_user_text() -> None:
    wrapped = wrap_plan_revision_feedback("改成 {name} 占位", "cn")
    assert "改成 {name} 占位" in wrapped
    assert "尚未批准" in wrapped or "用户要求修订计划" in wrapped


@pytest.mark.asyncio
async def test_revise_reject_wraps_feedback_injection() -> None:
    rail = PlanApprovalInterruptRail()
    ctx = _ctx()

    decision = await rail.resolve_interrupt(
        ctx,
        tool_call=_tool_call(),
        user_input={
            "approved": False,
            "auto_confirm": False,
            "plan_revise": True,
            "feedback": "制作5页PPT",
        },
    )

    assert isinstance(decision, RejectResult)
    text = str(decision.tool_result)
    assert "用户要求修订计划" in text
    assert "exit_plan_mode" in text
    assert "制作5页PPT" in text
    assert ctx.extra.get("_plan_rejected") is True


@pytest.mark.asyncio
async def test_skip_reject_does_not_wrap_revision_reminder() -> None:
    finished: list[object] = []
    ctx = SimpleNamespace(
        extra={},
        session=None,
        request_force_finish=lambda payload: finished.append(payload),
    )
    rail = PlanApprovalInterruptRail()

    decision = await rail.resolve_interrupt(
        ctx,
        tool_call=_tool_call(),
        user_input={
            "approved": False,
            "auto_confirm": False,
            "plan_skip": True,
            "feedback": "用户跳过了计划审批",
        },
    )

    assert isinstance(decision, RejectResult)
    assert "exit_plan_mode" not in str(decision.tool_result)
    assert ctx.extra.get("_plan_skipped") is True
    assert finished


@pytest.mark.asyncio
async def test_tui_reject_does_not_wrap_revision_reminder() -> None:
    rail = PlanApprovalInterruptRail()
    ctx = _ctx()

    decision = await rail.resolve_interrupt(
        ctx,
        tool_call=_tool_call(),
        user_input={
            "approved": False,
            "auto_confirm": False,
            "feedback": "用户拒绝",
        },
    )

    assert isinstance(decision, RejectResult)
    assert decision.tool_result == "用户拒绝"
    assert ctx.extra.get("_plan_rejected") is True


@pytest.mark.asyncio
async def test_plan_execute_approve_does_not_wrap_feedback() -> None:
    rail = PlanApprovalInterruptRail()
    ctx = _ctx()

    decision = await rail.resolve_interrupt(
        ctx,
        tool_call=_tool_call(),
        user_input={
            "approved": True,
            "auto_confirm": False,
            "plan_execute": True,
            "feedback": "",
        },
    )

    assert isinstance(decision, ApproveResult)
    assert ctx.extra.get(PLAN_EXECUTE_CTX_KEY) is True
    assert "_plan_rejected" not in ctx.extra


def _long_plan() -> str:
    body = "\n".join(f"- 步骤{i}：冒泡排序实现细节说明" for i in range(1, 200))
    return f"# 冒泡排序实现计划\n\n{body}\n\n## 修订\n- 新增5条测试用例"


@pytest.mark.asyncio
async def test_long_plan_keeps_full_body_in_interrupt_metadata() -> None:
    """修订后的长计划正文要完整下发，消息本身仍保留截断预览。"""
    plan = _long_plan()
    rail = PlanApprovalInterruptRail()
    rail._read_plan_content = lambda _ctx: plan
    rail._detect_language = lambda: "cn"

    decision = await rail.resolve_interrupt(
        _ctx(), tool_call=_tool_call(), user_input=None,
    )

    request = decision.request
    assert "(truncated)" in request.message
    assert request.metadata[PLAN_CONTENT_METADATA_KEY] == plan
    assert request.metadata[PLAN_LANGUAGE_METADATA_KEY] == "cn"


def test_plan_approval_question_uses_full_plan_body_instead_of_preview() -> None:
    """Web 的 plan_content 取完整正文；只有没有 metadata 的旧中断才回退到预览。"""
    plan = _long_plan()
    rail = PlanApprovalInterruptRail()
    message = rail._build_approval_message(plan, "cn")
    assert "(truncated)" in message

    with_metadata = ToolCallInterruptRequest(
        message=message,
        tool_name="exit_plan_mode",
        tool_call_id="call-plan-1",
        metadata={
            PLAN_CONTENT_METADATA_KEY: plan,
            PLAN_LANGUAGE_METADATA_KEY: "cn",
        },
    )
    payload = convert_interactions_to_ask_user_question(
        [{"id": "call-plan-1", "value": with_metadata}],
    )
    assert payload["plan_approval_kind"] == "plan_approval"
    assert payload["plan_content"] == plan.strip()
    assert "新增5条测试用例" in payload["plan_content"]

    legacy = ToolCallInterruptRequest(
        message=message,
        tool_name="exit_plan_mode",
        tool_call_id="call-plan-2",
    )
    legacy_payload = convert_interactions_to_ask_user_question(
        [{"id": "call-plan-2", "value": legacy}],
    )
    assert legacy_payload["plan_content"].endswith("… (truncated)")
