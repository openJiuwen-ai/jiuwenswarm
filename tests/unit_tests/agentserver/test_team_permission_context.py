# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team mode installs the same permission context bindings as a single agent."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    TOOL_PERMISSION_CHANNEL_ID,
)
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY, UserTurn


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    """Initialize the Team owner while stubbing unrelated model execution."""
    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("sess-team-acp")
    adapter._session_instance_mode = "team"
    adapter._instance = object()
    adapter._agent_name = "main_agent"
    adapter._config_cache = {}
    adapter._project_dir = "/tmp/project"
    adapter._workspace_dir = "/tmp/workspace"
    adapter._sys_operation = None
    adapter._sys_operation_card = None
    adapter._runtime_prompt_rail = None
    adapter._has_valid_model_config = lambda _model: True
    adapter._resolve_model_for_request = lambda _request: None
    adapter._apply_model_to_react_agent = lambda _model, **_kwargs: None
    adapter._native_image_input_status = lambda _config, _model: "disabled"
    adapter._build_image_tool_fallback_notice = lambda *_args, **_kwargs: None
    adapter._prepare_multimodal_image_inputs = staticmethod(
        lambda _request, inputs: inputs
    )
    adapter._prepare_react_image_tool_prompt = staticmethod(
        lambda _request, inputs, **_kwargs: inputs
    )
    adapter._resolve_runtime_language = lambda: "zh"
    adapter._resolve_prompt_channel = lambda _session_id: "acp"
    adapter._resolve_model_name = lambda: "test-model"
    adapter._write_runtime_state = lambda **_kwargs: None
    return adapter


def _team_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-team-acp",
        channel_id="acp",
        session_id="sess-team-acp",
        params={"query": "分析这个仓库", "mode": "team"},
    )


