# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Rejected file writes are scoped to a single user turn across main adapters."""

from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.security.models import PermissionConfirmResponse
from test_flash_permission_actions import tool_context

from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped
from jiuwenswarm.common import config
from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import create_adapter


@pytest.fixture(
    params=[("agent", False), ("agent", True), ("code", False), ("code", True), ("flash", False)],
    ids=["agent", "agent-turbo", "code", "code-turbo", "flash"],
)
def rail(request, tmp_path, monkeypatch):
    mode, turbo = request.param
    adapter = create_adapter(sdk="harness", mode=mode)
    adapter._workspace_dir = tmp_path
    token = config_loader.setup_permissions_agent_base({
        "enabled": True, "schema": "tiered_policy",
        "defaults": {"*": "allow"}, "tools": {"write_file": "ask"},
    })
    try:
        adapter._agent_permissions_body = config_loader.get_effective_permissions_config()
    finally:
        config_loader.reset_permissions_agent_base(token)
    cfg = config.get_config()
    react = {**cfg.get("react", {}), "skill_turbo": {"enabled": turbo}}
    monkeypatch.setattr(config, "get_config", lambda: {**cfg, "react": react})
    instance = adapter._build_permission_rail_for_agent(config={})
    request.addfinalizer(lambda: instance.uninit(None))
    expected = "SkillTurboPermissionRail" if turbo else "SkillAuthorizationPermissionRail"
    assert type(instance).__name__ == ("FlashPermissionRail" if mode == "flash" else expected)
    instance._host.permission_scene_hook = None
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True])
async def test_native_write_approval_replay(rail, tmp_path, approved):
    from flash_sdk import sdk_tools
    from openjiuwen.core.foundation.llm import AssistantMessage
    from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
    from openjiuwen.core.session import InteractiveInput
    from openjiuwen.core.single_agent.interrupt.handler import ResumeContext, ToolInterruptHandler

    writes = []

    async def write(file_path: str, content: str):
        writes.append((file_path, content))
        return "written"

    tool = LocalFunction(card=ToolCard(
        id="write_file", name="write_file", description="Record attempted writes",
        input_params={"type": "object", "properties": {
            "file_path": {"type": "string"}, "content": {"type": "string"},
        }},
    ), func=write)

    def call(key, path):
        return tool_context("write_file", {"file_path": str(path), "content": "111"}, call_id=key).inputs.tool_call

    first = call("first", tmp_path.parent / "a.txt")
    session = tool_context("write_file", {}).session
    rail._host.request_permission_confirmation = None
    async with sdk_tools(rail, session, [tool]) as (manager, ctx):
        handler = ToolInterruptHandler(ctx.agent)
        results = await manager.execute(ctx, first, session)
        state, _ = handler.build_interrupt_state(results, [first], AssistantMessage(content=""), 0)
        assert state is not None and not writes
        answer = InteractiveInput()
        answer.update(first.id, {"approved": approved, "auto_confirm": False,
                                 "feedback": "" if approved else "请不要创建这个文件"})
        resumed = []

        async def replay(parent, calls, current, context):
            resumed.extend(await manager.execute(parent, calls, current))
            return resumed

        await handler.handle_resume(ResumeContext(state, answer, ctx, None, session, execute_tool_call=replay))
        if approved:
            assert writes == [(str(tmp_path.parent / "a.txt"), "111")]
            return
        assert not writes
        assert "请不要创建这个文件" in resumed[0][1].content
        assert "请勿重试" in resumed[0][1].content
        rail._host.request_permission_confirmation = AsyncMock(return_value=PermissionConfirmResponse(approved=True))
        await manager.execute(ctx, call("copy", tmp_path / "a.txt"), session)
        assert not writes
        await manager.execute(ctx, call("other", tmp_path / "b.txt"), session)
        assert writes == [(str(tmp_path / "b.txt"), "111")]


