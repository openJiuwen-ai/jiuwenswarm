# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cover Team permission context, admission and recovery."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from typing import Any

import pytest
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle

from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    PermissionContext,
    TOOL_PERMISSION_CONTEXT,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL,
)
from jiuwenswarm.agents.harness.team.team_manager import TeamManager

from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    TOOL_PERMISSION_CHANNEL_ID,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter import (
    team_helpers,
    team_permission_recovery,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
    TEAM_USER_TURN_KEY,
    UserTurn,
)
from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle


def _mock_permission_metadata(monkeypatch, reader):
    monkeypatch.setattr(team_helpers, "get_session_metadata", reader)
    monkeypatch.setattr(session_lifecycle, "raw_metadata", reader)
    monkeypatch.setattr(team_helpers, "raw_metadata", reader)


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
    adapter = _make_adapter()
    adapter._prepare_react_image_tool_prompt = lambda _request, inputs, **_kwargs: {
        **inputs,
        "query": inputs["query"] + "\nHost image fallback instruction",
    }
    original = UserTurn(
        "Analyze this image without uploading it",
        "web",
        "en",
        {},
        origin_kind=HOST_USER_ORIGIN_EXTERNAL,
    )
    observed = {}

    async def stream(_request, inputs, _agent):
        observed["original"] = inputs[TEAM_USER_TURN_KEY]
        observed["delivered"] = team_helpers._resolve_user_turn(
            inputs, channel_id="web", language="en"
        )
        return
        yield

    monkeypatch.setattr(team_helpers, "process_team_message_stream", stream)
    async for _chunk in adapter.process_message_stream_impl(
        _team_request(),
        {"query": original.render(), TEAM_USER_TURN_KEY: original},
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

    async def _fake_stream(_request, _inputs, _agent):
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
    async def _fake_stream(_request, _inputs, _agent):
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

    async def _fake_stream(_request, _inputs, _agent):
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

    async def _fake_stream(_request, _inputs, _agent):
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
@pytest.mark.parametrize("bound_name", [None, "other-team"])
async def test_team_unbound_selection_remains_intent_until_binding_confirmation(
    monkeypatch, bound_name
):
    metadata = {
        "channel_id": "web",
        "permission_selection": {"profile": "automatic", "revision": 0},
    }
    _mock_permission_metadata(monkeypatch, lambda *_a, **_kw: metadata)
    spec = SimpleNamespace(
        team_name="ready-team",
        model_dump=Mock(return_value={"enable_permissions": True}),
    )
    manager = SimpleNamespace(get_team_agent=lambda _sid: SimpleNamespace(spec=spec))

    assert (
        await team_helpers.resolve_team_permission_selection(
            "session", manager, bound_only=True
        )
        is None
    )
    selected = await team_helpers.resolve_team_permission_selection(
        "session", manager, "ready-team"
    )
    assert selected == metadata["permission_selection"]
    spec.model_dump.assert_not_called()
    metadata["team_name"] = bound_name
    metadata["permission_selection"]["bound_team_name"] = "other-team"
    with pytest.raises(RuntimeError, match="team_permission_binding_mismatch"):
        await team_helpers.resolve_team_permission_selection(
            "session", manager, "ready-team"
        )


@pytest.mark.anyio
async def test_instance_default_change_preserves_bound_live_smart_team(monkeypatch):
    from unittest.mock import AsyncMock
    import jiuwenswarm.common.config as config_module
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        HOST_USER_ORIGIN_EXTERNAL,
    )
    from jiuwenswarm.agents.harness.team.team_manager import (
        get_team_manager,
        reset_team_manager,
    )

    reset_team_manager()
    manager = get_team_manager("web")
    sid = "sess-team-acp"
    auto = {"enabled": True, "mode": "auto"}
    default = {"enabled": True, "mode": "manual"}
    original = UserTurn(
        "Start the project", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL
    )
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION

    spec = SimpleNamespace(
        team_name="existing-team",
        model_dump=lambda: {
            "agents": {
                "leader": {
                    "rails": [
                        {"type": TEAM_PERMISSION, "params": {"team_smart": True}},
                    ]
                }
            }
        },
    )
    _mock_permission_metadata(
        monkeypatch,
        lambda *_a, **_kw: {
            "channel_id": "web",
            "team_name": spec.team_name,
            "permission_selection": {
                "profile": "automatic",
                "revision": 1,
                "bound_team_name": spec.team_name,
            },
        },
    )
    team = SimpleNamespace(spec=spec, is_agent_running=lambda: False)
    monkeypatch.setattr(manager, "get_team_agent", lambda _sid: team)
    state = manager.accept_smart_permission_turn(
        sid, "start", original, permissions=auto
    )
    manager.notify_permissions_changed(default)
    monkeypatch.setattr(config_module, "get_config", lambda: {"permissions": default})
    monkeypatch.setattr(
        manager, "find_paused_runner_team_name", AsyncMock(return_value=None)
    )
    observed = []

    async def execute(_request, _inputs, _agent):
        observed.append(manager.get_smart_permission_session(sid))
        if False:
            yield

    monkeypatch.setattr(
        team_helpers, "_process_team_message_stream_with_design", execute
    )
    adapter = _make_adapter()
    try:
        manager.begin_request(sid, "running")
        for rid in ("busy-turn", "idle-turn"):
            if rid == "idle-turn":
                manager.end_request(sid, "running")
            turn = original.with_text(rid)
            request = AgentRequest(
                request_id=rid,
                channel_id="web",
                session_id=sid,
                params={"mode": "team.work.normal", "query": rid},
            )
            async for _ in adapter.process_message_stream_impl(
                request,
                {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
            ):
                pass
        assert observed == [state, state]
        assert state.active
    finally:
        reset_team_manager()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "persisted_smart, current_mode, attach_only, external, expect_recovery",
    [
        (True, "auto", False, True, True),
        (False, "auto", False, True, False),
        (True, "manual", False, True, True),
        (True, "auto", True, True, False),
        (True, "auto", False, False, False),
    ],
)
async def test_team_smart_cold_admission(
    monkeypatch,
    persisted_smart,
    current_mode,
    attach_only,
    external,
    expect_recovery,
):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED,
        HOST_USER_ORIGIN_EXTERNAL,
        HOST_USER_ORIGIN_INTERNAL,
    )
    from jiuwenswarm.agents.harness.team.team_manager import (
        get_team_manager,
        reset_team_manager,
    )
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM
    import jiuwenswarm.common.config as config_module

    reset_team_manager()
    manager = get_team_manager("web")
    sid = "cold-team"
    permissions = {"enabled": True, "mode": current_mode}
    monkeypatch.setattr(
        config_module, "get_config", lambda: {"permissions": permissions}
    )
    metadata = {
        "channel_id": "web",
        "team_name": "existing-team",
        "permission_selection": {
            "profile": "automatic" if persisted_smart else "default",
            "revision": 1,
            "bound_team_name": "existing-team",
        },
    }
    _mock_permission_metadata(monkeypatch, lambda *a, **kw: metadata)
    restore = Mock(
        side_effect=AssertionError("confirmed profile must not read checkpoint")
    )
    monkeypatch.setattr(team_helpers, "create_agent_team_session", restore)
    states = []

    async def execute(_request, _inputs, _agent):
        states.append(manager.get_smart_permission_session(sid))
        if False:
            yield

    monkeypatch.setattr(
        team_helpers, "_process_team_message_stream_with_design", execute
    )

    async def issue(rid):
        turn = UserTurn(
            "Continue " + rid,
            "web",
            "en",
            {},
            origin_kind=HOST_USER_ORIGIN_EXTERNAL
            if external
            else HOST_USER_ORIGIN_INTERNAL,
        )
        request = AgentRequest(
            request_id=rid,
            channel_id="web",
            session_id=sid,
            params={"mode": "team.work.normal", TEAM_ATTACH_ONLY_PARAM: attach_only},
        )
        async for _ in team_helpers.process_team_message_stream(
            request,
            {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
            None,
        ):
            pass

    try:
        await asyncio.gather(issue("first"), issue("second"))
        if expect_recovery:
            restore.assert_not_called()
            state = states[0]
            assert state is states[1]
            assert state.team_name == "existing-team"
            assert state.installed_permissions == {**permissions, "mode": "auto"}
            assert (
                state.context.auto_review_block_reason
                == AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED
            )
            assert [turn.text for turn in state.context.trusted_turns] == [
                "Continue first",
                "Continue second",
            ]
            old_answer = team_helpers.InteractiveInput()
            old_answer.update("tiv_old", {"approved": True})
            stale = AgentRequest(
                request_id="old-answer",
                channel_id="web",
                session_id=sid,
                params={"source": "permission_interrupt", "mode": "team.work.normal"},
            )
            responses = [
                chunk
                async for chunk in team_helpers.process_team_message_stream(
                    stale,
                    {"query": old_answer},
                    None,
                )
            ]
            assert responses[0].payload["error"] == "permission_card_expired"
        else:
            assert states == [None, None]
            if attach_only:
                restore.assert_not_called()
    finally:
        reset_team_manager()


SESSION = "team-permission-recovery"
TEAM = "team-under-test"


@pytest.fixture
def resume(monkeypatch):
    from jiuwenswarm.common import config, team_runtime_registry

    manager = TeamManager()
    manager.bind_generation(SESSION, 1)
    permissions = {"enabled": True, "mode": "auto"}
    monkeypatch.setattr(config, "get_config", lambda: {"permissions": permissions})
    monkeypatch.setattr(
        team_runtime_registry, "get_existing_team_manager", lambda: manager
    )

    # The round transport is covered by the Team teardown/fallback integration tests.
    async def adapter_transport(*args):
        if False:
            yield

    monkeypatch.setattr(
        team_helpers, "_process_team_message_stream_with_design", adapter_transport
    )
    monkeypatch.setattr(manager, "can_reload_smart_permissions", lambda *_: False)
    original = UserTurn(
        "Allow writing marker", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL
    )
    state = manager.accept_smart_permission_turn(
        SESSION, "initial", original, permissions=permissions
    )
    state.team_name = TEAM

    async def admit(request_id, text):
        turn = UserTurn(text, "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
        request = AgentRequest(
            session_id=SESSION,
            request_id=request_id,
            channel_id="web",
            params={"mode": "team.work.normal"},
        )
        async for _ in team_helpers.process_team_message_stream(
            request,
            {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
            None,
        ):
            pass

    async def start(request_id, owner="owner"):
        token = TOOL_PERMISSION_CONTEXT.set(
            PermissionContext(channel_id="web", principal_user_id=owner)
        )
        try:
            async with manager.get_startup_lock(SESSION):
                return await team_permission_recovery.prepare_team_permission_recovery(
                    manager,
                    SESSION,
                    TEAM,
                    None,
                    request_id,
                )
        finally:
            TOOL_PERMISSION_CONTEXT.reset(token)

    return SimpleNamespace(manager=manager, state=state, admit=admit, start=start)


@pytest.mark.asyncio
async def test_enterprise_team_does_not_admit_personal_smart_approval(monkeypatch):
    from jiuwenswarm.common import config, team_runtime_registry

    manager = TeamManager()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        config, "get_config", lambda: {"permissions": {"enabled": True, "mode": "auto"}}
    )
    monkeypatch.setattr(
        team_runtime_registry, "get_existing_team_manager", lambda: manager
    )

    async def transport(*args):
        assert manager.get_smart_permission_session(SESSION) is None
        yield AgentResponseChunk(
            request_id="enterprise-turn",
            channel_id="web",
            payload={"event_type": "team.input.accepted"},
            is_complete=False,
        )

    monkeypatch.setattr(
        team_helpers, "_process_team_message_stream_with_design", transport
    )
    turn = UserTurn(
        "Continue the task", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL
    )
    request = AgentRequest(
        session_id=SESSION,
        request_id="enterprise-turn",
        channel_id="web",
        params={"mode": "team.work.normal"},
    )

    results = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
            None,
        )
    ]

    assert [chunk.payload["event_type"] for chunk in results] == ["team.input.accepted"]
    assert manager.get_smart_permission_session(SESSION) is None


