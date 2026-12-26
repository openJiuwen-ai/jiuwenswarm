# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from contextlib import aclosing
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.chat_params import CHAT_PARAMS_RUN_KEY, read_chat_params
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.chat_params import ChatParamsResult
from jiuwenswarm.runtime.hooks import ExtensionRequestHooks
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.server.runtime.agent_adapter import interface
from jiuwenswarm.server.runtime.commands.adapter_commands import run_adapter_slash_command
from tests.unit_tests.extensions_v2.management.support import write_package
from tests.unit_tests.runtime.test_runtime_service import FakeAgentManager, FakePlanController


@pytest.fixture
async def host(tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    for name, directory in (("resolve_install_dir", "installed"), ("resolve_store_dir", "store"),
                            ("resolve_state_dir", "state"), ("resolve_install_report_path", "report.json")):
        monkeypatch.setattr(assembly, name, lambda directory=directory: tmp_path / directory)
    instance = await assembly.install_extensions()
    assert instance is not None
    source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/chat_params"
    archive = tmp_path / "chat-params.zip"
    with ZipFile(archive, "w") as output:
        for path in source.iterdir():
            if path.is_file():
                output.write(path, path.name)
    result = await instance.manager.install([archive])
    assert result[0].status == "SUCCESS"
    monkeypatch.setattr(interface, "get_config", lambda: {"preferred_language": "en"})
    monkeypatch.setattr(interface, "get_memory_mode", lambda config: "disabled")
    monkeypatch.setattr(ExtensionRequestHooks, "before_chat", AsyncMock())
    try:
        yield instance
    finally:
        await assembly.shutdown_extensions()


class ModelInputProbe:
    """Use the real Adapter renderer; stop before an external model call."""

    def __init__(self):
        self.observed = {}
        self.live_requests = []

    async def execute_message(self, request):
        inputs, _, _ = await interface.JiuWenSwarm().build_inputs_async(request)
        self.live_requests.append(request)
        self.observed[request.request_id] = inputs
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            payload={"event_type": "chat.final", "content": "probe complete"},
        )

    async def process_message_stream(self, request):
        response = await self.execute_message(request)
        yield AgentResponseChunk(
            request_id=request.request_id, channel_id=request.channel_id,
            payload=response.payload, is_complete=True,
        )


def runtime():
    manager = FakeAgentManager()
    probe = ModelInputProbe()
    manager.agent = probe
    instance = AgentRuntime(agent_manager=manager, initializer=AsyncMock(), plan_controller=FakePlanController())
    instance._restore_chat_send_equipment = AsyncMock()
    return instance, probe


def request(request_id="report-a", session="session-a", custom=None):
    params = {"query": "Generate this week's report", "mode": "agent", "work_mode": "work"}
    if custom is not None:
        params["extension_params"] = custom
    return AgentRequest(request_id=request_id, channel_id="web", session_id=session,
                        req_method=ReqMethod.CHAT_SEND, params=params)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("legacy_hook", [False, True])
async def test_installed_zip_public_runtime_to_real_adapter(host, streaming, legacy_hook, caplog):
    instance, probe = runtime()
    value = request(custom={"example.report": {"max_items": 3, "include_summary": False}})
    if streaming:
        events = [event async for event in instance.stream(value, trigger_hook=legacy_hook)]
    else:
        events = await instance.invoke(value, trigger_hook=legacy_hook)
    assert events[-1].event_type == "chat.final"
    inputs = probe.observed["report-a"]
    assert inputs["run"]["context"]["extra"][CHAT_PARAMS_RUN_KEY] == {"example.report": {
        "max_items": 3, "style": "brief", "include_summary": False,
    }}
    assert "at most 3 items" in inputs["query"]
    assert "Do not add a summary" in inputs["query"]
    assert read_chat_params(probe.live_requests[0]) == {}
    assert sum("CHAT_PARAMS_READY" in record.message for record in caplog.records) == 1