@pytest.mark.asyncio
async def test_rejected_resume_blocks_otherwise_allowed_copy(rail, tmp_path):
    from openjiuwen.core.session import InteractiveInput
    from openjiuwen.harness.rails.interrupt.interrupt_base import RESUME_USER_INPUT_KEY

    confirm = AsyncMock(return_value=PermissionConfirmResponse(approved=True))
    rail._host.request_permission_confirmation = confirm
    first = tool_context("write_file", {"file_path": str(tmp_path.parent / "a.txt"), "content": "111"})
    answer = InteractiveInput()
    answer.update(first.inputs.tool_call.id, {
        "approved": False, "auto_confirm": False, "feedback": "[PERMISSION_REJECTED] 用户拒绝",
    })
    first.extra[RESUME_USER_INPUT_KEY] = answer
    await rail.before_tool_call(first)
    assert was_skipped(first)
    retry = tool_context("write_file", {"file_path": str(tmp_path / "a.txt"), "content": "111"}, call_id="retry")
    retry.session = first.session
    await rail.before_tool_call(retry)
    assert was_skipped(retry)
    confirm.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_write_cannot_retry_in_workspace(rail, tmp_path):
    from openjiuwen.core.session import InteractiveInput
    from openjiuwen.core.single_agent.rail.base import InvokeInputs, ModelCallInputs

    reject = PermissionConfirmResponse(approved=False, feedback="请不要写到这里")
    allow = PermissionConfirmResponse(approved=True)
    confirm = AsyncMock(side_effect=[reject, reject, allow, allow, allow, allow])
    rail._host.request_permission_confirmation = confirm
    session = tool_context("write_file", {}).session

    async def write(name, content="111", current=session):
        args = {"file_path": str(tmp_path / name), "content": content}
        ctx = tool_context("write_file", args, call_id=f"{name}-{content}")
        ctx.session = current
        await rail.before_tool_call(ctx)
        return ctx

    first = await write("first.txt")
    assert was_skipped(first)
    assert "请不要写到这里" in first.inputs.tool_msg.content
    assert "目录" in first.inputs.tool_msg.content
    model = tool_context("write_file", {})
    model.session = session
    model.inputs = ModelCallInputs(tools=["write_file", "shell"])
    await rail.before_model_call(model)
    assert model.inputs.tools == ["write_file", "shell"]
    model.inputs = InvokeInputs(query=InteractiveInput())
    await rail.before_invoke(model)
    assert was_skipped(await write("second.txt", "222"))
    assert was_skipped(await write("sub/../first.txt", "changed"))
    assert was_skipped(await write("sub/first.txt"))
    assert was_skipped(await write("sub/second.txt", "222"))
    assert confirm.await_count == 2

    # A blocked retry must not register a new path or new content as rejected.
    assert not was_skipped(await write("sub/first.txt", "changed"))
    assert not was_skipped(await write("other.txt"))
    other = tool_context("write_file", {}, session_id="other")
    assert not was_skipped(await write("first.txt", current=other.session))
    for name in ("shell", "read_file"):
        independent = tool_context(name, {"file_path": str(tmp_path / "first.txt")})
        independent.session = session
        await rail.before_tool_call(independent)
        assert not was_skipped(independent)
    assert confirm.await_count == 5

    model.inputs = InvokeInputs(query="请重新写入")
    await rail.before_invoke(model)
    assert not was_skipped(await write("first.txt"))
    assert confirm.await_count == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("system_denial, feedback", [
    (False, "[PERMISSION_DENIED] 用户输入的理由"),
    (True, "[PERMISSION_REJECTED] Permission request was cancelled."),
    (True, "审批超时"),
    (True, "宿主返回错误"),
])
async def test_write_rejection_depends_on_source_not_feedback(rail, tmp_path, system_denial, feedback):
    confirm = AsyncMock(side_effect=[
        PermissionConfirmResponse(approved=False, feedback=feedback, system_denial=system_denial),
        PermissionConfirmResponse(approved=True),
    ])
    rail._host.request_permission_confirmation = confirm
    first = tool_context("write_file", {"file_path": str(tmp_path / "a.txt"), "content": "111"})
    await rail.before_tool_call(first)
    assert was_skipped(first)
    assert feedback in first.inputs.tool_msg.content
    assert ("请勿重试" in first.inputs.tool_msg.content) == (not system_denial)
    copy = tool_context("write_file", {"file_path": str(tmp_path / "sub/a.txt"), "content": "111"}, call_id="copy")
    copy.session = first.session
    await rail.before_tool_call(copy)
    assert was_skipped(copy) == (not system_denial)
    assert confirm.await_count == (2 if system_denial else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, expected_system_denial", [
    ({"result": {"outcome": {"outcome": "selected", "optionId": "reject-once"}}}, False),
    ({"result": {"outcome": {"outcome": "cancelled"}}}, True),
    ({"error": {"message": "approval unavailable"}}, True),
])
async def test_acp_distinguishes_rejection_from_cancel_and_error(rail, monkeypatch, outcome, expected_system_denial):
    from types import SimpleNamespace
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
    from jiuwenswarm.agents.harness.common.tools import acp_output_tools

    manager = SimpleNamespace(send_jsonrpc_request=AsyncMock(return_value=outcome))
    monkeypatch.setattr(acp_output_tools, "get_acp_output_manager", lambda: manager)
    ctx = tool_context("write_file", {"file_path": "a.txt", "content": "111"})
    req = SimpleNamespace(ctx=ctx, tool_call=ctx.inputs.tool_call, result=SimpleNamespace(reason="ask"))
    token = TOOL_PERMISSION_CHANNEL_ID.set("acp")
    try:
        response = await rail._host.request_permission_confirmation(req)
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)
    assert not response.approved
    assert response.system_denial is expected_system_denial