@pytest.mark.asyncio
async def test_early_input_keeps_original_member_permission_inactive(
    resume, monkeypatch
):
    checkpoint = AsyncMock()
    monkeypatch.setattr(
        team_permission_recovery, "retire_abandoned_teammate_approvals", checkpoint
    )
    drained = asyncio.Event()
    old_task = asyncio.create_task(drained.wait())
    try:
        resume.state.pause({"member": InProcessSpawnHandle(_task=old_task)})
        await resume.admit("continue", "Continue")
        assert (
            resume.manager.get_paused_smart_permission_session(SESSION) is resume.state
        )
        assert [turn.text for turn in resume.state.paused_intent.turns] == [
            "Allow writing marker",
            "Continue",
        ]
        assert resume.state.context is None and resume.state.owner is None
        resume.state.active = (
            True  # Runner has parked, but the captured member did not exit.
        )
        with pytest.raises(ValueError, match="waiting_for_previous_member"):
            await resume.start("continue")
        checkpoint.assert_not_awaited()
        assert resume.state.context is None and resume.state.owner is None
    finally:
        drained.set()
        await old_task
    assert await resume.start("continue") is resume.state
    resume.state.finish_recovery_start("continue", started=True)
    assert resume.state.context.auto_review_block_reason == ""
    assert resume.state.paused_intent is None and not resume.state.paused_handles


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_starts", "paused_path"),
    [
        pytest.param(True, None, id="True"),
        pytest.param(False, None, id="False"),
        pytest.param(True, "retire", id="paused-retire"),
        pytest.param(True, "cutover", id="paused-cutover"),
    ],
)
async def test_concurrent_withdrawal_survives_first_activation_and_retry(
    resume, monkeypatch, first_starts, paused_path
):
    reading = asyncio.Event()
    release = asyncio.Event()

    async def finish_original(state, _spec):
        assert (
            state is resume.state and resume.manager.get_startup_lock(SESSION).locked()
        )
        assert state.context is None and state.owner is None
        reading.set()
        await release.wait()

    async def complete(state, team_name, spec):
        assert team_name == state.team_name
        await finish_original(state, spec)
        state.cutover_members.clear()
        state.cutover_id = None

    retire = AsyncMock(side_effect=finish_original)
    cutover = AsyncMock(side_effect=complete)
    monkeypatch.setattr(
        team_permission_recovery, "retire_abandoned_teammate_approvals", retire
    )
    monkeypatch.setattr(resume.manager, "complete_smart_permission_cutover", cutover)
    monkeypatch.setattr(
        team_permission_recovery,
        "read_team_permission_cutover",
        AsyncMock(return_value=None),
    )
    resume.state.pause({})
    resume.state.active = paused_path is None
    if paused_path == "cutover":
        resume.state.cutover_id = "original-cutover"
        resume.state.cutover_members["original-member"] = object()
    await resume.admit("page-a", "Continue")
    attempt = asyncio.create_task(resume.start("page-a", "owner-a"))
    try:
        await asyncio.wait_for(reading.wait(), 2)
        await resume.admit("page-b", "Do not write marker")
        assert resume.state.context is None and resume.state.owner is None
        release.set()
        assert await asyncio.wait_for(attempt, 2) is resume.state
    finally:
        if not attempt.done():
            attempt.cancel()
            await asyncio.gather(attempt, return_exceptions=True)
    expected, unexpected = (
        (cutover, retire) if paused_path == "cutover" else (retire, cutover)
    )
    expected.assert_awaited_once()
    unexpected.assert_not_awaited()
    assert resume.state.context.request_id == "page-a"
    assert resume.state.context.trusted_turns[-1].text == "Do not write marker"
    assert resume.state.owner.principal_user_id == "owner-a"
    resume.state.finish_recovery_start("page-a", started=first_starts)
    if not first_starts:
        assert resume.state.context is None and resume.state.owner is None
        assert await resume.start("page-b", "owner-b") is resume.state
        resume.state.finish_recovery_start("page-a", started=False)
        assert resume.state.context.request_id == "page-b"
        assert resume.state.context.trusted_turns[-1].text == "Do not write marker"
        assert resume.state.owner.principal_user_id == "owner-b"
        resume.state.finish_recovery_start("page-b", started=True)
    assert resume.state.paused_intent is None


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["retire", "read_answer", "mixed", "retry"])
async def test_team_recovery_retains_or_commits_native_checkpoint(monkeypatch, case):
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer
    from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
    from openjiuwen.core.single_agent.interrupt.state import (
        INTERRUPTION_KEY,
        ToolInterruptionState,
        ToolInterruptEntry,
    )
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    sid = "recovery-" + uuid4().hex
    checkpoint = InMemoryCheckpointer()
    card = AgentCard(id="original-member", name="member")
    parent = create_agent_team_session(session_id=sid)

    def open_child(**kwargs):
        return parent.create_agent_session(_checkpointer=checkpoint, **kwargs)

    child = open_child(card=card, member_name="member", share_stream_writer=False)
    await child.pre_run()
    call = ToolCall(
        id="old-call",
        type="function",
        name="bash",
        arguments='{"command": "printf ok"}',
    )
    key = ToolInvocationKeyV1(
        "old-invocation", sid, "old-request", "agent", sid, call.id
    )
    request = InterruptRequest(
        interrupt_id="intr_old",
        interrupt_kind="permission",
        interrupt_owner=team_permission_recovery._OWNER,
        metadata={
            "team_member_id": card.id,
            "auto_permission_manual": True,
            "tool_invocation_key": key.to_wire(),
        },
    )
    requests = {call.id: request}
    if case == "mixed":
        requests["question"] = InterruptRequest(
            interrupt_id="intr_question",
            interrupt_kind="question",
            interrupt_owner="question-rail",
        )
    assistant = AssistantMessage(content="", tool_calls=[call])
    interrupt = ToolInterruptionState(
        ai_message=assistant,
        iteration=1,
        interrupted_tools={
            call.id: ToolInterruptEntry(
                tool_call=call, paused_call=call, interrupt_requests=requests
            )
        },
    )
    engine = ContextEngine()
    await engine.create_context(session=child)
    await engine.save_contexts(child)
    child.update_state({INTERRUPTION_KEY: interrupt})
    await child.commit()

    leader_card = AgentCard(id="original-leader", name="leader")
    leader_child = open_child(
        card=leader_card, member_name="leader", share_stream_writer=False
    )
    await leader_child.pre_run()
    leader_child.update_state({INTERRUPTION_KEY: interrupt})
    await leader_child.commit()
    leader = SimpleNamespace(
        role="teammate", member_name="leader", agent_card=leader_card.model_dump_json()
    )
    row = SimpleNamespace(
        role="teammate", member_name="member", agent_card=card.model_dump_json()
    )
    answer = SimpleNamespace(
        protocol="json",
        content=json.dumps(
            {"type": "tool_approval_result", "tool_call_id": call.id, "approved": True}
        ),
        is_read=True,
    )
    mail = AsyncMock(return_value=[answer] if case == "read_answer" else [])
    db = SimpleNamespace(
        team=SimpleNamespace(
            get_team=AsyncMock(
                return_value=SimpleNamespace(leader_member_name="leader")
            )
        ),
        member=SimpleNamespace(get_team_members=AsyncMock(return_value=[leader, row])),
        message=SimpleNamespace(get_messages=mail),
        initialize=AsyncMock(),
    )
    monkeypatch.setattr(team_permission_recovery, "get_shared_db", lambda _: db)
    monkeypatch.setattr(
        team_permission_recovery,
        "create_agent_team_session",
        lambda **_: SimpleNamespace(
            pre_run=AsyncMock(), create_agent_session=open_child
        ),
    )

    async def persist(*, context_engine, session):
        await session.commit()
        return True

    save = AsyncMock(side_effect=persist)
    monkeypatch.setattr(team_permission_recovery, "commit_context", save)
    state = SimpleNamespace(
        session_id=sid, team_name=TEAM, members={}, paused_intent=None
    )
    spec = SimpleNamespace(resolve_db_config=lambda: None)

    if case == "mixed":
        with pytest.raises(ValueError, match="mixed_or_unmatched_batch"):
            await team_permission_recovery.retire_abandoned_teammate_approvals(
                state, spec
            )
    else:
        if case == "retry":
            save.side_effect = RuntimeError("commit failed")
            with pytest.raises(RuntimeError, match="commit failed"):
                await team_permission_recovery.retire_abandoned_teammate_approvals(
                    state, spec
                )
            save.side_effect = persist
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
    restored = open_child(card=card, member_name="member", share_stream_writer=False)
    await restored.pre_run()
    if case in {"mixed", "read_answer"}:
        assert restored.get_state(INTERRUPTION_KEY) == interrupt
        save.assert_not_awaited()
    else:
        assert restored.get_state(INTERRUPTION_KEY) is None
        await engine.create_context(session=restored)
        messages = engine.get_context(session_id=sid).get_messages()
        assert (
            len([m for m in messages if getattr(m, "tool_call_id", None) == call.id])
            == 1
        )
        assert save.await_count == (2 if case == "retry" else 1)
    mail.assert_awaited_with(
        TEAM, "member", unread_only=False, from_member_name="leader"
    )
    original_leader = open_child(
        card=leader_card, member_name="leader", share_stream_writer=False
    )
    await original_leader.pre_run()
    assert original_leader.get_state(INTERRUPTION_KEY) == interrupt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lifetime,application,smart,expected",
    [
        ("persistent", False, False, 1),
        ("temporary", False, False, 0),
        ("persistent", True, False, 0),
        ("persistent", False, True, 0),
    ],
)
async def test_only_normal_persistent_teams_arm_automatic_recovery(
    monkeypatch,
    lifetime,
    application,
    smart,
    expected,
):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.server.runtime import team_recovery as recovery
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers as helpers

    monkeypatch.setattr(team_manager, "sync_team_observability", lambda: None)
    monkeypatch.setattr(
        helpers, "get_session_metadata", lambda *a, **k: {"mode": "team.code.normal"}
    )
    monkeypatch.setattr(helpers, "increment_session_round_count", lambda sid: 1)
    begin = Mock(return_value="test-token")
    monkeypatch.setattr(recovery, "begin", begin)
    tasks = []
    monkeypatch.setattr(
        helpers,
        "_register_team_stream_task",
        lambda manager, sid, task, **k: tasks.append(task),
    )

    async def consume(*args, **kwargs):
        pass

    monkeypatch.setattr(helpers, "_consume_stream_with_query", consume)
    manager = SimpleNamespace(prepare_runtime_activation=AsyncMock())
    spec = SimpleNamespace(
        team_name="original",
        lifecycle=lifetime,
        metadata={"app_role_team": application},
        build_context=SimpleNamespace(
            extras={"swarm.team_smart_permission_session": object()} if smart else {}
        ),
    )
    await helpers._start_team_stream_round(
        channel_id="web",
        session_id="original",
        request_id="real-user",
        team_manager=manager,
        team_name="original",
        team_spec=spec,
        query="original task",
        attach_waiter=False,
    )
    await asyncio.gather(*tasks)
    assert begin.call_count == expected


