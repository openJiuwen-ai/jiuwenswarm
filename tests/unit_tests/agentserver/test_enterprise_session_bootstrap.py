"""The routed request must reach session assembly before models and rails load."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import interface_deep


class AssemblyReached(Exception):
    """Stop after observing the real session creation boundary."""


@pytest.mark.asyncio
@pytest.mark.parametrize("with_request", [True, False])
async def test_session_bootstrap_uses_current_request_without_mutating_root(monkeypatch, with_request):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    stale = AgentRequest(request_id="stale", channel_id="web", session_id="previous")
    parent._session_instance_config = {"channel_id": "web", "request": stale}
    parent._load_skill_retrieval_session_profile = lambda _: None
    child = SimpleNamespace(
        restore_skill_retrieval_session=Mock(),
        configure_initial_execution=Mock(),
        cleanup=AsyncMock(),
    )
    request = AgentRequest(request_id="current", channel_id="web", session_id="bootstrap")

    async def create(config, **kwargs):
        assert config["channel_id"] == "web"
        assert config["request"] is (request if with_request else None)
        assert parent._session_instance_config == {"channel_id": "web", "request": stale}
        raise AssemblyReached()

    child.create_instance = create
    monkeypatch.setattr(parent, "_new_session_scoped_adapter", lambda _: child)
    monkeypatch.setattr(interface_deep, "get_config", lambda: {})
    monkeypatch.setattr(interface_deep, "load_persisted_external_harness_binding", AsyncMock(return_value=None))
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata", lambda _: {})
    with pytest.raises(AssemblyReached):
        await parent._get_or_create_session_adapter(
            "bootstrap", execution_request=request if with_request else None,
        )


@pytest.mark.asyncio
async def test_direct_dispatch_forwards_current_routing_to_session_assembly(monkeypatch):
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    child = object()
    request = AgentRequest(request_id="current", channel_id="web", session_id="bootstrap")
    parent._get_or_create_session_adapter = AsyncMock(return_value=child)
    monkeypatch.setattr(parent, "_coordinates_smart_permission_lifecycle", lambda *_: False)

    assert await parent._get_session_adapter_for_request(request, reserve_activity=True) is child
    assert parent._get_or_create_session_adapter.await_args.kwargs["execution_request"] is request


@pytest.mark.asyncio
async def test_mcp_preparation_forwards_request_before_loading_session_policy(monkeypatch):
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    request = AgentRequest(request_id="current", channel_id="web", session_id="bootstrap")
    parent._get_or_create_session_adapter = AsyncMock(side_effect=AssemblyReached)

    with pytest.raises(AssemblyReached):
        await parent.reconcile_session_mcp("bootstrap", [], execution_request=request)
    assert parent._get_or_create_session_adapter.await_args.kwargs["execution_request"] is request


@pytest.mark.asyncio
async def test_manual_compact_forwards_request_to_cold_session_adapter(monkeypatch):
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    request = AgentRequest(request_id="compact", channel_id="web", session_id="compact-session")
    child = SimpleNamespace(compress_context=AsyncMock(return_value={"result": "noop", "stats": None}))
    parent._get_or_create_session_adapter = AsyncMock(return_value=child)
    parent._schedule_idle_session_eviction = lambda: None

    result = await parent.compress_context("compact-session", return_state=True, request=request)

    assert result == {"result": "noop", "stats": None}
    assert parent._get_or_create_session_adapter.await_args.kwargs["execution_request"] is request
    assert child.compress_context.await_args.kwargs["request"] is request


@pytest.mark.asyncio
async def test_manual_compact_hydrates_enterprise_models_on_existing_child(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True
    calls: list = []
    model = object()
    adapter._ensure_enterprise_models = AsyncMock(side_effect=lambda request: calls.append("ensure"))
    adapter._resolve_model_for_request = lambda request: calls.append("resolve") or model
    adapter._apply_model_to_react_agent = (
        lambda applied, *, session_id=None: calls.append(("apply", applied, session_id))
    )
    context = SimpleNamespace()
    context_engine = SimpleNamespace(
        get_context=lambda session_id: context,
        compress_context=AsyncMock(side_effect=lambda **kwargs: calls.append("compress") or "noop"),
    )
    react_agent = SimpleNamespace(
        context_engine=context_engine,
        ability_manager=SimpleNamespace(list=lambda: []),
    )
    adapter._instance = SimpleNamespace(react_agent=react_agent)
    adapter._get_agent_system_prompt = lambda: ""
    adapter._count_full_context_tokens = AsyncMock(return_value=10)
    request = AgentRequest(request_id="compact", channel_id="web", session_id="compact-session")

    result = await adapter.compress_context("compact-session", return_state=True, request=request)

    assert result == {"result": "noop"}
    adapter._ensure_enterprise_models.assert_awaited_once_with(request)
    assert calls == ["ensure", "resolve", ("apply", model, "compact-session"), "compress"]
