from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentCallbackEvent,
    ToolCallInputs,
)
from openjiuwen.core.sys_operation import OperationMode

from jiuwenswarm.agents.harness.common.rails.cron_storage_rail import CronStorageRail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cron", "mode", "options", "tool_name", "blocked"),
    [
        (False, OperationMode.LOCAL, {}, "bash", False),
        (True, OperationMode.LOCAL, {}, "bash", False),
        (True, OperationMode.LOCAL, {}, "write_file", False),
        (True, OperationMode.LOCAL, {}, "edit_file", False),
        (True, OperationMode.LOCAL, {}, "create_terminal", False),
        (True, OperationMode.LOCAL, {}, "apply_patch", False),
        (True, OperationMode.LOCAL, {}, "read_file", False),
        (True, OperationMode.SANDBOX, {}, "bash", False),
        (True, OperationMode.SANDBOX, {"policy": {}}, "bash", True),
        (True, OperationMode.SANDBOX, {"fallback_on_failure": True}, "bash", True),
        (True, OperationMode.SANDBOX, {"excluded_commands": ["some-command"]}, "bash", True),
        (True, OperationMode.SANDBOX, {}, "create_terminal", True),
        (True, OperationMode.SANDBOX, {}, "write_file", False),
        (True, OperationMode.SANDBOX, {"policy": {}}, "write_file", True),
        (True, OperationMode.SANDBOX, {}, "edit_file", False),
        (True, OperationMode.SANDBOX, {}, "write_memory", False),
        (True, OperationMode.SANDBOX, {"policy": {}}, "write_memory", False),
        (True, OperationMode.SANDBOX, {}, "WRITE_MEMORY", False),
        (True, OperationMode.SANDBOX, {}, "edit_memory", False),
        (True, OperationMode.SANDBOX, {}, "write", True),
        (True, OperationMode.SANDBOX, {}, "write_text_file", True),
        (True, OperationMode.SANDBOX, {}, "write_memory_extra", True),
        (True, OperationMode.SANDBOX, {}, "search_replace", True),
        (True, OperationMode.SANDBOX, {}, "apply_patch", True),
    ],
)
async def test_cron_storage_tool_gate(cron, mode, options, tool_name, blocked):
    from agent_gateway.common.paths import get_gateway_cron_dir

    directory = str(get_gateway_cron_dir().resolve())
    policy = {"filesystem_policy": {"bind_mounts": [
        {"host_path": directory, "sandbox_path": directory, "mode": "ro"},
    ]}}
    launcher = SimpleNamespace(sandbox_type="jiuwenbox", extra_params={"policy": policy, **options})
    card = SimpleNamespace(
        mode=mode, gateway_config=SimpleNamespace(launcher_config=launcher),
    )
    rail = CronStorageRail(lambda: cron, lambda: card)
    call = ToolCall(id="call-1", name=tool_name, type="function", arguments="{}")
    ctx = AgentCallbackContext(agent=None, inputs=ToolCallInputs(tool_call=call, tool_name=tool_name))

    await rail.before_tool_call(ctx)

    assert bool(ctx.extra.get("_skip_tool")) is blocked


@pytest.mark.asyncio
async def test_cron_storage_rail_reuses_persisted_identity_for_each_turn(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.session import session_metadata

    load_metadata = Mock(side_effect=[{}, {"cron_id": "job-1"}])
    monkeypatch.setattr(session_metadata, "get_session_metadata", load_metadata)
    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("web-session")
    rail = adapter._build_cron_storage_rail()
    call = ToolCall(id="call-1", name="bash", type="function", arguments="{}")

    for blocked in (False, True):
        tokens = adapter._bind_runtime_cron_context(
            channel_id="web", session_id="web-session", metadata=None, request_id=None, mode="agent",
        )
        try:
            for _ in range(2):
                ctx = AgentCallbackContext(
                    agent=adapter,
                    inputs=ToolCallInputs(tool_call=call, tool_name=call.name),
                )
                await rail.before_tool_call(ctx)
                assert bool(ctx.extra.get("_skip_tool")) is blocked
        finally:
            adapter._reset_runtime_cron_context(tokens)

    assert load_metadata.call_count == 2


def test_gateway_cron_directory_is_readonly_under_writable_project(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder

    data_root = tmp_path / "data"
    project = tmp_path
    monkeypatch.setattr("agent_gateway.common.paths.get_user_workspace_dir", lambda: data_root)
    policy, _ = sysop_builder.build_filesystem_policy({}, project_dir=project)
    protected = str((data_root / "gateway" / "cron").resolve())

    fs_policy = policy["filesystem_policy"]
    assert {"host_path": protected, "sandbox_path": protected, "mode": "ro"} in fs_policy[
        "bind_mounts"
    ]
    assert protected in fs_policy["read_only"]
    with pytest.raises(ValueError, match="Gateway cron"):
        sysop_builder.build_filesystem_policy({"allow": [protected]}, project_dir=project)


@pytest.mark.asyncio
async def test_agent_core_dispatch_skips_host_tool_for_cron():
    rail = CronStorageRail(lambda: True, lambda: None)

    async def execute(event, ctx):
        if event == AgentCallbackEvent.BEFORE_TOOL_CALL:
            await rail.before_tool_call(ctx)

    agent = SimpleNamespace(agent_callback_manager=SimpleNamespace(execute=execute))
    manager = AbilityManager(owner_id="cron-storage-test")
    host_tool = AsyncMock()
    card = ToolCard(id="cron-storage-test-tool", name="bash", description="In-memory tool")
    manager.add_ability(card, LocalFunction(card=card, func=host_tool))
    call = ToolCall(id="call-1", name="bash", type="function", arguments="{}")
    ctx = AgentCallbackContext(agent=agent)

    [(result, message)] = await manager.execute(ctx, call, session=None, parallel_tool_calls=False)

    host_tool.assert_not_called()
    assert result["success"] is False
    assert isinstance(message, ToolMessage)
    assert message.tool_call_id == call.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "blocked"),
    [("write_memory", False), ("write", True), ("write_text_file", True), ("write_file", True)],
)
async def test_cron_memory_write_is_not_external_without_sys_operation_card(tool_name, blocked):
    rail = CronStorageRail(lambda: True, lambda: None)
    call = ToolCall(id="call-1", name=tool_name, type="function", arguments="{}")
    ctx = AgentCallbackContext(agent=None, inputs=ToolCallInputs(tool_call=call, tool_name=tool_name))

    await rail.before_tool_call(ctx)

    assert bool(ctx.extra.get("_skip_tool")) is blocked