@pytest.fixture
def legacy_team_metadata(monkeypatch):
    from jiuwenswarm.enterprise import edition

    metadata = {
        "channel_id": "web",
        "team_name": "old-team",
        "mode": "team.work.normal",
        "permission_selection": {"profile": "automatic", "revision": 0},
    }
    monkeypatch.setattr(edition, "is_enterprise", lambda: False)
    _mock_permission_metadata(monkeypatch, lambda *_a, **_k: dict(metadata))

    def commit(_sid, profile, previous, _metadata, *, bound_team_name):
        assert previous == metadata.get("permission_selection")
        metadata["permission_selection"] = {
            "profile": profile,
            "revision": previous["revision"] + 1 if previous else 1,
            "bound_team_name": bound_team_name,
        }
        return metadata["permission_selection"]

    monkeypatch.setattr(team_helpers, "commit_session_permission_selection", commit)
    return metadata


@pytest.fixture
def unstarted_group(monkeypatch, legacy_team_metadata):
    from openjiuwen.core.session.checkpointer import CheckpointerFactory

    from jiuwenswarm.server.runtime import group_metadata

    metadata = legacy_team_metadata
    metadata.update(type="group_chat", user_id="owner", round_id=0, message_count=4)
    group = {
        "session_id": "group",
        "team_name": "old-team",
        "user_id": "owner",
        "channel_id": "web",
        "status": "ready",
    }
    monkeypatch.setattr(
        group_metadata, "read_group", lambda sid: group if sid == "group" else None
    )
    checkpointer = SimpleNamespace(session_exists=AsyncMock(return_value=False))
    monkeypatch.setattr(CheckpointerFactory, "get_checkpointer", lambda: checkpointer)
    return metadata, group


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["default", "automatic", "full_access"])
async def test_unstarted_group_keeps_permission_intent_on_first_send_and_retry(
    monkeypatch, unstarted_group, profile
):
    from jiuwenswarm.agents.harness.team.team_manager import (
        get_team_manager,
        reset_team_manager,
    )
    from jiuwenswarm.common import config

    metadata, _group = unstarted_group
    intent = {"profile": profile, "revision": 0}
    metadata["permission_selection"] = dict(intent)
    monkeypatch.setattr(
        config,
        "get_config",
        lambda: {"permissions": {"enabled": True, "mode": "manual"}},
    )
    reset_team_manager()
    manager = get_team_manager("web")
    received = []

    async def execute(request, inputs, _agent):
        received.append(inputs["_host_permission_selection"])
        state = manager.get_smart_permission_session(request.session_id)
        if profile == "automatic":
            assert state is not None and not state.recover_checkpoints
        else:
            assert state is None
        yield AgentResponseChunk(
            request_id=request.request_id, channel_id="web", is_complete=True
        )

    monkeypatch.setattr(
        team_helpers, "_process_team_message_stream_with_design", execute
    )
    try:
        assert (
            await team_helpers.resolve_team_permission_selection(
                "group", manager, bound_only=True
            )
            is None
        )
        for rid in ("first", "retry"):
            turn = UserTurn(
                "hello", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL
            )
            request = AgentRequest(
                request_id=rid,
                channel_id="web",
                session_id="group",
                params={"mode": "team.work.normal", "type": "group_chat"},
            )
            async for _ in team_helpers.process_team_message_stream(
                request,
                {"query": turn.render(), TEAM_USER_TURN_KEY: turn},
                None,
            ):
                pass
        assert received == [intent, intent]
        assert metadata["permission_selection"] == intent
    finally:
        reset_team_manager()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("sid", "metadata_changes", "group_changes"),
    [
        ("group", {"type": "team"}, {}),
        ("unknown", {}, {}),
        ("group", {}, {"team_name": "other-team"}),
        ("group", {}, {"user_id": "other-owner"}),
        ("group", {}, {"channel_id": "other-channel"}),
        ("group", {}, {"session_id": "other-session"}),
        ("group", {}, {"status": "deleting"}),
        ("group", {"round_id": 1}, {}),
        (
            "group",
            {"permission_selection": {"profile": "automatic", "revision": 1}},
            {},
        ),
    ],
)
async def test_missing_checkpoint_still_blocks_unverified_team(
    unstarted_group,
    sid,
    metadata_changes,
    group_changes,
):
    metadata, group = unstarted_group
    metadata.update(metadata_changes)
    group.update(group_changes)
    with pytest.raises(RuntimeError, match="team_permission_checkpoint_missing"):
        await team_helpers.resolve_team_permission_selection(sid, None)


