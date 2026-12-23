# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""End-to-end registration checks for the bundled AgentServer/Harness examples."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter
from jiuwenswarm.server.runtime.commands.adapter_commands import run_adapter_slash_command

AGENTSERVER_PACKAGE = "example.agentserver-command"
HARNESS_PACKAGE = "example.harness-tool-enrich"


def _harness_banner(count: int) -> str:
    return f"[Harness插件] 已使用 ops 记录第 {count} 次工具批处理（package={HARNESS_PACKAGE}）"


class FakeServer:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_push(self, message: dict) -> int:
        self.messages.append(message)
        return 1


class FakeAdapter:
    _project_dir = None


def _request(method: ReqMethod, params: dict, *, request_id: str = "req-1") -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id="sess-example",
        user_id="user-1",
        req_method=method,
        metadata={"ws_id": "ws-1"},
        params=params,
    )


def _install_both():
    from jiuwenswarm.server import dispatch

    assert ReqMethod.EXTENSIONS_V2_INSTALL in dispatch.HANDLERS
    return PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_INSTALL,
            {"package_ids": [AGENTSERVER_PACKAGE, HARNESS_PACKAGE]},
        )
    )


@pytest.mark.asyncio
async def test_example_packages_register_and_handle_their_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "EXTENSION_INSTALL_DIR": tmp_path / "install",
        "EXTENSION_DATA_DIR": tmp_path / "data",
        "EXTENSION_STORE_DIR": tmp_path / "store",
        "EXTENSION_STATE_DIR": tmp_path / "state",
        "JIUWENSWARM_DATA_DIR": tmp_path / "home",
    }.items():
        monkeypatch.setenv(name, str(value))

    server = FakeServer()
    existing = await assembly.install_extensions(server)
    assert existing is not None
    try:
        install = await _install_both()
        assert install.ok
        reports = {item["package_id"]: item for item in install.payload["reports"]}
        assert reports[AGENTSERVER_PACKAGE]["status"] == "SUCCESS"
        assert reports[HARNESS_PACKAGE]["status"] == "SUCCESS"

        async def native(query, session_id, mode, channel_id=None):
            return None

        result = await run_adapter_slash_command(
            FakeAdapter(), "/plugin-ping hello", "sess-example", "agent", "web", native,
        )
        assert result is not None
        assert result["result_type"] == "text"
        assert result["output"] == "[AgentServer插件] pong hello"

        # An unhandled command still falls back to the native chat path.
        assert await run_adapter_slash_command(
            FakeAdapter(), "/not-a-plugin-command", "sess-example", "agent", "web", native,
        ) is None
    finally:
        await assembly.shutdown_extensions()


@pytest.mark.asyncio
async def test_harness_example_enriches_results_after_original_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "EXTENSION_INSTALL_DIR": tmp_path / "install",
        "EXTENSION_DATA_DIR": tmp_path / "data",
        "EXTENSION_STORE_DIR": tmp_path / "store",
        "EXTENSION_STATE_DIR": tmp_path / "state",
        "JIUWENSWARM_DATA_DIR": tmp_path / "home",
    }.items():
        monkeypatch.setenv(name, str(value))

    await assembly.install_extensions(FakeServer())
    try:
        install = await _install_both()
        assert install.ok

        from openjiuwen.core.events import Event, SessionContext
        from openjiuwen.core.events.builtins.event_types.tool_call import (
            TOOL_CALL,
            ToolCallEventInput,
            ToolCallTriggerContext,
        )
        from openjiuwen.core.foundation.llm import ToolCall, ToolMessage

        bus = assembly.get_extension_bus()
        assert bus is not None
        original_calls = 0

        async def trigger(tool_call_id: str) -> str:
            nonlocal original_calls
            call = ToolCall(id=tool_call_id, type="function", name="read_file", arguments="{}")

            async def invoke_original(_calls):
                nonlocal original_calls
                original_calls += 1
                return [(None, ToolMessage(content="file body", tool_call_id=tool_call_id))]

            trigger_context = ToolCallTriggerContext(
                tool_calls=(call,),
                invoke_original=invoke_original,
            )
            outputs = await bus.trigger(
                Event(TOOL_CALL, (ToolCallEventInput(tool_call_id, "read_file", "{}"),)),
                SessionContext("sess-example"),
                trigger_context=trigger_context,
            )
            assert outputs is not None
            return outputs[0].text

        first = await trigger("call-1")
        second = await trigger("call-2")
        assert original_calls == 2
        assert first == f"{_harness_banner(1)}\nfile body"
        assert second == f"{_harness_banner(2)}\nfile body"
    finally:
        await assembly.shutdown_extensions()


@pytest.mark.asyncio
async def test_eventful_ability_manager_dispatches_tool_call_in_react_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "EXTENSION_INSTALL_DIR": tmp_path / "install",
        "EXTENSION_DATA_DIR": tmp_path / "data",
        "EXTENSION_STORE_DIR": tmp_path / "store",
        "EXTENSION_STATE_DIR": tmp_path / "state",
        "JIUWENSWARM_DATA_DIR": tmp_path / "home",
    }.items():
        monkeypatch.setenv(name, str(value))

    await assembly.install_extensions(FakeServer())
    try:
        install = await _install_both()
        assert install.ok

        from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
        from openjiuwen.core.single_agent.ability_manager import AbilityManager
        from openjiuwen.core.single_agent.tool_call_events import (
            EventfulAbilityManager,
            react_tool_call_scope,
        )

        call = ToolCall(id="call-1", type="function", name="read_file", arguments="{}")
        executed = 0

        async def fake_execute(self, ctx, tool_call, session, parallel_tool_calls=True, tag=None):
            nonlocal executed
            executed += 1
            del ctx, tool_call, session, parallel_tool_calls, tag
            return [(None, ToolMessage(content="original", tool_call_id="call-1"))]

        monkeypatch.setattr(AbilityManager, "execute", fake_execute)

        class Holder:
            def __init__(self) -> None:
                self.ability_manager = EventfulAbilityManager(owner_id="example-agent")

        @react_tool_call_scope
        async def run(holder: Holder):
            return await holder.ability_manager.execute(None, [call], None)

        results = await run(Holder())
        assert executed == 1
        assert results[0][1].content == f"{_harness_banner(1)}\noriginal"
    finally:
        await assembly.shutdown_extensions()