@pytest.mark.asyncio
async def test_system_denial_on_resume_does_not_record_write(rail, tmp_path):
    from openjiuwen.core.session import InteractiveInput
    from openjiuwen.harness.rails.interrupt.interrupt_base import RESUME_USER_INPUT_KEY

    confirm = AsyncMock(return_value=PermissionConfirmResponse(approved=True))
    rail._host.request_permission_confirmation = confirm
    args = {"file_path": str(tmp_path / "a.txt"), "content": "111"}
    first = tool_context("write_file", args)
    answer = InteractiveInput()
    answer.update(first.inputs.tool_call.id, {
        "approved": False, "system_denial": True, "feedback": "[PERMISSION_REJECTED] 未知选项",
    })
    first.extra[RESUME_USER_INPUT_KEY] = answer
    await rail.before_tool_call(first)
    assert was_skipped(first)
    assert "请勿重试" not in first.inputs.tool_msg.content
    retry = tool_context("write_file", args, call_id="retry")
    retry.session = first.session
    await rail.before_tool_call(retry)
    assert not was_skipped(retry)
    confirm.assert_awaited_once()


@pytest.mark.asyncio
async def test_rejected_windows_write_blocks_workspace_copy(rail):
    rail._host.resolve_workspace_dir = lambda: "D:/OfficeAce/workspace"
    confirm = AsyncMock(return_value=PermissionConfirmResponse(approved=False))
    rail._host.request_permission_confirmation = confirm
    first = tool_context("write_file", {"file_path": "D:/测试04.txt", "content": "111"})
    await rail.before_tool_call(first)
    assert was_skipped(first)
    confirm.return_value = PermissionConfirmResponse(approved=True)
    for path, content in [(r"d:\测试04.TXT", "222"), ("测试04.txt", "111")]:
        retry = tool_context("write_file", {"file_path": path, "content": content}, call_id=path)
        retry.session = first.session
        await rail.before_tool_call(retry)
        assert was_skipped(retry)
    assert confirm.await_count == 1