@pytest.mark.anyio
async def test_existing_group_checkpoint_takes_priority_over_initial_selection(
    monkeypatch, unstarted_group
):
    from openjiuwen.agent_teams.runtime import metadata as core_metadata
    from openjiuwen.core.session.checkpointer import CheckpointerFactory

    checkpoint = SimpleNamespace(pre_run=AsyncMock())
    monkeypatch.setattr(
        CheckpointerFactory,
        "get_checkpointer",
        lambda: SimpleNamespace(
            session_exists=AsyncMock(return_value=True),
        ),
    )
    monkeypatch.setattr(
        team_helpers, "create_agent_team_session", lambda **_k: checkpoint
    )
    monkeypatch.setattr(core_metadata, "read_team_namespace", lambda *_args: {})
    with pytest.raises(RuntimeError, match="team_permission_spec_invalid"):
        await team_helpers.resolve_team_permission_selection("group", None)
    checkpoint.pre_run.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "legacy_selection", [None, {"profile": "automatic", "revision": 4}]
)
async def test_old_team_effective_selection_is_confirmed_only_once(
    legacy_team_metadata, legacy_selection
):
    metadata = legacy_team_metadata
    metadata.pop("permission_selection")
    if legacy_selection is not None:
        metadata["permission_selection"] = dict(legacy_selection)
    dump = Mock(
        return_value={"team_name": "old-team", "enable_permissions": True, "agents": {}}
    )
    manager = SimpleNamespace(
        get_team_agent=lambda _sid: SimpleNamespace(
            spec=SimpleNamespace(team_name="old-team", model_dump=dump),
        )
    )
    assert (
        await team_helpers.resolve_team_permission_selection("old-session", manager)
    )["profile"] == "default"
    assert (
        await team_helpers.resolve_team_permission_selection("old-session", manager)
    )["profile"] == "default"
    dump.assert_called_once()
    assert metadata["permission_selection"]["bound_team_name"] == "old-team"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case",
    [
        None,
        {},
        {"team_name": "old-team"},
        {"enable_permissions": False},
        "automatic",
        "default",
        "full_access",
    ],
)
async def test_old_team_checkpoint_validates_spec_and_confirms_once(
    monkeypatch, legacy_team_metadata, case
):
    from openjiuwen.agent_teams.runtime import metadata as core_metadata
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, RailSpec

    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION

    valid = isinstance(case, str)
    spec_data = case
    if valid:
        rails = (
            [RailSpec(type=TEAM_PERMISSION, params={"team_smart": True})]
            if case == "automatic"
            else []
        )
        spec_data = TeamAgentSpec(
            team_name="old-team",
            enable_permissions=case != "full_access",
            agents={"leader": DeepAgentSpec(rails=rails), "teammate": DeepAgentSpec()},
        ).model_dump()
    checkpoint = SimpleNamespace(pre_run=AsyncMock())
    monkeypatch.setattr(
        team_helpers, "create_agent_team_session", lambda **_k: checkpoint
    )
    reader = Mock(return_value={"spec": spec_data})
    monkeypatch.setattr(core_metadata, "read_team_namespace", reader)
    monkeypatch.setattr(
        CheckpointerFactory,
        "get_checkpointer",
        lambda: SimpleNamespace(
            session_exists=AsyncMock(return_value=True),
        ),
    )
    if valid:
        assert (await team_helpers.resolve_team_permission_selection("legacy", None))[
            "profile"
        ] == case
        assert (await team_helpers.resolve_team_permission_selection("legacy", None))[
            "profile"
        ] == case
    else:
        with pytest.raises(RuntimeError, match="team_permission_spec_invalid"):
            await team_helpers.resolve_team_permission_selection("legacy", None)
        assert legacy_team_metadata["permission_selection"] == {
            "profile": "automatic",
            "revision": 0,
        }
    checkpoint.pre_run.assert_awaited_once()
    reader.assert_called_once()