@pytest.mark.anyio
async def test_smart_team_keeps_host_words_before_image_fallback(monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import HOST_USER_ORIGIN_EXTERNAL

    adapter = _make_adapter()
    adapter._prepare_react_image_tool_prompt = lambda _request, inputs, **_kwargs: {
        **inputs, "query": inputs["query"] + "\nHost image fallback instruction",
    }
    original = UserTurn("Analyze this image without uploading it", "web", "en", {},
                        origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    observed = {}

    async def stream(_request, inputs, _agent, *, original_user_turn):
        observed["original"] = original_user_turn
        observed["delivered"] = inputs[TEAM_USER_TURN_KEY]
        return
        yield

    monkeypatch.setattr(team_helpers, "process_team_message_stream", stream)
    async for _chunk in adapter.process_message_stream_impl(
        _team_request(), {"query": original.render(), TEAM_USER_TURN_KEY: original},
    ):
        pass
    assert observed["original"] is original
    assert observed["original"].text == "Analyze this image without uploading it"
    assert "Host image fallback instruction" in observed["delivered"].text


async def _drain(adapter: JiuWenSwarmDeepAdapter, request: AgentRequest) -> None:
    async for _chunk in adapter.process_message_stream_impl(
        request, {"query": "分析这个仓库"}
    ):
        pass


@pytest.mark.anyio
async def test_team_branch_binds_permission_channel_id(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, Any] = {}

    async def _fake_stream(_request, _inputs, _agent, *, original_user_turn):
        seen["during_stream"] = TOOL_PERMISSION_CHANNEL_ID.get()
        return
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(team_helpers, "process_team_message_stream", _fake_stream)

    await _drain(_make_adapter(), _team_request())

    assert seen["during_stream"] == "acp"


@pytest.mark.anyio
async def test_team_branch_resets_permission_channel_id_after_request(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_stream(_request, _inputs, _agent, *, original_user_turn):
        return
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(team_helpers, "process_team_message_stream", _fake_stream)
    before = TOOL_PERMISSION_CHANNEL_ID.get()

    await _drain(_make_adapter(), _team_request())

    assert TOOL_PERMISSION_CHANNEL_ID.get() == before


@pytest.mark.anyio
async def test_team_branch_binds_heartbeat_service_without_changing_stream_contract(
    monkeypatch: pytest.MonkeyPatch,
):
    service = object()
    adapter = _make_adapter()
    adapter._heartbeat_service = service
    observed: list[object | None] = []

    async def _fake_stream(_request, _inputs, _agent, *, original_user_turn):
        observed.append(team_helpers._TEAM_HEARTBEAT_SERVICE.get())
        return
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(team_helpers, "process_team_message_stream", _fake_stream)

    await _drain(adapter, _team_request())

    assert observed == [service]
    assert team_helpers._TEAM_HEARTBEAT_SERVICE.get() is None


@pytest.mark.anyio
async def test_team_setup_failure_does_not_leak_heartbeat_service() -> None:
    inherited_service = object()
    request_service = object()
    adapter = _make_adapter()
    adapter._heartbeat_service = request_service

    def _raise_runtime_state_error(**_kwargs: Any) -> None:
        raise RuntimeError("runtime state setup failed")

    adapter._write_runtime_state = _raise_runtime_state_error
    inherited_token = team_helpers.bind_team_heartbeat_service(inherited_service)
    try:
        with pytest.raises(RuntimeError, match="runtime state setup failed"):
            await _drain(adapter, _team_request())
        assert team_helpers._TEAM_HEARTBEAT_SERVICE.get() is inherited_service
    finally:
        team_helpers.reset_team_heartbeat_service(inherited_token)


@pytest.mark.anyio
async def test_team_background_task_keeps_binding_after_request_ends(
    monkeypatch: pytest.MonkeyPatch,
):
    """The team stream task outlives the request; its context snapshot must hold.

    ``_consume_stream_with_query`` runs in a task spawned during the request,
    so the reset that fires when the request ends must not strip the binding
    the still-running team round depends on.
    """
    observed: list[str] = []
    started = asyncio.Event()

    async def _background() -> None:
        await started.wait()
        observed.append(TOOL_PERMISSION_CHANNEL_ID.get())

    task: list[asyncio.Task] = []

    async def _fake_stream(_request, _inputs, _agent, *, original_user_turn):
        task.append(asyncio.create_task(_background()))
        return
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(team_helpers, "process_team_message_stream", _fake_stream)

    await _drain(_make_adapter(), _team_request())
    # Request is over and the reset has run; only now let the task read.
    started.set()
    await task[0]

    assert observed == ["acp"]
    assert TOOL_PERMISSION_CHANNEL_ID.get() != "acp"


@pytest.mark.anyio
async def test_default_change_retires_live_smart_group_on_next_idle_adapter_turn(monkeypatch):
    from unittest.mock import AsyncMock
    import jiuwenswarm.common.config as config_module
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import HOST_USER_ORIGIN_EXTERNAL
    from jiuwenswarm.agents.harness.team.team_manager import get_team_manager, reset_team_manager

    reset_team_manager()
    manager = get_team_manager("web")
    sid = "sess-team-acp"
    auto = {"enabled": True, "mode": "auto"}
    default = {"enabled": True, "mode": "manual"}
    original = UserTurn("Start the project", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    state = manager.accept_smart_permission_turn(sid, "start", original, permissions=auto)
    manager.notify_permissions_changed(default)
    monkeypatch.setattr(config_module, "get_config", lambda: {"permissions": default})
    monkeypatch.setattr(manager, "find_paused_runner_team_name", AsyncMock(return_value=None))
    observed = []

    async def execute(_request, _inputs, _agent):
        observed.append(manager.get_smart_permission_session(sid))
        if False:
            yield

    monkeypatch.setattr(team_helpers, "_process_team_message_stream_with_design", execute)
    adapter = _make_adapter()
    try:
        manager.begin_request(sid, "running")
        for rid in ("busy-turn", "idle-turn"):
            if rid == "idle-turn":
                manager.end_request(sid, "running")
            turn = original.with_text(rid)
            request = AgentRequest(request_id=rid, channel_id="web", session_id=sid,
                                   params={"mode": "team.work.normal", "query": rid})
            async for _ in adapter.process_message_stream_impl(
                request, {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
            ):
                pass
        assert observed == [state, None]
        assert not state.active
    finally:
        reset_team_manager()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "persisted_smart, current_mode, attach_only, external, expect_recovery",
    [
        (True, "auto", False, True, True),
        (False, "auto", False, True, False),
        (True, "manual", False, True, False),
        (True, "auto", True, True, False),
        (True, "auto", False, False, False),
    ],
)
async def test_team_smart_cold_admission(
    monkeypatch, persisted_smart, current_mode, attach_only, external, expect_recovery,
):
    from unittest.mock import AsyncMock, Mock

    from openjiuwen.agent_teams.runtime.metadata import write_team_namespace
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED, HOST_USER_ORIGIN_EXTERNAL, HOST_USER_ORIGIN_INTERNAL,
    )
    from jiuwenswarm.agents.harness.team.team_manager import get_team_manager, reset_team_manager
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM
    import jiuwenswarm.common.config as config_module

    reset_team_manager()
    manager = get_team_manager("web")
    sid = "cold-team"
    permissions = {"enabled": True, "mode": current_mode}
    monkeypatch.setattr(config_module, "get_config", lambda: {"permissions": permissions})
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *a, **kw: {"team_name": "existing-team"})
    checkpoint = team_helpers.create_agent_team_session(session_id=sid)
    checkpoint.pre_run = AsyncMock()

    def persist(name, smart):
        rail = {"type": TEAM_PERMISSION, "params": {"team_smart": smart}}
        write_team_namespace(checkpoint, name, {"spec": {"agents": {"leader": {"rails": [rail]}}}})

    persist("existing-team", persisted_smart)
    persist("different-team", True)
    restore = Mock(return_value=checkpoint)
    monkeypatch.setattr(team_helpers, "create_agent_team_session", restore)
    states = []

    async def execute(_request, _inputs, _agent):
        states.append(manager.get_smart_permission_session(sid))
        if False:
            yield

    monkeypatch.setattr(team_helpers, "_process_team_message_stream_with_design", execute)

    async def issue(rid):
        turn = UserTurn("Continue " + rid, "web", "en", {},
                        origin_kind=HOST_USER_ORIGIN_EXTERNAL if external else HOST_USER_ORIGIN_INTERNAL)
        request = AgentRequest(request_id=rid, channel_id="web", session_id=sid,
                               params={"mode": "team.work.normal", TEAM_ATTACH_ONLY_PARAM: attach_only})
        async for _ in team_helpers.process_team_message_stream(
            request, {"query": turn.render()}, None, original_user_turn=turn,
        ):
            pass

    try:
        await asyncio.gather(issue("first"), issue("second"))
        if expect_recovery:
            restore.assert_called_once_with(session_id=sid)
            checkpoint.pre_run.assert_awaited_once()
            state = states[0]
            assert state is states[1]
            assert state.team_name == "existing-team"
            assert state.installed_permissions == permissions
            assert state.context.auto_review_block_reason == AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED
            assert [turn.text for turn in state.context.trusted_turns] == ["Continue first", "Continue second"]
            old_answer = team_helpers.InteractiveInput()
            old_answer.update("tiv_old", {"approved": True})
            stale = AgentRequest(request_id="old-answer", channel_id="web", session_id=sid,
                                 params={"source": "permission_interrupt", "mode": "team.work.normal"})
            responses = [chunk async for chunk in team_helpers.process_team_message_stream(
                stale, {"query": old_answer}, None,
            )]
            assert responses[0].payload["error"] == "permission_card_expired"
        else:
            assert states == [None, None]
            if attach_only or not external or current_mode == "manual":
                restore.assert_not_called()
    finally:
        reset_team_manager()
