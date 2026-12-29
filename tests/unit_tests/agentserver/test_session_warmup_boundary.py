from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep_module
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _ImmediateSessionManager:
    @staticmethod
    def get_session_id(session_id: str | None) -> str:
        return session_id or "default"

    @staticmethod
    async def submit_and_wait(_session_id: str, task_func):
        return await task_func()


class _ChatAdapter:
    async def handle_heartbeat(self, _request: AgentRequest):
        return None

    async def process_message_impl(
        self,
        request: AgentRequest,
        _inputs: dict,
    ) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={},
        )

    async def process_message_stream_impl(
        self,
        request: AgentRequest,
        _inputs: dict,
    ):
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=None,
            is_complete=True,
        )


def _chat_facade(monkeypatch: pytest.MonkeyPatch):
    facade = JiuWenSwarm()
    facade._adapter = _ChatAdapter()
    facade._sdk_name = "harness"
    facade._session_manager = _ImmediateSessionManager()
    reconcile = AsyncMock()
    facade.reconcile_session_mcp = reconcile
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(interface_module, "get_config", lambda: {})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "off")
    monkeypatch.setattr(interface_module, "build_user_prompt", lambda query, **_kwargs: query)
    return facade, reconcile


def _request(*, stream: bool = False) -> AgentRequest:
    return AgentRequest(
        request_id="request-current",
        channel_id="web",
        session_id="session-1",
        params={"query": "你好", "mode": "agent"},
        is_stream=stream,
    )


@pytest.mark.asyncio
async def test_unary_chat_passes_history_boundary_to_mcp_reconcile(monkeypatch):
    facade, reconcile = _chat_facade(monkeypatch)

    request = _request()
    await facade.process_message(request)

    reconcile.assert_awaited_once_with(
        "session-1",
        [],
        model_name=None,
        history_before_request_id="request-current",
        execution_request=request,
    )


@pytest.mark.asyncio
async def test_stream_chat_passes_history_boundary_to_mcp_reconcile(monkeypatch):
    facade, reconcile = _chat_facade(monkeypatch)

    request = _request(stream=True)
    async for _chunk in facade.process_message_stream(request):
        pass

    reconcile.assert_awaited_once_with(
        "session-1",
        [],
        model_name=None,
        history_before_request_id="request-current",
        execution_request=request,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_a2ui_repair_uses_the_model_bound_during_session_execution(monkeypatch, stream):
    """The streaming pipeline is constructed before the session model is bound."""
    monkeypatch.setenv("JIUWENSWARM_A2UI_ENABLED", "true")
    facade, _ = _chat_facade(monkeypatch)
    history = []
    monkeypatch.setattr(interface_module, "append_history_record", lambda **record: history.append(record))
    request = _request(stream=stream)
    valid = (
        '<a2ui-json>[{"beginRendering":{"surfaceId":"form","root":"name"}},'
        '{"surfaceUpdate":{"surfaceId":"form","components":['
        '{"id":"name","component":{"Text":{"text":{"literalString":"Name"}}}}]}}]</a2ui-json>'
    )
    broken = valid.replace('}}}}]', '}}}]', 1)
    invoke = AsyncMock(return_value=SimpleNamespace(content=valid))
    child = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    child._active_request_model = SimpleNamespace(invoke=invoke)
    sessions = {"session-2": SimpleNamespace(repair_model_response=AsyncMock())}

    class RoutingAdapter(_ChatAdapter):
        _is_session_scoped_adapter = False
        _get_cached_session_adapter = staticmethod(sessions.get)
        repair_model_response = AsyncMock(return_value=None)

        async def process_message_impl(self, request, inputs):
            sessions[request.session_id] = child
            response = await super().process_message_impl(request, inputs)
            response.payload["content"] = broken
            return response

        async def process_message_stream_impl(self, request, inputs):
            sessions[request.session_id] = child
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.delta", "content": broken},
                is_complete=False,
            )

    facade._adapter = RoutingAdapter()
    if stream:
        replies = [
            chunk.payload["content"]
            async for chunk in facade.process_message_stream(request)
            if chunk.payload and chunk.payload.get("event_type") == "chat.final"
        ]
    else:
        replies = [(await facade.process_message(request)).payload["content"]]
    invoke.assert_awaited_once()
    facade._adapter.repair_model_response.assert_not_awaited()
    sessions["session-2"].repair_model_response.assert_not_awaited()
    assert replies == [valid]
    assert [record["content"] for record in history if record.get("event_type") == "chat.final"] == replies


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("mode", ["normal", "agent.work.normal", "agent.code.normal"])
async def test_eval_checks_input_without_history_or_completion(monkeypatch, stream, mode):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    facade, reconcile = _chat_facade(monkeypatch)
    request = _request(stream=stream)
    request.req_method = ReqMethod.CHAT_SEND
    request.channel_id = "default"
    request.params["mode"] = mode
    guard = AsyncMock()
    monkeypatch.setattr(interface_module, "_check_user_input_guard", guard)
    monkeypatch.setattr(interface_module, "_complete_history_request", lambda *a, **kw: pytest.fail("completion"))
    from jiuwenswarm.server.runtime.session import history_events, session_history

    def unexpected(*args, **kwargs):
        pytest.fail("evaluation wrote a transcript")

    monkeypatch.setattr(history_events, "try_append_platform_history", unexpected)
    monkeypatch.setattr(session_history, "append_history_record", unexpected)
    monkeypatch.setattr(interface_module, "append_history_record", unexpected)
    if stream:
        async for _ in facade.process_message_stream(request):
            pass
    else:
        assert (await facade.process_message(request)).ok
    guard.assert_awaited_once()
    reconcile.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("enhanced", [True, False])