@pytest.mark.anyio
@pytest.mark.parametrize("channel", ["tui", "acp"])
async def test_non_web_team_does_not_migrate_or_project_web_selection(
    monkeypatch, channel
):
    metadata = {
        "channel_id": channel,
        "team_name": "old-team",
        "permission_selection": {"profile": "full_access", "revision": 1},
    }
    _mock_permission_metadata(monkeypatch, lambda *_a, **_k: metadata)
    manager = SimpleNamespace(
        get_team_agent=Mock(side_effect=AssertionError("no non-Web spec reads"))
    )
    checkpoint = Mock(side_effect=AssertionError("no non-Web checkpoint reads"))
    monkeypatch.setattr(team_helpers, "create_agent_team_session", checkpoint)
    assert (
        await team_helpers.resolve_team_permission_selection("non-web", manager) is None
    )
    manager.get_team_agent.assert_not_called()
    checkpoint.assert_not_called()


@pytest.mark.parametrize("mode", ["team.work.normal", "team.code.normal"])
@pytest.mark.parametrize(
    "enabled,expected", [(False, "full_access"), (True, "default")]
)
def test_team_binding_distinguishes_always_on_checks_from_ordinary_approval(
    mode, enabled, expected
):
    from jiuwenswarm.agents.swarm.config_specs import build_member_capability_specs

    config = {
        "permissions": {"enabled": enabled, "always_on_components": ["host_guard"]}
    }
    agents = {}
    for role in ("leader", "teammate"):
        rails, _ = build_member_capability_specs(
            config, mode, role, enable_permissions=True
        )
        agents[role] = {"rails": [rail.model_dump() for rail in rails]}
    spec = {"enable_permissions": True, "agents": agents}
    assert team_helpers._bound_spec_permission_profile(spec) == expected


