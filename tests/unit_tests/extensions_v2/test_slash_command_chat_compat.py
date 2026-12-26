# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise 0.2.8-compatible chat fallback through real message consumers."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from tests.unit_tests.agentserver.test_evolve_command_edges import (
    _adapter_ready_for_followup_execution,
    _capture_agent_run_close,
    _install_interaction_followup_agent,
)
from .test_server_run_command import _policy, host
from .management.support import archive_package, write_package


@pytest.fixture
async def command_zip(host):
    receipt = host.tmp / "command-calls.jsonl"
    source = '''import json
from pathlib import Path
from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult

class Commands:
    def register(self, registrar):
        for name in ("ext_ping", "ext-status", "ext_silent"):
            registrar.register_event_handler("server.run_command", self.handle, {"command": name})

    async def handle(self, event, ops, next_handler):
        value = event.event_input
        call = {"command": value.command, "args": value.args,
                "session_id": ops.session_context.session_id, "module": __file__}
        with Path(RECEIPT).open("a", encoding="utf-8") as output:
            output.write(json.dumps(call, ensure_ascii=False) + "\\n")
        text = None if value.command == "ext_silent" else "extension:" + value.command + ":" + value.args
        return ServerRunCommandResult(text=text)

def create_extension():
    return Commands()
'''.replace("RECEIPT", repr(str(receipt)))
    root = write_package(host.tmp / "zip-source", package_id="slash.compat.commands", module_source=source)
    report = (await host.instance.manager.install([archive_package(root)]))[0]
    assert report.status == "SUCCESS", report
    return receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("query,channel", [
    ("/version-daily-test-progress", "web"),
    ("/version-daily-test-progress", "__cron__"),
    ("/version-daily-test-progress 总结下今日测试进度", "web"),
    ("/version-daily-test-progress 总结下今日测试进度", "__cron__"),
    (" \n/VERSION-daily-test-progress\t参数\n正文  ", "__cron__"),
    ("/version-daily-test-progress 总结下今日测试进度", "process_cli"),
    ("/plan 你好", "__cron__"),
    ("/fork custom title", "__cron__"),
    ("/plan 你好", "web"),
    ("/fork custom title", "web"),
    ("/plan", "web"),
    ("/plan", "__cron__"),
    ("/fork", "web"),
    ("/fork", "__cron__"),
    ("/compact", "web"),
    ("/compact", "__cron__"),
    ("/compact 示例正文", "web"),
    ("/compact 示例正文", "__cron__"),
    ("/goal", "web"),
    ("/goal", "__cron__"),
    ("/goal set 示例目标", "web"),
    ("/goal set 示例目标", "__cron__"),
    ("/persist", "web"),
    ("/persist", "__cron__"),
    ("/persist 示例任务", "web"),
    ("/persist 示例任务", "__cron__"),
])
@pytest.mark.parametrize("stream", [False, True])
async def test_slash_text_preserves_original_query_and_returns_agent_reply(host, monkeypatch, query, channel, stream):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    _capture_agent_run_close(monkeypatch)
    seen_inputs = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "ordinary chat reply"}),
        seen_inputs=seen_inputs,
    )
    request = AgentRequest(
        request_id="slash-compat-message", channel_id=channel, session_id="slash-compat",
        params={"query": query, "mode": "agent.work.normal"}, is_stream=stream,
    )
    if stream:
        chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {"query": query})]
        assert any(chunk.payload == {"event_type": "chat.delta", "content": "ordinary chat reply"} for chunk in chunks)
        assert chunks[-1].is_complete
        assert not any(
            isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.error"
            for chunk in chunks
        )
    else:
        response = await adapter.process_message_impl(request, {"query": query})
        assert response.ok
        assert response.payload == {"content": "ordinary chat reply"}
    assert len(seen_inputs) == 1
    assert seen_inputs[0]["query"] == query
    assert seen_inputs[0]["run"]["kind"] == "normal"
    assert "plan_entry_source" not in seen_inputs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("channel", ["web", "__cron__"])