@pytest.mark.parametrize("streaming", [False, True])
async def test_rejected_request_does_not_reach_adapter_or_model(host, streaming):
    instance, probe = runtime()
    value = request(custom={"example.report": {"max_items": 0}})
    if streaming:
        events = [event async for event in instance.stream(value, trigger_hook=False)]
    else:
        events = await instance.invoke(value, trigger_hook=False)
    assert not probe.observed
    assert events[-1].event_type == "chat.error"
    assert events[-1].payload["code"] == "CHAT_PARAMS_DENIED"
    assert events[-1].payload["detail_key"] == "chatParams.denied"
    assert events[-1].payload["detail_params"] == {"reason": "EXAMPLE_REPORT_INVALID_COUNT"}


async def test_default_next_turn_and_concurrent_sessions_use_their_own_final_params(host):
    instance, probe = runtime()
    await instance.invoke(request(custom={"example.report": {"max_items": 2}}), trigger_hook=False)
    await asyncio.gather(
        instance.invoke(request("report-a2"), trigger_hook=False),
        instance.invoke(request("report-b", "session-b", {"example.report": {"max_items": 7}}),
                        trigger_hook=False),
    )
    assert "at most 2 items" in probe.observed["report-a"]["query"]
    assert "at most 5 items" in probe.observed["report-a2"]["query"]
    assert "at most 7 items" in probe.observed["report-b"]["query"]


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("remaining", [
    {"include_summary": False},
    {"style": "detailed"},
])
async def test_example_uses_defaults_for_fields_removed_after_next(host, monkeypatch, language, remaining):
    async def remove_fields(event, ops, next_handler):
        await next_handler(event)
        return ChatParamsResult({"example.report": remaining})

    host.bus.register_event_handler("chat.params", remove_fields, {}, HandlerLevel.USER)
    monkeypatch.setattr(interface, "get_config", lambda: {"preferred_language": language})
    instance, probe = runtime()
    value = request(custom={"example.report": {"style": "brief", "max_items": 3}})
    value.params["query"] = "生成本周周报" if language == "zh" else "Generate this week's report"
    events = await instance.invoke(value, trigger_hook=False)
    assert events[-1].event_type == "chat.final"
    inputs = probe.observed["report-a"]
    assert inputs["run"]["context"]["extra"][CHAT_PARAMS_RUN_KEY] == {"example.report": remaining}
    if language == "zh":
        assert "最多 5 项" in inputs["query"]
        assert ("详细风格" if "style" in remaining else "简短风格") in inputs["query"]
        assert ("包含总结。" if "style" in remaining else "不附加总结。") in inputs["query"]
    else:
        assert "at most 5 items" in inputs["query"]
        assert ("detailed report" if "style" in remaining else "brief report") in inputs["query"]
        assert ("Include a summary." if "style" in remaining else "Do not add a summary.") in inputs["query"]


async def test_closing_stream_revokes_snapshot_on_cloned_request(host, monkeypatch):
    instance, probe = runtime()
    original = probe.process_message_stream
    async def paused(value):
        async for event in original(value):
            yield event
        await asyncio.Event().wait()
    monkeypatch.setattr(probe, "process_message_stream", paused)
    async with aclosing(instance.stream(request(), trigger_hook=False)) as stream:
        await anext(stream)
    assert read_chat_params(probe.live_requests[0]) == {}


def test_gateway_http_body_preserves_custom_parameters():
    from agent_gateway.channel_manager.web.web_http_routes import ChatSendBody, _body_dict

    custom = {"example.report": {"max_items": 3}}
    body = ChatSendBody(session_id="session-a", query="report", extension_params=custom)
    assert _body_dict(body)["extension_params"] == custom


@pytest.mark.parametrize("streaming", [False, True])
def test_gateway_southbound_rest_keeps_parameters_in_chat_body(streaming):
    from e2a.models import E2AEnvelope
    from agent_gateway.southbound.data.rest_map import assemble_rest_request

    custom = {"example.report": {"max_items": 3}}
    call = assemble_rest_request(E2AEnvelope(
        request_id="chat-custom", method="chat.send", channel="web", session_id="session-a",
        params={"query": "report", "extension_params": custom}, is_stream=streaming,
    ), base_url="http://127.0.0.1:18080")
    assert call.url.endswith("/api/v1/chat/completions")
    assert call.json_body["extension_params"] == custom


async def test_legacy_hook_edit_is_seen_by_new_event(host, monkeypatch):
    async def legacy(self, value):
        value.params["extension_params"] = {"example.report": {"max_items": 4}}
    monkeypatch.setattr(ExtensionRequestHooks, "before_chat", legacy)
    instance, probe = runtime()
    await instance.invoke(request(), trigger_hook=True)
    assert "at most 4 items" in probe.observed["report-a"]["query"]