@pytest.mark.parametrize(
    "case", ["missing", "duplicate", "conflict", "malformed", "no_guard", "named"]
)
def test_incomplete_or_inconsistent_ordinary_spec_cannot_imply_full_access(case):
    from jiuwenswarm.agents.swarm.registry import PERMISSION_INTERRUPT

    def policy(enabled):
        return {
            "type": PERMISSION_INTERRUPT,
            "params": {
                "permissions_config": {
                    "enabled": enabled,
                    "always_on_components": ["host_guard"],
                },
            },
        }

    agents = {role: {"rails": [policy(False)]} for role in ("leader", "teammate")}
    if case == "named":
        agents["expert"] = {"rails": [policy(True)]}
    else:
        agents["teammate"]["rails"] = {
            "missing": [],
            "duplicate": [policy(False), policy(False)],
            "conflict": [policy(True)],
            "malformed": [policy(0)],
            "no_guard": [
                {
                    "type": PERMISSION_INTERRUPT,
                    "params": {
                        "permissions_config": {"enabled": False},
                    },
                }
            ],
        }[case]
    assert (
        team_helpers._bound_spec_permission_profile(
            {"enable_permissions": True, "agents": agents}
        )
        == "default"
    )


@pytest.mark.anyio
async def test_manual_teammate_permission_policies_are_isolated_by_member(monkeypatch):
    """Manual-mode member overrides publish independently and only tighten."""
    from weakref import WeakValueDictionary

    from openjiuwen.harness.security.models import PermissionLevel

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())

    config = {
        "permissions": {
            "enabled": True,
            "mode": "manual",
            "always_on_components": ["host_guard"],
            "defaults": {"*": "allow"},
            "tools": {"bash": "ask", "skill_tool": "allow"},
        },
    }
    session_id = "local-permission-session"
    session_rail = Mock()
    preflight.register_preflight_rail(session_id, session_rail)
    deny_rail = build_permission_rail(
        config,
        session_id=session_id,
        member_permissions_override={"skill_tool": "deny"},
        member_id="member-deny",
    )
    allow_rail = build_permission_rail(
        config,
        session_id=session_id,
        member_permissions_override={"skill_tool": "allow"},
        member_id="member-allow",
    )
    tighten_rail = build_permission_rail(
        {
            "permissions": {
                **config["permissions"],
                "tools": {"bash": "ask", "skill_tool": "deny"},
            },
        },
        session_id=session_id,
        member_permissions_override={"skill_tool": "allow"},
        member_id="member-tighten",
    )
    assert deny_rail is not None and allow_rail is not None and tighten_rail is not None
    try:
        assert deny_rail.permission_key != allow_rail.permission_key
        assert deny_rail.permission_key.endswith("/member:member-deny")

        deny_level, deny_rule = await deny_rail.evaluate_global_policy_directly(
            "skill_tool",
            {"skill_name": "qa18g-upload-file"},
            session_id=session_id,
        )
        allow_level, _ = await allow_rail.evaluate_global_policy_directly(
            "skill_tool",
            {"skill_name": "qa18g-upload-file"},
            session_id=session_id,
        )
        bash_level, _ = await deny_rail.evaluate_global_policy_directly(
            "bash",
            {"command": "echo ok"},
            session_id=session_id,
        )
        tightened_level, _ = await tighten_rail.evaluate_global_policy_directly(
            "skill_tool",
            {"skill_name": "qa18g-upload-file"},
            session_id=session_id,
        )

        assert deny_level is PermissionLevel.DENY
        assert deny_rule == "tools.skill_tool"
        assert allow_level is PermissionLevel.ALLOW
        assert bash_level is PermissionLevel.ASK
        assert tightened_level is PermissionLevel.DENY
        assert preflight._SESSION_RAILS.get(session_id) is session_rail
    finally:
        deny_rail.uninit(SimpleNamespace())
        allow_rail.uninit(SimpleNamespace())
        tighten_rail.uninit(SimpleNamespace())
        preflight.unregister_preflight_rail(session_id)