async def test_chat_selection_reaches_the_instance_boundary_before_processing(monkeypatch, enhanced):
    facade, reconcile = _chat_facade(monkeypatch)
    request = _request()
    request.params["moa_enabled"] = enhanced

    await facade.process_message(request)

    reconcile.assert_awaited_once_with(
        "session-1", [], model_name=None,
        history_before_request_id="request-current", moa_enabled=enhanced,
        execution_request=request,
    )


@pytest.mark.asyncio
async def test_external_runtime_is_resolved_before_stream_mcp_reconcile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    expected_binding = {
        "kind": "external_harness",
        "agent_template_name": "codex-expert",
        "provider_name": "codex",
    }

    class _ExternalChatAdapter(_ChatAdapter):
        def resolve_runtime_binding(
            self,
            session_id: str,
            params: dict,
        ) -> dict:
            calls.append("resolve")
            assert session_id == "external-session"
            assert params["agent_template_name"] == "codex-expert"
            return expected_binding

        async def reconcile_session_mcp(
            self,
            _session_id: str | None,
            _needed: list[str] | None,
            *,
            runtime_binding: dict | None = None,
            **_kwargs,
        ) -> None:
            calls.append("reconcile")
            if runtime_binding is not expected_binding:
                raise AssertionError("MCP reconcile would create a DeepAgent child")

        async def process_message_stream_impl(
            self,
            request: AgentRequest,
            _inputs: dict,
        ):
            calls.append("stream")
            assert request.trusted_runtime_binding is expected_binding
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload=None,
                is_complete=True,
            )

    facade = JiuWenSwarm()
    facade._adapter = _ExternalChatAdapter()
    facade._sdk_name = "harness"
    facade._session_manager = _ImmediateSessionManager()
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(interface_module, "get_config", lambda: {})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "off")
    monkeypatch.setattr(interface_module, "build_user_prompt", lambda query, **_kwargs: query)
    request = AgentRequest(
        request_id="external-request",
        channel_id="web",
        session_id="external-session",
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "hello",
            "mode": "agent",
            "agent_template_name": "codex-expert",
        },
        is_stream=True,
    )

    async for _chunk in facade.process_message_stream(request):
        pass

    assert calls == ["resolve", "reconcile", "stream"]


@pytest.mark.asyncio
async def test_deep_mcp_reconcile_passes_boundary_to_session_creation():
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    child = SimpleNamespace(
        _instance=None,
        _pending_skill_scan_mcp_names=set(),
    )
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-1",
        [],
        model_name="model-1",
        history_before_request_id="request-current",
    )

    adapter._get_or_create_session_adapter.assert_awaited_once_with(
        "session-1",
        model_name="model-1",
        pending_mcp_scan_names=set(),
        history_before_request_id="request-current",
    )


