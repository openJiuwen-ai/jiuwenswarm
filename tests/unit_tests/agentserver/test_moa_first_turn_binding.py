"""Request-aware plan preparation shares the real chat session owner."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.plan import PlanModeController
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from tests.unit_tests.agentserver.test_moa_runtime import moa_config


def _request(session='first-turn', mode='code.normal', group='group-a'):
    return AgentRequest(request_id='request-' + session, channel_id='tui', session_id=session,
                        req_method=ReqMethod.CHAT_SEND,
                        params={'query': 'Read the fixture', 'mode': mode, 'work_mode': 'code',
                                'model_selection': {'type': 'model_group', 'id': group}, 'mcp': []})


def _live(session_id):
    session = SimpleNamespace(get_session_id=lambda: session_id, commit=AsyncMock())
    state = SimpleNamespace(plan_mode=SimpleNamespace(mode='normal', plan_slug=None))
    agent = SimpleNamespace(_interaction_session=session, load_state=lambda current: state,
                            switch_mode=lambda *, session, mode: setattr(state.plan_mode, 'mode', mode))
    return agent, session, state


@pytest.mark.asyncio
async def test_plan_request_preparation_uses_same_session_for_normal_plan_normal():
    deep, session, state = _live('first-turn')
    facade = SimpleNamespace(prepare_live_session_instance=AsyncMock(return_value=deep),
                             ensure_instance=AsyncMock(), ensure_live_session_instance=AsyncMock())
    controller = PlanModeController()
    first = _request()
    await controller.ensure_state(first, 'code', 'normal', facade)
    assert state.plan_mode.mode == 'normal'
    planned = _request(mode='code.plan')
    planned.params['plan_entry_source'] = 'slash_command'
    await controller.ensure_state(planned, 'code', 'plan', facade)
    assert state.plan_mode.mode == 'plan'
    restored = await controller.ensure_state(_request(), 'code', 'normal', facade)
    assert restored.restored and state.plan_mode.mode == 'normal'
    assert facade.prepare_live_session_instance.await_count == 3
    assert session.commit.await_count == 2
    facade.ensure_instance.assert_not_called()
    facade.ensure_live_session_instance.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_sid_accessor_keeps_original_live_session_contract():
    deep, session, _ = _live('legacy')
    legacy = SimpleNamespace(get_live_session_instance=lambda sid: deep, ensure_instance=AsyncMock())
    result = await PlanModeController.open_state_session(legacy, 'legacy')
    assert result == (deep, session, True)
    legacy.ensure_instance.assert_not_called()


@pytest.mark.asyncio
async def test_deep_preparation_forwards_group_history_and_permissions_without_reservation(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    deep, _, _ = _live('first-turn')
    reconcile = AsyncMock()
    monkeypatch.setattr(adapter, 'reconcile_session_mcp', reconcile)
    monkeypatch.setattr(adapter, 'get_live_session_instance', lambda sid: deep)
    access = lambda kind, resource: True
    monkeypatch.setattr(adapter, 'moa_access_kwargs', lambda request: {'moa_can_access': access})
    request = _request()
    binding = {'kind': 'deep_agent'}
    assert await adapter.prepare_live_session_instance(request, runtime_binding=binding, mcp_needed=['fixture']) is deep
    call = reconcile.await_args
    assert call.args == ('first-turn', ['fixture'])
    assert call.kwargs['model_selection'] == request.params['model_selection']
    assert call.kwargs['history_before_request_id'] == request.request_id
    assert call.kwargs['moa_can_access'] is access
    assert 'reserve_activity' not in call.kwargs
    assert adapter._active_session_ids == {}


@pytest.mark.parametrize("case, expected", [
    ("ordinary", False), ("single_member", False), ("legacy_switch_off", True), ("team", False),
    ("cron", False), ("legacy_name", False), ("saved_group", True), ("moa", True),
])
@pytest.mark.asyncio
async def test_plan_preparation_only_runs_for_effective_moa(monkeypatch, moa_config, case, expected):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.session import session_metadata

    sid = "cron_fixture" if case == "cron" else "fixture"
    request = _request(sid, group="mgp_moa")
    existing = _live(sid)[0]
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "team" if case == "team" else "code"
    if case == "ordinary":
        request.params["model_selection"] = {"type": "model", "id": "mdl_a"}
    if case == "single_member":
        moa_config["models"]["groups"][0]["routes"] = moa_config["models"]["groups"][0]["routes"][:1]
    if case == "legacy_switch_off":
        moa_config["experimental"]["multi_model_collaboration_enabled"] = False
    if case in {"legacy_name", "saved_group"}:
        request.params.pop("model_selection")
    if case == "legacy_name":
        request.params["model_name"] = "model-a"
    saved_group = {"type": "model_group", "id": "mgp_moa"}
    metadata = Mock(return_value={"model_selection": saved_group})
    monkeypatch.setattr(session_metadata, "get_session_metadata", metadata)
    monkeypatch.setattr(interface_deep, "get_config", lambda: moa_config)
    monkeypatch.setattr(adapter, "_get_cached_session_adapter", lambda sid: None)
    binding = {"kind": "deep_agent"}
    resolver = AsyncMock(return_value=binding)
    monkeypatch.setattr(adapter, "resolve_runtime_binding", resolver)
    prepare = AsyncMock(return_value=existing)
    monkeypatch.setattr(adapter, "prepare_live_session_instance", prepare)

    facade = JiuWenSwarm()
    facade._adapter = adapter
    ensure = Mock(return_value=adapter)
    monkeypatch.setattr(facade, "_ensure_adapter", ensure)
    monkeypatch.setattr(facade, "get_live_session_instance", lambda sid: existing)
    agent, _, live = await PlanModeController.open_state_session(facade, sid, request=request)

    assert live and agent is existing
    assert prepare.await_count == int(expected)
    assert ensure.call_count == int(expected)
    if expected:
        resolver.assert_awaited_once_with(sid, request.params)
        assert prepare.await_args.kwargs["runtime_binding"] is binding
        assert request.trusted_runtime_binding is binding
    else:
        resolver.assert_not_called()
        assert request.trusted_runtime_binding is None
    if case in {"ordinary", "team", "cron", "legacy_name"}:
        metadata.assert_not_called()


@pytest.mark.parametrize("resolver_type", [Mock, AsyncMock])
@pytest.mark.asyncio
async def test_external_binding_keeps_legacy_preparation_and_request_metadata(monkeypatch, resolver_type):
    request = _request()
    existing = _live(request.session_id)[0]
    adapter = SimpleNamespace(
        requires_moa_plan_session=lambda request: True,
        resolve_runtime_binding=resolver_type(return_value={"kind": "external_harness"}),
        prepare_live_session_instance=AsyncMock(),
    )
    facade = JiuWenSwarm()
    facade._adapter = adapter
    monkeypatch.setattr(facade, "_ensure_adapter", lambda **kwargs: adapter)
    monkeypatch.setattr(facade, "get_live_session_instance", lambda sid: existing)
    agent, _, live = await PlanModeController.open_state_session(facade, request.session_id, request=request)
    assert agent is existing and live
    adapter.resolve_runtime_binding.assert_called_once_with(request.session_id, request.params)
    adapter.prepare_live_session_instance.assert_not_awaited()
    assert request.trusted_runtime_binding is None


@pytest.mark.parametrize("state", ["running", "approval"])
@pytest.mark.asyncio
async def test_active_native_moa_plan_preparation_keeps_its_installed_runtime(monkeypatch, state):
    from jiuwenswarm.server.runtime.session import session_metadata

    parent = JiuWenSwarmDeepAdapter()
    child = JiuWenSwarmDeepAdapter()
    parent._session_instance_mode = "code"
    child._moa_runtime = SimpleNamespace(config=object())
    monkeypatch.setattr(parent, "_get_cached_session_adapter", lambda _: child)
    monkeypatch.setattr(parent, "_is_cron_execution_session", lambda *_, **__: False)
    monkeypatch.setattr(child, "_is_session_live", lambda _: state == "running")
    monkeypatch.setattr(child, "_has_live_root_permission_owner", lambda _: state == "approval")
    metadata = Mock(side_effect=AssertionError("Active tasks must reuse their installed runtime"))
    monkeypatch.setattr(session_metadata, "get_session_metadata", metadata)

    assert await parent.requires_moa_plan_session(_request()) is True
    metadata.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [None, "JEV_CONFIGURATION_REQUIRED"])
async def test_moa_preparation_emits_explicit_error_only_at_its_source(monkeypatch, code):
    from jiuwenswarm.common.model_errors import ModelSelectionError
    from jiuwenswarm.runtime.events import RuntimeEvent

    request = _request()
    failure = ModelSelectionError(code, "fixture rejected") if code else RuntimeError("fixture rejected")
    adapter = SimpleNamespace(
        requires_moa_plan_session=lambda request: True,
        prepare_live_session_instance=AsyncMock(side_effect=failure),
    )
    facade = JiuWenSwarm()
    facade._adapter = adapter
    monkeypatch.setattr(facade, "_ensure_adapter", lambda **kwargs: adapter)
    with pytest.raises(RuntimeError, match="fixture rejected") as info:
        await facade.prepare_live_session_instance(request)
    fields = {"request_id": request.request_id, "channel_id": "tui", "session_id": request.session_id}
    event = RuntimeEvent.error(**fields, error=info.value)
    assert event.event_type == "chat.error"
    assert event.payload.get("code") == code
    assert RuntimeEvent.error(**fields, error=RuntimeError("ordinary error")).event_type == "runtime.error"