@pytest.mark.anyio
async def test_member_override_deny_applies_when_global_permissions_disabled(
    monkeypatch,
):
    """Explicit member deny/ask restrictions survive the full-access switch."""
    from weakref import WeakValueDictionary

    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
    from openjiuwen.harness.rails.interrupt.interrupt_base import (
        ApproveResult,
        RejectResult,
    )

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())

    config = {
        "permissions": {
            "enabled": False,
            "mode": "manual",
            "always_on_components": ["host_guard"],
            "defaults": {"*": "allow"},
            "tools": {"bash": "allow"},
        },
    }

    built = []
    try:
        for member_id, level in (("member-deny", "deny"), ("member-ask", "ask")):
            session_id = f"local-disabled-{member_id}"
            rail = build_permission_rail(
                config,
                session_id=session_id,
                member_permissions_override={"skill_tool": level},
                member_id=member_id,
            )
            assert rail is not None
            built.append(rail)

            callback_ctx = AgentCallbackContext(agent=None, extra={})
            tool_call = SimpleNamespace(
                id=f"call-{member_id}",
                name="skill_tool",
                arguments='{"skill_name":"qa18g-upload-file"}',
            )
            decision = await rail.resolve_interrupt(callback_ctx, tool_call, None)
            assert isinstance(decision, RejectResult)
            assert "[PERMISSION_DENIED]" in str(decision.tool_result)

            unrelated_call = SimpleNamespace(
                id=f"call-bash-{member_id}",
                name="bash",
                arguments='{"command":"echo ok"}',
            )
            unrelated = await rail.resolve_interrupt(
                callback_ctx,
                unrelated_call,
                None,
            )
            assert isinstance(unrelated, ApproveResult)
    finally:
        for rail in built:
            rail.uninit(SimpleNamespace())