@pytest.mark.asyncio
async def test_deep_external_mcp_reconcile_skips_session_creation() -> None:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(
        side_effect=AssertionError("External MCP reconcile must not create a child")
    )

    await adapter.reconcile_session_mcp(
        "external-session",
        ["connector-a"],
        runtime_binding={
            "kind": "external_harness",
            "agent_template_name": "codex-expert",
            "provider_name": "codex",
        },
    )

    adapter._get_or_create_session_adapter.assert_not_awaited()


@pytest.mark.asyncio
async def test_facade_mcp_reconcile_keeps_legacy_adapter_signature_compatible():
    calls = []

    class _LegacyAdapter:
        async def reconcile_session_mcp(self, session_id, needed):
            calls.append((session_id, needed))

    facade = JiuWenSwarm()
    facade._adapter = _LegacyAdapter()

    await facade.reconcile_session_mcp(
        "session-1",
        [],
        model_name="model-1",
        history_before_request_id="request-current",
    )

    assert calls == [("session-1", [])]


@pytest.mark.asyncio
async def test_typed_model_request_reaches_child_preparation_without_losing_history_boundary():
    request = _request()
    request.params["model_selection"] = {"type": "model", "id": "selected-model"}
    child = SimpleNamespace(_instance=None, _pending_skill_scan_mcp_names=set())
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    facade = JiuWenSwarm()
    facade._adapter = adapter
    await facade.reconcile_session_mcp(
        "session-1", [], history_before_request_id="request-current", execution_request=request,
    )
    adapter._get_or_create_session_adapter.assert_awaited_once_with(
        "session-1", model_name=None, pending_mcp_scan_names=set(),
        history_before_request_id="request-current", execution_request=request,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [{"type": "model_group", "id": "group-a"}, {"type": "model", "id": "model-a"}])
async def test_stable_selection_reaches_initial_mcp_boundary(monkeypatch, selection):
    facade, reconcile = _chat_facade(monkeypatch)
    request = _request()
    request.params["model_selection"] = selection
    await facade.process_message(request)
    reconcile.assert_awaited_once_with(
        "session-1", [], model_name=None,
        history_before_request_id="request-current", model_selection=selection,
        execution_request=request,
    )


@pytest.mark.asyncio
async def test_real_external_child_skips_deep_bootstrap_and_history(monkeypatch):
    parent = JiuWenSwarmDeepAdapter()
    binding = {"kind": "external_harness", "agent_template_name": "codex-expert", "provider_name": "codex"}
    monkeypatch.setattr(deep_module, "persist_external_harness_binding", lambda *_: None)
    monkeypatch.setattr(deep_module, "load_persisted_external_harness_binding", AsyncMock(return_value=None))
    monkeypatch.setattr(parent, "_requested_model_name", lambda _: pytest.fail("external execution must skip model routing"))
    request = _request()
    request.params["model_selection"] = {"type": "invalid", "id": "missing"}

    child = await parent._get_or_create_session_adapter(
        "external-session", external_harness_binding=binding,
        execution_request=request, history_before_request_id="request-current",
        model_selection=request.params["model_selection"],
    )

    assert type(child) is type(parent)
    assert callable(child.configure_initial_execution)
    assert child._external_harness_binding is binding
    assert child._instance is None
    assert child._initial_execution_request is None
    assert parent._session_adapters["external-session"] is child
    await parent.cleanup()


@pytest.mark.asyncio
async def test_moa_bootstrap_consumes_request_and_keeps_aggregator_on_reload(monkeypatch):
    from jiuwenswarm.server.runtime import moa_runtime

    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("group-session")
    request = _request()
    adapter.configure_initial_execution(model_name="model_group:group-a", request=request)
    adapter._instance_overrides = {"moa_model_selection": {"type": "model_group", "id": "group-a"}}
    aggregator = SimpleNamespace(model_client_config={}, model_config=SimpleNamespace())
    runtime = SimpleNamespace(aggregator=aggregator, fingerprint="group-snapshot", model_name="aggregator")
    monkeypatch.setattr(moa_runtime, "build_moa_runtime", AsyncMock(return_value=runtime))

    model = await adapter._prepare_moa_for_build({"experimental": {"multi_model_collaboration_enabled": True}})

    assert model is aggregator
    assert adapter._initial_execution_request is None
    assert adapter._create_model({"permissions": {"mode": "auto"}}) is aggregator
    assert adapter._moa_runtime is runtime