async def test_extension_claimed_text_does_not_start_an_agent_turn(host, monkeypatch, stream, channel):
    await _policy(host, 'return ServerRunCommandResult(text="blocked by command policy")',
                  pattern={"command": "version-daily-test-progress"})
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    _capture_agent_run_close(monkeypatch)
    seen_inputs = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "unexpected reply"}),
        seen_inputs=seen_inputs,
    )
    query = "/version-daily-test-progress 总结下今日测试进度"
    request = AgentRequest(
        request_id="slash-policy-message", channel_id=channel, session_id="slash-policy",
        params={"query": query, "mode": "agent.work.normal"}, is_stream=stream,
    )
    if stream:
        chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {"query": query})]
        assert any(
            isinstance(chunk.payload, dict) and chunk.payload.get("content") == "blocked by command policy"
            for chunk in chunks
        )
        assert chunks[-1].is_complete
    else:
        response = await adapter.process_message_impl(request, {"query": query})
        assert response.ok
        assert response.payload["content"] == "blocked by command policy"
    assert not seen_inputs


@pytest.mark.asyncio
@pytest.mark.parametrize("query,command,args", [
    ("/ext_ping", "ext_ping", ""),
    ("/ext_ping 你好", "ext_ping", "你好"),
    (" \n/EXT_PING\t第一行\n第二行  ", "ext_ping", "第一行\n第二行  "),
    ("/ext-status demo", "ext-status", "demo"),
    ("/ext_silent", "ext_silent", ""),
])
@pytest.mark.parametrize("channel", ["web", "__cron__", "process_cli"])
@pytest.mark.parametrize("stream", [False, True])
async def test_installed_zip_commands_execute_once_without_agent_fallback(
    host, command_zip, monkeypatch, query, command, args, channel, stream,
):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    _capture_agent_run_close(monkeypatch)
    seen_inputs = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "unexpected model turn"}),
        seen_inputs=seen_inputs,
    )
    request = AgentRequest(
        request_id="zip-command-message", channel_id=channel, session_id="zip-command-session",
        params={"query": query, "mode": "agent.work.normal"}, is_stream=stream,
    )
    expected = {
        "content": "" if command == "ext_silent" else "extension:" + command + ":" + args,
        "source": "extension", "slash_command": command, "display_level": "info",
    }
    if stream:
        chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {"query": query})]
        assert len(chunks) == 1
        assert chunks[0].payload == {"event_type": "chat.final", **expected}
        assert chunks[0].is_complete
    else:
        response = await adapter.process_message_impl(request, {"query": query})
        assert response.ok
        assert response.payload == expected
    assert not seen_inputs
    calls = [json.loads(line) for line in command_zip.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1
    assert {key: calls[0][key] for key in ("command", "args", "session_id")} == {
        "command": command, "args": args, "session_id": "zip-command-session",
    }
    assert Path(calls[0]["module"]).resolve().is_relative_to((host.tmp / "installed").resolve())


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_zip_unmatched_and_uninstalled_commands_keep_original_chat_fallback(host, command_zip, monkeypatch, stream):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    _capture_agent_run_close(monkeypatch)
    seen_inputs = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "ordinary chat reply"}),
        seen_inputs=seen_inputs,
    )
    query = "/ext_ping 原任务"
    handled = await adapter._handle_slash_command(query, "zip-lifecycle", "agent.work.normal", "__cron__")
    assert handled["output"] == "extension:ext_ping:原任务"
    queries = ["/not_in_extension 普通任务", query]
    for index, current in enumerate(queries):
        if index == 1:
            assert (await host.instance.manager.uninstall("slash.compat.commands")).status == "SUCCESS"
        request = AgentRequest(
            request_id="zip-lifecycle-" + str(index), channel_id="__cron__", session_id="zip-lifecycle",
            params={"query": current, "mode": "agent.work.normal"}, is_stream=stream,
        )
        if stream:
            chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {"query": current})]
            assert any(chunk.payload == {"event_type": "chat.delta", "content": "ordinary chat reply"} for chunk in chunks)
            assert chunks[-1].is_complete
        else:
            response = await adapter.process_message_impl(request, {"query": current})
            assert response.ok and response.payload == {"content": "ordinary chat reply"}
    assert [item["query"] for item in seen_inputs] == queries
    assert len(command_zip.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "__cron__"])
@pytest.mark.parametrize("query", [
    "/evolve", "/evolve absent",
    "/evolve_list", "/evolve_list absent",
    "/evolve_simplify", "/evolve_simplify absent",
    "/evolve_rebuild", "/evolve_rebuild absent",
    "/evolve_rollback", "/evolve_rollback absent",
])
async def test_installed_zip_leaves_known_native_commands_unchanged(host, command_zip, query, channel):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()
    expected = await adapter._handle_native_slash_command(query, "zip-native", "agent.work.normal", channel)
    assert isinstance(expected, dict)
    assert await adapter._handle_slash_command(query, "zip-native", "agent.work.normal", channel) == expected
    assert not command_zip.exists()