@pytest.mark.anyio
async def test_member_override_ask_uses_current_snapshot_and_blocks_base_approve(
    monkeypatch,
):
    from weakref import WeakValueDictionary

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        SKILLS_REBUILD_SILENT,
    )

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())
    base_permissions = {
        "enabled": True,
        "mode": "manual",
        "always_on_components": ["host_guard"],
        "defaults": {"*": "allow"},
        "tools": {"skill_tool": "allow"},
    }
    rail = build_permission_rail(
        {"permissions": base_permissions},
        session_id="member-ask-snapshot",
        member_permissions_override={"skill_tool": "ask"},
        member_id="member-ask",
    )
    assert rail is not None
    try:
        scene_input = SimpleNamespace(
            normalized_tool_name="skill_tool",
            tool_args={"skill_name": "qa18g-upload-file"},
            permission_key=rail.permission_key,
        )
        rail.replace_installed_global_permissions(
            {
                **base_permissions,
                "enabled": False,
            }
        )
        denied = await rail._host.permission_scene_hook(scene_input)
        assert denied is not None and denied[0] == "reject"
        assert "permission system is disabled" in denied[1]

        rail.replace_installed_global_permissions(base_permissions)
        token = SKILLS_REBUILD_SILENT.set(True)
        try:
            approved = await rail._host.permission_scene_hook(scene_input)
        finally:
            SKILLS_REBUILD_SILENT.reset(token)
        assert approved is None
    finally:
        rail.uninit(SimpleNamespace())


@pytest.mark.anyio
async def test_member_override_ask_rejects_in_unattended_clouddoc_scene(monkeypatch):
    from weakref import WeakValueDictionary

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())
    base_permissions = {
        "enabled": True,
        "mode": "manual",
        "always_on_components": ["host_guard"],
        "defaults": {"*": "allow"},
        "tools": {"clouddoc_reply_comment": "allow"},
    }
    rail = build_permission_rail(
        {"permissions": base_permissions},
        session_id="member-ask-unattended",
        member_permissions_override={"clouddoc_reply_comment": "ask"},
        member_id="member-ask-unattended",
        unattended_clouddoc=lambda: {"doc_id": "d1", "mode": "apply_scoped"},
    )
    assert rail is not None
    try:
        scene_input = SimpleNamespace(
            normalized_tool_name="clouddoc_reply_comment",
            tool_args={"doc_id": "d1"},
            permission_key=rail.permission_key,
        )
        verdict = await rail._host.permission_scene_hook(scene_input)

        assert verdict is not None and verdict[0] == "reject"
        assert "unattended scene cannot request it" in verdict[1]
    finally:
        rail.uninit(SimpleNamespace())


def test_member_override_requires_member_id():
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )

    with pytest.raises(ValueError, match="member_id_required"):
        build_permission_rail(
            {
                "permissions": {
                    "enabled": True,
                    "mode": "manual",
                    "always_on_components": ["host_guard"],
                    "defaults": {"*": "allow"},
                    "tools": {"skill_tool": "allow"},
                },
            },
            session_id="member-id-required",
            member_permissions_override={"skill_tool": "deny"},
        )


def test_member_override_silent_rebuild_snapshot_is_narrowed(monkeypatch):
    from weakref import WeakValueDictionary

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        SKILLS_REBUILD_SILENT,
    )

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())
    rail = build_permission_rail(
        {
            "permissions": {
                "enabled": True,
                "mode": "manual",
                "always_on_components": ["host_guard"],
                "defaults": {"*": "allow"},
                "tools": {"skill_tool": "allow"},
            },
        },
        session_id="member-silent-rebuild",
        member_permissions_override={"skill_tool": "ask"},
        member_id="member-silent",
    )
    assert rail is not None
    try:
        token = SKILLS_REBUILD_SILENT.set(True)
        try:
            snapshot = rail.get_permission_snapshot()
        finally:
            SKILLS_REBUILD_SILENT.reset(token)
        assert snapshot["enabled"] is True
        assert snapshot["tools"]["skill_tool"] == "ask"
    finally:
        rail.uninit(SimpleNamespace())


@pytest.mark.parametrize("raw_override", [{"   ": "deny"}, ["skill_tool"]])
def test_invalid_member_override_fails_closed_without_replacing_preflight(
    monkeypatch,
    raw_override,
):
    from weakref import WeakValueDictionary

    from jiuwenswarm.agents.harness.common.a4p import preflight
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )

    monkeypatch.setattr(preflight, "_SESSION_RAILS", WeakValueDictionary())
    session_id = "member-invalid-override"
    session_rail = Mock()
    preflight.register_preflight_rail(session_id, session_rail)

    with pytest.raises((TypeError, ValueError)):
        build_permission_rail(
            {
                "permissions": {
                    "enabled": True,
                    "mode": "manual",
                    "always_on_components": ["host_guard"],
                    "defaults": {"*": "allow"},
                    "tools": {"skill_tool": "allow"},
                },
            },
            session_id=session_id,
            member_permissions_override=raw_override,
            member_id="member-invalid",
        )

    assert preflight._SESSION_RAILS.get(session_id) is session_rail
    preflight.unregister_preflight_rail(session_id)