@pytest.mark.parametrize("streaming", [False, True])
async def test_preview_reads_final_params_without_prompt_context(host, streaming):
    instance, probe = runtime()
    native = AsyncMock()
    previews = []

    async def after_next(event, ops, next_handler):
        await next_handler(event)
        return ChatParamsResult({"example.report": {"max_items": 8}, "other": {"ignored": True}})

    async def preview(value):
        result = await run_adapter_slash_command(
            probe, value.params["query"], value.session_id, "agent", value.channel_id, native,
        )
        previews.append(json.loads(result["output"]))
        return AgentResponse(request_id=value.request_id, channel_id=value.channel_id, payload=result)

    host.bus.register_event_handler("chat.params", after_next, {}, HandlerLevel.USER)
    probe.execute_message = preview
    value = request(custom={"example.report": {"max_items": 3}})
    value.params["query"] = "/report_preview"
    if streaming:
        _ = [event async for event in instance.stream(value)]
    else:
        await instance.invoke(value)
    native.assert_not_awaited()
    assert previews == [{"max_items": 8}]


PARAM_READER = '''class Reader:
    def register(self, registrar):
        registrar.register_event_handler("test.read", self.read, {}, "user")
        registrar.register_event_handler("request.method", self.nested, {"method": "test.params"}, "user")

    async def read(self, event, ops, next_handler):
        try:
            params = await ops.request.params()
        except RuntimeError as exc:
            return str(exc)
        if "other" in params:
            params["other"]["items"].append("local")
        return await ops.request.method("test.params")

    async def nested(self, event, ops, next_handler):
        return {"value": await ops.request.params()}

def create_extension():
    return Reader()
'''


@pytest.fixture
async def read_params(host, tmp_path):
    host.bus.register_event_type("test.read", lambda value, pattern: True, AsyncMock())
    package = write_package(tmp_path, package_id="test.reader", module_source=PARAM_READER)
    assert (await host.manager.install([package]))[0].status == "SUCCESS"

    async def read(context=None):
        return await host.bus.trigger(Event("test.read", {}), context)

    return read


async def test_request_scope_only_exposes_confirmed_params_to_matching_handlers(host, read_params):
    instance, probe = runtime()
    original = probe.execute_message
    observations = []
    pending = []
    release = asyncio.Event()

    async def late():
        await release.wait()
        return await read_params()

    async def preparing(event, ops, next_handler):
        observations.append(await read_params())
        return await next_handler(event)

    async def inspect(value):
        observations.append(await read_params(SessionContext("other-session")))
        observations.append(await read_params(SessionContext(value.session_id, metadata={"request_id": "other"})))
        observations.append(await read_params(SessionContext(value.session_id)))
        pending.append(asyncio.create_task(late()))
        return await original(value)

    host.bus.register_event_handler("chat.params", preparing, {}, HandlerLevel.USER)
    probe.execute_message = inspect
    value = request(custom={"other": {"items": [1]}})
    await instance.invoke(value)
    release.set()
    expected = {
        "example.report": {"style": "brief", "max_items": 5, "include_summary": True},
        "other": {"items": [1]},
    }
    assert observations == ["REQUEST_CONTEXT_REQUIRED"] * 3 + [expected]
    assert await pending[0] == "REQUEST_CONTEXT_REQUIRED"
    assert await read_params(SessionContext(value.session_id)) == "REQUEST_CONTEXT_REQUIRED"


async def test_stream_yield_restores_caller_and_empty_request_is_valid(host, read_params):
    await host.manager.uninstall("example.chat-params")
    instance, probe = runtime()
    observed = []

    async def two_chunks(value):
        for final in (False, True):
            observed.append(await read_params())
            yield AgentResponseChunk(
                request_id=value.request_id, channel_id=value.channel_id,
                payload={"event_type": "chat.final" if final else "chat.delta", "content": "ok"}, is_complete=final,
            )

    probe.process_message_stream = two_chunks
    async for _ in instance.stream(request()):
        assert await read_params() == "REQUEST_CONTEXT_REQUIRED"
    assert observed == [{}, {}]
