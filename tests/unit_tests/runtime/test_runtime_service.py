# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
    SessionRunAdmission,
)
from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime import AgentRuntime, RuntimeStateError
from jiuwenswarm.runtime import service as runtime_service_module
from jiuwenswarm.runtime.app_role import validate_app_role_request
from jiuwenswarm.runtime.context import (
    get_current_agent_manager,
    get_current_runtime,
    get_runtime_context,
)
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.plan import PlanModeController, PlanStateResult
from jiuwenswarm.runtime.request import prepare_chat_turn
from jiuwenswarm.runtime.session_input import SessionInputRejectedError
from jiuwenswarm.runtime.session.model import (
    TEAM_ATTACH_ONLY_PARAM,
    TEAM_EXECUTION_CONTEXT_METADATA_KEY,
    CancelExecutionResult,
    RuntimeSessionState,
    SessionCloseTimeoutError,
    SessionExecutionState,
    SessionWorkKind,
    TeamExecutionContext,
    TeamExecutionDetails,
    TeamWaiterKind,
)
from jiuwenswarm.runtime.session_provisioner import (
    SessionCreateResult,
    SessionDescriptor,
    SessionForkInput,
    SessionForkResult,
    SessionProvisionCommitTiming,
    SessionProvisionState,
    SessionSwitchResult,
)
from jiuwenswarm.common import paths

test_logger = logging.getLogger("tests.runtime_service")


def _reset_checkpointer_globals() -> None:
    from jiuwenswarm.runtime import checkpointer

    checkpointer._shared_checkpointer = None
    checkpointer._PERSISTENT_CHECKPOINTER_READY = False
    checkpointer._shared_engine = None
    checkpointer._shared_engine_kind = None


@pytest.fixture(autouse=True)
def _reset_shared_checkpointer_state():
    """Reset runtime.checkpointer module globals leaked by per-test stubs.

    ``ensure_persistent_checkpointer()`` stores ``CheckpointerFactory.create()``'s
    return value into the module-level ``_shared_checkpointer``. Tests that patch
    ``create`` with a plain-object stub leak that stub past monkeypatch teardown
    (plain module-global writes are not tracked by monkeypatch), and any later
    ``ensure`` call while ``_PERSISTENT_CHECKPOINTER_READY`` is still truthy
    installs the stub via ``set_default_checkpointer`` — cascading
    ``'object' object has no attribute 'pre_agent_execute'`` into unrelated
    tests sharing the same xdist worker. Earlier files (e.g.
    ``test_checkpoint_journal.py``) leak the same way, so the reset runs on
    both setup and teardown: every test in this file starts from a clean state
    regardless of what previous files left behind on the worker.
    """
    _reset_checkpointer_globals()
    yield
    _reset_checkpointer_globals()


async def _collect_events(stream) -> list[RuntimeEvent]:
    return [event async for event in stream]


async def _wait_for_runtime_entry(
    entered: asyncio.Event,
    task: asyncio.Task[Any],
    *,
    timeout: float = 10,
) -> None:
    """Keep the entry deadline without hiding an already failed request."""
    waiter = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait(
            (waiter, task), timeout=timeout, return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            task.result()
        if entered.is_set():
            return
        if task in done:
            raise AssertionError("Runtime request completed before entering execution")
        current = asyncio.current_task()
        for pending in asyncio.all_tasks():
            if pending is not current:
                pending.print_stack()
        unit = "second" if timeout == 1 else "seconds"
        raise TimeoutError(
            f"Runtime request did not enter execution within {timeout:g} {unit}"
        )
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.parametrize("outcome", ["error", "completed"])
async def test_runtime_entry_wait_reports_early_request_completion(outcome):
    async def complete():
        if outcome == "error":
            raise RuntimeError("request preparation failed")

    task = asyncio.create_task(complete())
    expected = RuntimeError if outcome == "error" else AssertionError
    message = "request preparation failed" if outcome == "error" else "before entering execution"
    with pytest.raises(expected, match=message):
        await _wait_for_runtime_entry(asyncio.Event(), task)
    assert task.done()


async def test_runtime_entry_wait_keeps_pending_request_owned_by_caller():
    entered, release = asyncio.Event(), asyncio.Event()

    async def execute():
        entered.set()
        await release.wait()

    task = asyncio.create_task(execute())
    try:
        await _wait_for_runtime_entry(entered, task)
        assert not task.done()
    finally:
        release.set()
        await task


async def test_runtime_entry_wait_retains_deadline_without_cancelling_request():
    task = asyncio.create_task(asyncio.Event().wait())
    try:
        with pytest.raises(TimeoutError, match="within 1 second"):
            await _wait_for_runtime_entry(asyncio.Event(), task, timeout=1)
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("metadata", [
    {"execution_profile": "app_role"},
    {"npc_session": True},
])
@pytest.mark.asyncio
async def test_swarm_cannot_send_chat_to_npc(monkeypatch, streaming, metadata):
    load_metadata = MagicMock(return_value={"mode": "agent.work.normal", "work_mode": "work", **metadata})
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        load_metadata,
    )
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    runtime._ensure_session_registered = AsyncMock()
    request = AgentRequest(
        request_id="attempt", session_id="app-npc", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=streaming,
        params={"chat_surface": "swarm", "query": "hello"},
    )
    events = await _collect_events(runtime.stream(request)) if streaming else await runtime.invoke(request)
    assert len(events) == 1
    assert events[0].payload["code"] == "NPC_SESSION_READ_ONLY"
    assert events[0].is_complete and not events[0].ok
    runtime._ensure_session_registered.assert_not_awaited()
    load_metadata.assert_called_once()


@pytest.mark.parametrize("edition, readonly", [("enterprise", True), ("personal", False)])
def test_asset_listing_is_readonly_on_enterprise_session_restore(monkeypatch, edition, readonly):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    request = AgentRequest(
        request_id="list-assets", channel_id="web", session_id="restored-session",
        req_method=ReqMethod.SESSION_ASSETS_LIST, params={},
    )
    assert AgentRuntime._is_readonly_session_request(request) is readonly
    request.req_method = ReqMethod.SESSION_ASSETS_REGISTER
    assert not AgentRuntime._is_readonly_session_request(request)


def _equipment_request(**params: Any) -> AgentRequest:
    return AgentRequest(
        request_id="equipment", session_id="fresh-session", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"query": "hello", **params},
    )


@pytest.fixture
def equipment_ports(monkeypatch):
    """Patch the disk-backed equipment reads and writes the restore relies on."""
    metadata = "jiuwenswarm.server.runtime.session.session_metadata"
    ports = SimpleNamespace(
        snapshot=MagicMock(return_value={}),
        defaults=MagicMock(return_value=[]),
        save=MagicMock(),
    )
    monkeypatch.setattr(f"{metadata}.get_session_equipment", ports.snapshot)
    monkeypatch.setattr("jiuwenswarm.common.config.get_default_equipment_mcp_names", ports.defaults)
    monkeypatch.setattr(f"{metadata}.save_session_equipment", ports.save)
    return ports


@pytest.mark.asyncio
async def test_chat_send_seeds_default_equipment_for_fresh_session(equipment_ports) -> None:
    """A fresh Session gets the global default MCP set and its snapshot is written once."""
    equipment_ports.defaults.return_value = ["docs", "search"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request()

    await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == ["docs", "search"]
    equipment_ports.save.assert_called_once_with(
        "fresh-session", agent_template_name=None, plugin_names=None, mcp=["docs", "search"],
    )


@pytest.mark.asyncio
async def test_chat_send_backfills_saved_equipment_without_reseeding_or_repersisting(equipment_ports) -> None:
    """A Session that already persisted a selection keeps it and is not written again."""
    equipment_ports.snapshot.return_value = {"mcp": ["saved"], "plugin_names": ["notes"]}
    equipment_ports.defaults.return_value = ["docs"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request()

    await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == ["saved"]
    assert request.params["plugin_names"] == ["notes"]
    equipment_ports.defaults.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.asyncio
async def test_chat_send_leaves_explicit_equipment_selection_to_the_mount_path(equipment_ports) -> None:
    """An ``mcp`` the caller sent is applied as-is; only the mount path may persist it."""
    equipment_ports.defaults.return_value = ["docs"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request(mcp=["chosen"])

    await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == ["chosen"]
    equipment_ports.defaults.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.parametrize("mode", ["team.work.normal", "auto_harness"])
@pytest.mark.asyncio
async def test_chat_send_skips_equipment_for_team_and_harness_sessions(equipment_ports, mode) -> None:
    """Team and auto-harness Sessions never read or write a default-equipment snapshot."""
    equipment_ports.defaults.return_value = ["docs"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request(mode=mode, mcp=["chosen"])

    await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == ["chosen"]
    equipment_ports.snapshot.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.asyncio
async def test_seeded_default_equipment_persist_failure_does_not_fail_the_turn(equipment_ports, caplog) -> None:
    """The snapshot is an optimisation: a failed write is logged and the turn goes on."""
    equipment_ports.defaults.return_value = ["docs"]
    equipment_ports.save.side_effect = RuntimeError("session metadata writes did not finish")
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request()

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.runtime.service"):
        await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == ["docs"]
    equipment_ports.save.assert_called_once()
    assert any(
        "Could not persist the seeded default equipment" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_chat_send_keeps_explicit_empty_equipment_and_skips_persist(equipment_ports) -> None:
    """An explicit ``mcp: []`` means "clear": it is never overwritten or persisted."""
    equipment_ports.defaults.return_value = ["docs"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request(mcp=[])

    await runtime._restore_chat_send_equipment(request)

    assert request.params["mcp"] == []
    equipment_ports.defaults.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.asyncio
async def test_chat_send_without_defaults_neither_seeds_nor_persists(equipment_ports) -> None:
    """No saved selection and no global defaults leaves the request untouched."""
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = _equipment_request()

    await runtime._restore_chat_send_equipment(request)

    assert "mcp" not in request.params
    equipment_ports.save.assert_not_called()


@pytest.mark.parametrize("agent_request", [
    AgentRequest(
        request_id="goal", session_id="fresh-session", channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL, params={"action": "get"},
    ),
    AgentRequest(
        request_id="no-dict", session_id="fresh-session", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params="hello",
    ),
    AgentRequest(
        request_id="no-session", session_id=None, channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params={"query": "hello"},
    ),
])
@pytest.mark.asyncio
async def test_restore_chat_send_equipment_ignores_other_requests(equipment_ports, agent_request) -> None:
    """Only a chat.send with dict params and a Session reads or writes equipment."""
    runtime = AgentRuntime(agent_manager=FakeAgentManager())

    await runtime._restore_chat_send_equipment(agent_request)

    equipment_ports.snapshot.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.parametrize("metadata", [{"execution_profile": "app_role"}, {"npc_session": True}])
@pytest.mark.asyncio
async def test_swarm_npc_chat_skips_equipment_restore(monkeypatch, equipment_ports, metadata) -> None:
    """A turn refused as read-only never seeds defaults or writes the NPC Session snapshot."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        MagicMock(return_value={"mode": "agent.work.normal", "work_mode": "work", **metadata}),
    )
    equipment_ports.defaults.return_value = ["docs"]
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    runtime._ensure_session_registered = AsyncMock()
    request = AgentRequest(
        request_id="npc", session_id="app-npc", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"chat_surface": "swarm", "query": "hello"},
    )

    events = await _collect_events(runtime.stream(request))

    assert events[0].payload["code"] == "NPC_SESSION_READ_ONLY"
    equipment_ports.snapshot.assert_not_called()
    equipment_ports.save.assert_not_called()


@pytest.mark.asyncio
async def test_chat_send_restores_equipment_before_session_registration(monkeypatch) -> None:
    """An admitted chat.send restores its equipment after the guards and before execution."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        MagicMock(return_value={"mode": "agent.work.normal", "work_mode": "work"}),
    )
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    calls: list[str] = []

    async def restore(self, request: AgentRequest) -> None:
        calls.append("restore")

    async def register(request: AgentRequest) -> None:
        calls.append("register")
        raise RuntimeError("stop before execution")

    monkeypatch.setattr(AgentRuntime, "_restore_chat_send_equipment", restore)
    runtime._ensure_session_registered = register
    request = AgentRequest(
        request_id="admitted", session_id="fresh-session", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"query": "hello"},
    )

    with pytest.raises(RuntimeError, match="stop before execution"):
        await _collect_events(runtime.stream(request))

    assert calls == ["restore", "register"]


def test_npc_chat_keeps_app_messages_and_read_only_attachments():
    request = AgentRequest(
        request_id="app", session_id="app-npc", channel_id="web", req_method=ReqMethod.CHAT_SEND,
        params={"query": "player input"},
    )
    metadata = {"npc_session": True}
    assert AgentRuntime._swarm_npc_chat_refusal(request, metadata) is None
    request.params = {"chat_surface": "swarm", "attach_only": True, "query": ""}
    assert AgentRuntime._swarm_npc_chat_refusal(request, metadata) is None


@pytest.fixture
def npc_team_metadata(monkeypatch):
    metadata = {
        "execution_profile": "app_role",
        "role_instructions": "Lead the NPC team.",
        "npc_team": {"members": [{"name": "advisor", "role_instructions": "Advise the leader."}]},
        "mode": "team.code.normal",
        "work_mode": "code",
    }
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: metadata,
    )
    return metadata


@pytest.mark.parametrize("stored_work_mode", ["code", None])
async def test_npc_team_attachment_inherits_the_session_mode(npc_team_metadata, stored_work_mode):
    npc_team_metadata["work_mode"] = stored_work_mode
    params = {"mode": "team", "query": "", TEAM_ATTACH_ONLY_PARAM: True}
    if stored_work_mode is None:
        params["work_mode"] = "work"
    request = AgentRequest(
        request_id="npc-attach", session_id="app-npc", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=True, params=params,
    )

    attachment = AgentRuntime.normalize_request(request)
    await prepare_chat_turn(FakeAgentManager(), attachment, "web", sync_metadata=False)

    assert attachment.params["mode"] == "team.code.normal"
    assert attachment.params["work_mode"] == "code"
    assert attachment.params[TEAM_ATTACH_ONLY_PARAM] is True
    validate_app_role_request(npc_team_metadata, attachment.params)
    assert request.params["mode"] == "team"


@pytest.mark.parametrize("input_params", [
    {"query": "player input"},
    {"query": "player input", TEAM_ATTACH_ONLY_PARAM: True},
    {"files": ["attachment"], TEAM_ATTACH_ONLY_PARAM: True},
])
async def test_npc_team_chat_keeps_explicit_mode_validation(npc_team_metadata, input_params):
    request = AgentRequest(
        request_id="npc-turn", session_id="app-npc", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"mode": "code.team", **input_params},
    )

    turn = AgentRuntime.normalize_request(request)
    await prepare_chat_turn(FakeAgentManager(), turn, "web", sync_metadata=False)

    with pytest.raises(ValueError, match="the NPC Team mode is fixed at session creation"):
        validate_app_role_request(npc_team_metadata, turn.params)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("work_mode", ["work", "code"])
@pytest.mark.parametrize("session_type", ["agent", "team"])
async def test_runtime_corrects_mode_before_scheduling(monkeypatch, streaming, work_mode, session_type):
    stored_mode = f"{session_type}.{work_mode}.normal"
    wrong_type = "team" if session_type == "agent" else "agent"
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: {"mode": stored_mode, "work_mode": work_mode},
    )
    manager = FakeAgentManager()
    runtime = AgentRuntime(agent_manager=manager)
    runtime._started = True
    coordinator = runtime._session_coordinator
    await coordinator.register_session("mode-scheduling", "web")
    runtime._ensure_session_registered = AsyncMock()
    runtime._restore_chat_send_equipment = AsyncMock()
    runtime._team_lifecycle = MagicMock()
    runtime._remove_team_response_waiter = AsyncMock()
    entered = {name: asyncio.Event() for name in ("first", "second")}
    release = asyncio.Event()
    order = []
    expected_kind = (
        SessionWorkKind.TEAM_REQUEST if session_type == "team"
        else SessionWorkKind.CHAT_STREAM if streaming else SessionWorkKind.CHAT_UNARY
    )

    async def execute(request):
        await prepare_chat_turn(manager, request, "web", sync_metadata=False)
        assert request.params["mode"] == stored_mode
        if streaming and session_type == "team":
            context = request.metadata[TEAM_EXECUTION_CONTEXT_METADATA_KEY]
            assert isinstance(context, TeamExecutionContext)
            assert context.work_kind is SessionWorkKind.TEAM_REQUEST
        order.append(f"start:{request.request_id}")
        entered[request.request_id].set()
        await release.wait()
        order.append(f"end:{request.request_id}")
        return RuntimeEvent(
            request_id=request.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.final"}, is_complete=True,
        )

    async def stream_started(request, **kwargs):
        yield await execute(request)

    async def invoke_started(request, **kwargs):
        return [await execute(request)]

    monkeypatch.setattr(runtime, "_stream_started", stream_started)
    monkeypatch.setattr(runtime, "_invoke_started", invoke_started)

    def submit(request_id, mode):
        request = AgentRequest(
            request_id=request_id, channel_id="web", session_id="mode-scheduling",
            req_method=ReqMethod.CHAT_SEND, is_stream=streaming,
            params={"query": "hello", "mode": mode, "work_mode": work_mode},
        )
        return asyncio.create_task(
            _collect_events(runtime.stream(request)) if streaming else runtime.invoke(request)
        )

    tasks = [submit("first", stored_mode)]
    try:
        await _wait_for_runtime_entry(entered["first"], tasks[0])
        tasks.append(submit("second", f"{wrong_type}.{work_mode}.normal"))
        async with asyncio.timeout(10):
            while True:
                snapshot = coordinator.snapshot_session("mode-scheduling")
                executions = [item for item in snapshot.executions if item.request_id == "second"]
                if executions:
                    break
                await asyncio.sleep(0)
        execution = executions[0]
        assert execution.work_kind is expected_kind
        if session_type == "agent":
            assert execution.state is SessionExecutionState.QUEUED
            assert not entered["second"].is_set()
        else:
            assert isinstance(execution.team, TeamExecutionDetails)
            await _wait_for_runtime_entry(entered["second"], tasks[1])
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)
        assert all(events[0].event_type == "chat.final" for events in results)
        if session_type == "agent":
            assert order == ["start:first", "end:first", "start:second", "end:second"]
    finally:
        release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await coordinator.close()


@pytest.mark.parametrize(
    "mode",
    [
        "team.work.normal",
        "team.work.plan",
        "team.code.normal",
        "team.code.plan",
    ],
)
def test_team_modes_use_unscheduled_runtime_work_kind(mode: str) -> None:
    request = AgentRequest(
        request_id="team-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode},
    )

    work_kind = AgentRuntime.session_work_kind(request)

    assert work_kind is SessionWorkKind.TEAM_REQUEST
    assert work_kind.scheduled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "ok", "expected"),
    [
        ("chat.error", True, SessionExecutionState.FAILED),
        ("runtime.error", True, SessionExecutionState.FAILED),
        ("runtime.response", False, SessionExecutionState.FAILED),
        ("team.member", True, SessionExecutionState.SUCCEEDED),
        ("chat.final", True, SessionExecutionState.SUCCEEDED),
        ("chat.processing_status_deferred", True, SessionExecutionState.SUCCEEDED),
    ],
)
async def test_team_stream_business_result(
    event_type: str,
    ok: bool,
    expected: SessionExecutionState,
) -> None:
    from jiuwenswarm.runtime.session import RuntimeSessionCoordinator

    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("team-session", "web")
    states = []
    coordinator._registry.set_before_change(lambda snapshot: states.append(snapshot.state))
    runtime = AgentRuntime(agent_manager=FakeAgentManager(), session_coordinator=coordinator)
    runtime._started = True
    runtime._ensure_session_registered = AsyncMock()
    runtime._team_lifecycle = MagicMock(return_value=object())
    request = AgentRequest(
        request_id="team-result",
        channel_id="web",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"query": "report status", "mode": "team.work.normal"},
    )

    async def events() -> AsyncIterator[RuntimeEvent]:
        yield RuntimeEvent("other-request", "web", "team-session", {"event_type": "chat.error"})
        yield RuntimeEvent("team-result", "web", "team-session", {"event_type": event_type}, ok=ok)
        yield RuntimeEvent("team-result", "web", "team-session", None, is_complete=True)

    runtime._stream_started = MagicMock(return_value=events())
    try:
        received = await _collect_events(runtime.stream(request))
        assert received[0].request_id == "other-request"
        assert received[1].event_type == event_type
        assert received[-1].is_complete
        assert states[-1] is expected
    finally:
        await coordinator.close()


@pytest.mark.asyncio
async def test_team_cross_session_steer_uses_team_request_path() -> None:
    captured: dict[str, object] = {}

    class TeamCoordinator:
        def snapshot_session(self, session_id: str) -> None:
            return None

        def run_team_stream(
            self,
            session_id: str,
            request_id: str,
            work_kind: SessionWorkKind,
            operation: Any,
            **kwargs: Any,
        ) -> AsyncIterator[RuntimeEvent]:
            captured.update(
                session_id=session_id,
                request_id=request_id,
                work_kind=work_kind,
                details=kwargs["details"],
            )

            async def events() -> AsyncIterator[RuntimeEvent]:
                yield RuntimeEvent(
                    request_id=request_id,
                    channel_id="web",
                    session_id=session_id,
                    payload={"event_type": "runtime.accepted"},
                )

            return events()

    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    runtime._session_coordinator = cast(Any, TeamCoordinator())
    runtime._ensure_session_registered = AsyncMock()
    runtime._team_lifecycle = MagicMock(return_value=object())
    request = AgentRequest(
        request_id="team-cross-session",
        channel_id="web",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={
            "query": "report status",
            "mode": "team.work.normal",
            "input_mode": "steer",
            "_jiuwenswarm_cross_session": {"message_id": "sm-team"},
        },
    )

    events = await _collect_events(runtime.stream(request))

    assert events[0].event_type == "runtime.accepted"
    assert captured["work_kind"] is SessionWorkKind.TEAM_REQUEST
    details = cast(TeamExecutionDetails, captured["details"])
    assert details.session_message_id == "sm-team"


@pytest.mark.asyncio
async def test_team_stream_passes_active_team_work_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    states = {"round": False, "stream": False}

    class TeamCoordinator:
        def snapshot_session(self, session_id: str) -> None:
            return None

        def run_team_stream(
            self,
            session_id: str,
            request_id: str,
            work_kind: SessionWorkKind,
            operation: Any,
            **kwargs: Any,
        ) -> AsyncIterator[RuntimeEvent]:
            captured["kwargs"] = kwargs
            captured["operation"] = operation

            async def events() -> AsyncIterator[RuntimeEvent]:
                yield RuntimeEvent(
                    request_id=request_id,
                    channel_id="web",
                    session_id=session_id,
                    payload={"event_type": "runtime.accepted"},
                )

            return events()

    def is_round_active(session_id: str) -> bool:
        captured["probe_session"] = session_id
        return states["round"]

    def has_stream_task(session_id: str, *, generation: int | None = None) -> bool:
        captured["probe_session"] = session_id
        captured["probe_generation"] = generation
        return states["stream"]

    manager = SimpleNamespace(
        is_round_active=is_round_active,
        has_stream_task=has_stream_task,
        has_interactive_waiter=lambda _session_id: False,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id=None: manager,
    )
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    runtime._session_coordinator = cast(Any, TeamCoordinator())
    runtime._ensure_session_registered = AsyncMock()
    runtime._team_lifecycle = MagicMock(return_value=object())
    request = AgentRequest(
        request_id="team-probe",
        channel_id="web",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"query": "hello", "mode": "team.work.normal"},
    )

    events = await _collect_events(runtime.stream(request))

    assert events[0].event_type == "runtime.accepted"
    probe = captured["kwargs"]["team_work_active"]
    assert callable(probe)
    assert probe("team-session", 7) is False
    assert captured["probe_session"] == "team-session"
    assert captured["probe_generation"] == 7
    states["round"] = True
    assert probe("team-session", 7) is True
    states["round"] = False
    states["stream"] = True
    assert probe("team-session", 7) is True


@pytest.mark.asyncio
async def test_team_attach_only_registers_persistent_waiter_kind() -> None:
    """Entering a Team Session as an observer owns a persistent waiter slot."""
    captured: dict[str, object] = {}

    class TeamCoordinator:
        def snapshot_session(self, session_id: str) -> None:
            return None

        def run_team_stream(
            self,
            session_id: str,
            request_id: str,
            work_kind: SessionWorkKind,
            operation: Any,
            **kwargs: Any,
        ) -> AsyncIterator[RuntimeEvent]:
            captured.update(
                session_id=session_id,
                request_id=request_id,
                work_kind=work_kind,
                details=kwargs["details"],
            )

            async def events() -> AsyncIterator[RuntimeEvent]:
                yield RuntimeEvent(
                    request_id=request_id,
                    channel_id="web",
                    session_id=session_id,
                    payload={"event_type": "runtime.accepted"},
                )

            return events()

    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    runtime._started = True
    runtime._session_coordinator = cast(Any, TeamCoordinator())
    runtime._ensure_session_registered = AsyncMock()
    runtime._team_lifecycle = MagicMock(return_value=object())
    request = AgentRequest(
        request_id="team-attach",
        channel_id="web",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={
            "query": "",
            "mode": "team.work.normal",
            TEAM_ATTACH_ONLY_PARAM: True,
        },
    )

    events = await _collect_events(runtime.stream(request))

    assert events[0].event_type == "runtime.accepted"
    assert captured["work_kind"] is SessionWorkKind.TEAM_REQUEST
    details = cast(TeamExecutionDetails, captured["details"])
    assert details.waiter_kind is TeamWaiterKind.PERSISTENT
    assert details.observation_only is True
    assert details.session_message_id is None


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("work_mode", ["work", "code"])
async def test_stale_team_attachment_does_not_execute_or_preempt_heartbeat(
    monkeypatch, streaming, work_mode,
):
    session_id = "single-agent-attach"
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: {"mode": f"agent.{work_mode}.normal", "work_mode": work_mode},
    )
    admission = SessionRunAdmission()
    preempt = AsyncMock(return_value=True)
    admission.set_heartbeat_preemptor(preempt)
    assert await admission.try_begin_heartbeat(session_id, "running-heartbeat")
    manager = FakeAgentManager()
    runtime = AgentRuntime(agent_manager=manager, admission_controller=admission)
    runtime._started = True
    runtime._ensure_session_registered = AsyncMock()
    request = AgentRequest(
        request_id="stale-attach", channel_id="web", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=streaming,
        params={"query": "", "mode": "team", TEAM_ATTACH_ONLY_PARAM: True},
    )
    try:
        async with asyncio.timeout(1):
            events = (
                await _collect_events(runtime.stream(request))
                if streaming else await runtime.invoke(request)
            )
        assert len(events) == 1
        assert events[0].is_complete and events[0].ok
        assert events[0].payload is None
        assert not manager.agent_calls
        assert not manager.foreground_calls
        runtime._ensure_session_registered.assert_not_awaited()
        preempt.assert_not_awaited()
        assert not await admission.try_begin_heartbeat(session_id, "second-heartbeat")
    finally:
        await admission.end_heartbeat(session_id, "running-heartbeat")


class FakeAgentManager:
    def __init__(self) -> None:
        self.cancel_calls: list[str] = []
        self.cancel_exclusion_calls: list[object] = []
        self.cleanup_calls = 0
        self.session_calls: list[tuple[str, str | None]] = []
        self.cancel_error: Exception | None = None
        self.agent = FakeAgent()
        self.wait_calls: list[str | None] = []
        self.agent_calls: list[dict[str, object]] = []
        self.cleanup_session_calls: list[tuple[str, str]] = []
        self.cleanup_session_error: BaseException | None = None
        self.foreground_calls: list[str] = []

    async def cancel_all_inflight_work(
        self,
        reason: str,
        *,
        exclude_session_ids: object = None,
    ) -> None:
        self.cancel_calls.append(reason)
        self.cancel_exclusion_calls.append(exclude_session_ids)
        if self.cancel_error is not None:
            raise self.cancel_error

    async def cleanup(self) -> None:
        self.cleanup_calls += 1

    async def create_session(
        self,
        channel_id: str = "",
        session_id: str | None = None,
    ) -> str:
        self.session_calls.append((channel_id, session_id))
        return session_id or "process_cli_generated"

    async def wait_for_session_prewarm(self, session_id: str | None) -> None:
        self.wait_calls.append(session_id)

    async def get_agent(self, **kwargs: object) -> object:
        self.agent_calls.append(kwargs)
        return self.agent

    async def get_agent_for_request(
        self,
        request: AgentRequest,
        *,
        mode: str | None = None,
        sub_mode: str | None = None,
        admit_request=None,
    ) -> object:
        project_dir = admit_request() if callable(admit_request) else None
        return await self.get_agent(
            channel_id=request.channel_id,
            mode=mode,
            project_dir=project_dir,
            sub_mode=sub_mode,
        )

    def get_agent_nowait(self, *args: object, **kwargs: object) -> None:
        return None

    def borrow_agent_nowait(self, agent: object) -> object:
        return agent

    async def cleanup_session_runtime(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> bool:
        self.cleanup_session_calls.append((channel_id, session_id))
        if self.cleanup_session_error is not None:
            raise self.cleanup_session_error
        return True

    async def begin_foreground_chat(self) -> None:
        self.foreground_calls.append("begin")

    async def end_foreground_chat(self) -> None:
        self.foreground_calls.append("end")


class FakeAgent:
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={"event_type": "chat.final", "content": "done"},
            metadata={"route": "unary"},
        )

    async def execute_message(self, request: AgentRequest) -> AgentResponse:
        return await self.process_message(request)

    async def process_message_stream(self, request: AgentRequest):
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={"event_type": "chat.delta", "delta": "ok"},
            metadata={"route": "stream"},
        )
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={"event_type": "chat.final", "content": "ok"},
            is_complete=True,
            metadata={"route": "stream"},
        )

    async def deliver_control_input(self, request: AgentRequest):
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={"event_type": "runtime.accepted"},
            is_complete=False,
        )
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=None,
            is_complete=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("case", [
    "smart", "no_callback", "manual", "ordinary", "goal", "control_id",
    "foreign_session", "failed_handoff",
])
async def test_permission_control_ack_precedes_continuation_completion(streaming, case):
    paused, release = asyncio.Event(), asyncio.Event()
    received = []
    # Each parameter owns its persisted Session; sharing one path lets a
    # previous case's asynchronous metadata writer race the next case.
    session_id = f"permission-session-{case}-{streaming}"

    class WaitingAgent(FakeAgent):
        async def process_message_stream(self, request):
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "chat.ask_user_question", "request_id": "inner-call"},
            )

        async def deliver_control_input(self, request):
            if case == "failed_handoff":
                paused.set()
                raise RuntimeError("handoff failed")
            ack_id = "inner-call" if case == "control_id" else request.request_id
            payload = {"event_type": "runtime.accepted", "request_id": ack_id}
            if case == "foreign_session":
                payload["session_id"] = "other-session"
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id, payload=payload,
            )
            paused.set()
            await release.wait()
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "continued"}, is_complete=True,
            )

    manager = FakeAgentManager()
    manager.agent = WaitingAgent()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(), plan_controller=FakePlanController(),
    )
    original = AgentRequest(
        request_id="original", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_GOAL if case == "goal" else ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"query": "Continue the task", "mode": "agent", "action": "set", "objective": "finish the task"},
    )
    await _collect_events(runtime.stream(original, trigger_hook=False))
    answer = AgentRequest(
        request_id="answer-transport", channel_id="web", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=streaming,
        params={
            "query": "", "mode": "agent", "request_id": "inner-call",
            "source": "ask_user_interrupt" if case in {"ordinary", "goal"} else "permission_interrupt",
            "answers": [{
                "selected_options": ["allow"],
                **({} if case in {"manual", "ordinary", "goal"} else {"card_id": "opaque-card"}),
            }],
        },
    )
    def record_ack(event):
        assert get_current_runtime() is runtime
        received.append(event)

    callback = AsyncMock(side_effect=record_ack)
    callback_arg = None if case == "no_callback" else callback
    task = asyncio.create_task(
        _collect_events(runtime.stream(answer, trigger_hook=False, on_control_event=callback_arg))
        if streaming else runtime.invoke(answer, trigger_hook=False, on_control_event=callback_arg)
    )
    try:
        try:
            await asyncio.wait_for(paused.wait(), timeout=1)
        except TimeoutError:
            # Surface a failed delivery instead of hiding it behind the gate.
            if task.done():
                await task
            raise
        assert len(received) == (1 if case == "smart" else 0)
        if case == "failed_handoff":
            with pytest.raises(RuntimeError, match="handoff failed"):
                await task
        else:
            assert not task.done()
            release.set()
            events = await asyncio.wait_for(task, timeout=1)
            assert [event.event_type for event in events] == (
                ["chat.final"]
                if case == "smart"
                else ["runtime.accepted", "chat.final"]
            )
            if received:
                assert received[0].request_id == "answer-transport"
                assert received[0].payload["request_id"] != answer.params["request_id"]
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_web_approval_snapshot_failure_keeps_only_the_live_pause_actionable(monkeypatch, tmp_path):
    from dataclasses import replace

    from jiuwenswarm.runtime.session.model import NoControlTargetError
    from jiuwenswarm.server import web_approval
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(web_approval, "is_enterprise", lambda: True)
    sid = "approval-write-failure"
    identity = {"source": "permission_interrupt", "request_id": "tool", "interrupt_id": "intr"}
    deliveries = []

    class WaitingAgent(FakeAgent):
        async def process_message_stream(self, request):
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id="web",
                payload=dict(identity, event_type="chat.ask_user_question", questions=[{"question": "allow?"}]),
            )

        async def deliver_control_input(self, request):
            deliveries.append(request.request_id)
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id="web",
                payload={"event_type": "chat.final", "content": "continued"}, is_complete=True,
            )

    manager = FakeAgentManager()
    manager.agent = WaitingAgent()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock(), plan_controller=FakePlanController())
    original = AgentRequest(
        request_id="root", channel_id="web", session_id=sid, req_method=ReqMethod.CHAT_SEND,
        is_stream=True, params={"mode": "agent.work.normal", "work_mode": "work", "query": "run"},
    )
    try:
        with patch.object(web_approval, "remember", side_effect=OSError("disk full")) as save:
            events = await _collect_events(runtime.stream(original, trigger_hook=False))
            save.assert_called_once()
        card, = [event.payload for event in events if event.event_type == "chat.ask_user_question"]
        store = SessionExecutionStateStore()
        store.apply(session_id=sid, execution_id=card["execution_id"], request_id="root",
                    owner_instance="worker", channel_id="web", state="waiting_for_control")
        with lifecycle.resource_lock("session", sid):
            resource = lifecycle.state("session", sid)
            resource["execution_state"]["web_approval"] = {
                "claimed": True, "claimed_for": [card["execution_id"], "tool", "earlier-pause"],
            }
            lifecycle.save_locked("session", sid, resource)
        params = dict(original.params, **identity, query="", answers=[{"selected_options": ["allow"]}])
        answer = replace(original, request_id="answer", params=params)
        with pytest.raises(NoControlTargetError):
            web_approval.claim(answer, live=False)
        wrong = replace(answer, params=dict(params, interrupt_id="different"))
        with pytest.raises(NoControlTargetError):
            await _collect_events(runtime.stream(wrong, trigger_hook=False))
        with pytest.raises(NoControlTargetError):
            await _collect_events(runtime.stream(replace(answer, user_id="other"), trigger_hook=False))
        assert not deliveries
        results = await asyncio.gather(*(
            _collect_events(runtime.stream(replace(answer, request_id=rid), trigger_hook=False))
            for rid in ("tab-a", "tab-b")
        ), return_exceptions=True)
        assert len(deliveries) == 1
        assert sum(isinstance(result, NoControlTargetError) for result in results) == 1
        success, = [result for result in results if isinstance(result, list)]
        assert any(event.event_type == "chat.final" for event in success)
        with pytest.raises(NoControlTargetError):
            web_approval.claim(answer, live=False)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_web_approval_rejection_reaches_the_worker(monkeypatch):
    from jiuwenswarm.runtime.session.model import PermissionCardExpiredError
    from jiuwenswarm.server import web_approval

    class ExpiredAgent(FakeAgent):
        async def process_message_stream(self, request):
            if request.approval_handoff is not None:
                raise PermissionCardExpiredError()
            async for chunk in super().process_message_stream(request):
                yield chunk

    def claim(request, *, live, local):
        assert not live and local is None
        request.approval_handoff = ()
        return True

    monkeypatch.setattr(web_approval, "claim", claim)
    manager = FakeAgentManager()
    manager.agent = ExpiredAgent()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock(), plan_controller=FakePlanController())
    answer = AgentRequest(
        request_id="reply", channel_id="web", session_id="expired-web-pause", req_method=ReqMethod.CHAT_SEND,
        is_stream=True, params={
            "query": "", "mode": "agent.work.normal", "source": "permission_interrupt",
            "request_id": "tool", "interrupt_id": "pause", "answers": [{"selected_options": ["allow"]}],
        },
    )
    try:
        with pytest.raises(PermissionCardExpiredError):
            await _collect_events(runtime.stream(answer, trigger_hook=False))
    finally:
        await runtime.close()


class AskUserAgent(FakeAgent):
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "chat.ask_user_question",
                "request_id": "call_ask_user",
            },
        )

    async def process_message_stream(self, request: AgentRequest):
        params = request.params if isinstance(request.params, dict) else {}
        if params.get("answers"):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "answered"},
                is_complete=True,
            )
            return
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "chat.ask_user_question",
                "request_id": "call_ask_user",
            },
            is_complete=True,
        )

    async def deliver_control_input(self, request: AgentRequest):
        async for chunk in self.process_message_stream(request):
            yield chunk


class FakeAdmissionController:
    def __init__(self, *, user_active: bool) -> None:
        self.user_active = user_active
        self.calls: list[str] = []

    def is_user_active(self, session_id: str) -> bool:
        return self.user_active

    async def begin_user(self, session_id: str) -> None:
        self.calls.append("begin")
        if self.user_active:
            raise AssertionError("interrupt resume must not wait for active user")

    async def end_user(self, session_id: str) -> None:
        self.calls.append("end")


class TerminalSentinelAgent(FakeAgent):
    async def process_message_stream(self, request: AgentRequest):
        yield AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=None,
            is_complete=True,
            metadata={"route": "stream"},
        )


class CancellingAgent(FakeAgent):
    async def process_message_stream(self, request: AgentRequest):
        if False:
            yield
        raise asyncio.CancelledError


class FakePlanController:
    def __init__(self) -> None:
        self.reset_calls: list[str] = []

    async def ensure_state(self, *args: object) -> PlanStateResult:
        return PlanStateResult()

    async def check_post_process_exit(
        self,
        *args: object,
    ) -> list[dict[str, object]]:
        return []

    def reset_session(self, session_id: str) -> None:
        self.reset_calls.append(session_id)


class PlanApprovalAgent(FakeAgent):
    def __init__(self) -> None:
        self.answers: list[str] = []

    @staticmethod
    def question(request: AgentRequest, call_id: str) -> AgentResponseChunk:
        return AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "chat.ask_user_question",
                "request_id": call_id,
                "source": "confirm_interrupt",
                "questions": [{"question": "Approve the plan"}],
            },
        )

    @staticmethod
    def final(request: AgentRequest) -> AgentResponseChunk:
        return AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={"event_type": "chat.final", "content": "Plan turn finished"},
            is_complete=True,
        )

    async def process_message_stream(self, request: AgentRequest):
        yield self.question(request, "plan-approval-1")
        # A final output segment ends the stream, but the approval is still pending.
        yield self.final(request)

    async def deliver_control_input(self, request: AgentRequest):
        action = request.params["answers"][0]["selected_options"][0]
        self.answers.append(action)
        if action == "plan_revise":
            yield self.question(request, "plan-approval-2")
        elif action == "plan_execute":
            profile = request.params["work_mode"]
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "plan.mode_exited", "mode": f"agent.{profile}.normal"},
            )
        yield self.final(request)


def _plan_turn_request(
    session_id: str,
    profile: str,
    *,
    action: str | None = None,
    call_id: str = "plan-approval-1",
    answer_state: str = "plan",
) -> AgentRequest:
    params: dict[str, object] = {
        "query": "Make a plan" if action is None else "",
        "mode": f"agent.{profile}.plan" if action is None else f"agent.{profile}.{answer_state}",
        "work_mode": profile,
    }
    if action is not None:
        params.update(
            source="confirm_interrupt",
            request_id=call_id,
            answers=[{"question": "Approve the plan", "selected_options": [action]}],
        )
    return AgentRequest(
        request_id="plan-query" if action is None else f"answer-{call_id}-{action}",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params=params,
        is_stream=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code"])
@pytest.mark.parametrize("answer_state", ["plan", "normal"])
@pytest.mark.parametrize("action", ["plan_execute", "plan_skip", "plan_revise"])
async def test_plan_approval_survives_stream_completion(
    profile: str,
    answer_state: str,
    action: str,
) -> None:
    manager = FakeAgentManager()
    agent = PlanApprovalAgent()
    manager.agent = agent
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    session_id = f"plan-lifecycle-{profile}-{answer_state}-{action}"
    coordinator = runtime._session_coordinator
    try:
        events = await _collect_events(runtime.stream(
            _plan_turn_request(session_id, profile), trigger_hook=False,
        ))
        assert [event.event_type for event in events] == ["chat.ask_user_question", "chat.final"]
        snapshot = coordinator.snapshot_session(session_id)
        assert snapshot is not None
        waiting = [
            item for item in snapshot.executions
            if item.state is SessionExecutionState.WAITING_FOR_CONTROL
        ]
        assert len(waiting) == 1
        assert waiting[0].waiting_control_ids == frozenset({"plan-approval-1"})
        assert coordinator.has_control_target(session_id, "plan-approval-1")

        answer_events = await _collect_events(runtime.stream(
            _plan_turn_request(session_id, profile, action=action, answer_state=answer_state),
            trigger_hook=False,
        ))
        assert agent.answers == [action]
        assert answer_events[-1].event_type == "chat.final"
        assert not coordinator.has_control_target(session_id, "plan-approval-1")
        exited = any(event.event_type == "plan.mode_exited" for event in answer_events)
        assert exited is (action == "plan_execute")

        if action == "plan_revise":
            assert coordinator.has_control_target(session_id, "plan-approval-2")
            revised_events = await _collect_events(runtime.stream(
                _plan_turn_request(session_id, profile, action="plan_skip", call_id="plan-approval-2"),
                trigger_hook=False,
            ))
            assert revised_events[-1].event_type == "chat.final"
            assert agent.answers == ["plan_revise", "plan_skip"]
            assert not coordinator.has_control_target(session_id, "plan-approval-2")
        snapshot = coordinator.snapshot_session(session_id)
        assert snapshot is not None
        assert all(item.state.terminal for item in snapshot.executions)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code"])
@pytest.mark.parametrize("invalid_answer", ["wrong_id", "other_session", "already_answered"])
async def test_plan_approval_rejects_unmatched_answers(profile: str, invalid_answer: str) -> None:
    manager = FakeAgentManager()
    agent = PlanApprovalAgent()
    manager.agent = agent
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    session_id = f"plan-answer-guard-{profile}-{invalid_answer}"
    try:
        await _collect_events(runtime.stream(_plan_turn_request(session_id, profile), trigger_hook=False))
        if invalid_answer == "already_answered":
            await _collect_events(runtime.stream(
                _plan_turn_request(session_id, profile, action="plan_skip"), trigger_hook=False,
            ))
        answer = _plan_turn_request(
            "unrelated-plan-session" if invalid_answer == "other_session" else session_id,
            profile,
            action="plan_execute",
            call_id="wrong-plan-call" if invalid_answer == "wrong_id" else "plan-approval-1",
        )
        with pytest.raises(RuntimeError, match="session has no active execution"):
            await _collect_events(runtime.stream(answer, trigger_hook=False))
        assert agent.answers == (["plan_skip"] if invalid_answer == "already_answered" else [])
        if invalid_answer != "already_answered":
            assert runtime._session_coordinator.has_control_target(session_id, "plan-approval-1")
            await _collect_events(runtime.stream(
                _plan_turn_request(session_id, profile, action="plan_skip"), trigger_hook=False,
            ))
            assert agent.answers == ["plan_skip"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code"])
async def test_asset_query_during_plan_initialization_does_not_exit_plan(
    profile: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query_started, allow_plan = asyncio.Event(), asyncio.Event()

    class DeferredPlanController(PlanModeController):
        async def ensure_state(
            self,
            request: AgentRequest,
            mode: str,
            sub_mode: str | None,
            agent: Any,
        ) -> PlanStateResult:
            if request.req_method is ReqMethod.CHAT_SEND:
                query_started.set()
                await allow_plan.wait()
            return await super().ensure_state(request, mode, sub_mode, agent)

    class AssetQueryAgent(PlanApprovalAgent):
        async def process_message(self, request: AgentRequest) -> AgentResponse:
            assert request.req_method is ReqMethod.SESSION_ASSETS_LIST
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"assets": []},
            )

    manager = FakeAgentManager()
    manager.agent = AssetQueryAgent()
    controller = DeferredPlanController()
    state = SimpleNamespace(plan_mode=SimpleNamespace(mode="normal", plan_slug=None))
    deep_agent = MagicMock()
    deep_agent.load_state.return_value = state

    def switch_mode(*, session: object, mode: str) -> None:
        state.plan_mode.mode = mode

    deep_agent.switch_mode.side_effect = switch_mode
    open_state = AsyncMock(return_value=(deep_agent, SimpleNamespace(commit=AsyncMock()), True))
    monkeypatch.setattr(controller, "open_state_session", open_state)
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=controller,
    )
    session_id = f"plan-asset-race-{profile}"
    query_task = asyncio.create_task(_collect_events(runtime.stream(
        _plan_turn_request(session_id, profile), trigger_hook=False,
    )))
    try:
        await _wait_for_runtime_entry(query_started, query_task)
        control_events = AsyncMock()
        assets = await runtime.invoke(
            AgentRequest(
                request_id="assets-read-during-plan-start",
                channel_id="web",
                session_id=session_id,
                req_method=ReqMethod.SESSION_ASSETS_LIST,
                params={"session_id": session_id},
            ),
            trigger_hook=False,
            on_control_event=control_events,
        )
        assert any(event.payload.get("assets") == [] for event in assets)
        assert all(event.event_type != "plan.mode_exited" for event in assets)
        control_events.assert_not_awaited()
        open_state.assert_not_awaited()
        assert state.plan_mode.mode == "normal"

        allow_plan.set()
        events = await asyncio.wait_for(query_task, timeout=1)
        assert [event.event_type for event in events] == ["chat.ask_user_question", "chat.final"]
        assert state.plan_mode.mode == "plan"
        assert runtime._session_coordinator.has_control_target(session_id, "plan-approval-1")
    finally:
        allow_plan.set()
        if not query_task.done():
            query_task.cancel()
        await asyncio.gather(query_task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_runtime_kvc_tracking_uses_current_product_hook_contract(
    monkeypatch,
) -> None:
    from jiuwenswarm.runtime.session_lifecycle import RuntimeParticipantRegistry

    events: list[tuple[str, str, object]] = []

    class Participant:
        async def execution_started(self, event) -> None:
            events.append(("started", event.target.descriptor.session_id, event.request_id))

        def execution_finished(self, event) -> None:
            events.append(("finished", event.target.descriptor.session_id, event.succeeded))

    registry = RuntimeParticipantRegistry()
    registry.replace_session_participants(activity=(Participant(),), delete=())
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        participant_registry=registry,
    )
    request = AgentRequest(
        request_id="kvc-contract",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_SEND,
        params={},
    )

    await runtime._record_session_execution_started(request)
    runtime._record_session_execution_finished(request, succeeded=True)

    assert events == [
        ("started", "session-a", "kvc-contract"),
        ("finished", "session-a", True),
    ]


@pytest.mark.asyncio
async def test_runtime_activity_tracking_off_skips_target_and_history(monkeypatch) -> None:
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = AgentRequest(
        request_id="tracking-off",
        channel_id="web",
        session_id="session-off",
        req_method=ReqMethod.CHAT_SEND,
        params={},
    )
    target_lookup = MagicMock(side_effect=AssertionError("target must not be built"))
    monkeypatch.setattr(runtime, "_activity_target", target_lookup)

    started = await runtime._record_session_execution_started(request)
    runtime._record_session_execution_finished(request, succeeded=True)
    prepare_result = await runtime.record_session_input_intent(request)
    await runtime.record_session_inactive(request)

    assert started is False
    assert prepare_result == "disabled"
    target_lookup.assert_not_called()


@pytest.mark.asyncio
async def test_start_and_close_are_idempotent() -> None:
    manager = FakeAgentManager()
    initialize_calls = 0

    async def initialize() -> None:
        nonlocal initialize_calls
        initialize_calls += 1

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)

    await runtime.start()
    await runtime.start()
    await runtime.close()
    await runtime.close()

    assert initialize_calls == 1
    assert manager.cancel_calls == ["[runtime close] "]
    assert manager.cleanup_calls == 1
    assert runtime.started is False
    assert runtime.closed is True


@pytest.mark.asyncio
async def test_create_or_resume_session_uses_runtime_manager() -> None:
    manager = FakeAgentManager()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    await runtime.start()

    created = await runtime.create_or_resume_session(channel_id="process_cli")
    resumed = await runtime.create_or_resume_session(
        channel_id="process_cli",
        session_id="cli-session-1",
    )

    assert created == "process_cli_generated"
    assert resumed == "cli-session-1"
    assert manager.session_calls == [
        ("process_cli", None),
        ("process_cli", "cli-session-1"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "owned"),
    [
        ("agent.work.normal", True),
        ("agent.work.plan", True),
        ("agent.code.normal", True),
        ("agent.code.plan", True),
    ],
)
async def test_session_switch_commit_registers_single_agent_runtime(
    mode: str,
    owned: bool,
) -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
    )
    await runtime.start()
    prepared = MagicMock()
    prepared.state = SessionProvisionState.COMMITTED
    runtime._session_provisioner.commit_session_provision = AsyncMock(
        return_value=SessionSwitchResult(
            channel_id="web",
            session_id="switched-session",
            mode=mode,
        )
    )

    await runtime.commit_session_provision(
        prepared,
        timing=SessionProvisionCommitTiming.BEFORE_RESULT_DELIVERY,
    )

    assert runtime._owns_session("switched-session") is owned
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "owned"),
    [
        ("agent.work.normal", True),
        ("agent.work.plan", True),
        ("agent.code.normal", True),
        ("agent.code.plan", True),
    ],
)
async def test_session_create_commit_registers_single_agent_runtime(
    mode: str,
    owned: bool,
) -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
    )
    await runtime.start()
    prepared = MagicMock()
    prepared.state = SessionProvisionState.COMMITTED
    runtime._session_provisioner.commit_session_provision = AsyncMock(
        return_value=SessionCreateResult(
            channel_id="web",
            session_id="created-session",
            project_id="default_work",
            project_dir="",
            work_mode="work",
            persist_session=False,
            prewarm_hit=False,
            prewarm_status="warming",
            created=True,
            canonical_mode=mode,
        )
    )

    await runtime.commit_session_provision(
        prepared,
        timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
    )

    assert runtime._owns_session("created-session") is owned
    await runtime.close()


@pytest.mark.asyncio
async def test_describe_session_returns_transport_neutral_persisted_facts(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.session import session_metadata

    sessions_root = tmp_path / "sessions"
    session_dir = sessions_root / "process_cli_described"
    session_dir.mkdir(parents=True)
    (session_dir / "metadata.json").write_text(
        """{
          "channel_id": "process_cli",
          "mode": "team.code.normal",
          "work_mode": "code",
          "project_id": "project-1",
          "project_dir": "D:/project"
        }""",
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions_root)
    monkeypatch.setattr(
        session_metadata,
        "get_agent_sessions_dir",
        lambda: sessions_root,
    )

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=initialize,
    )
    await runtime.start()

    descriptor = await runtime.describe_session(session_id="process_cli_described")

    assert descriptor == SessionDescriptor(
        session_id="process_cli_described",
        channel_id="process_cli",
        mode="team.code.normal",
        work_mode="code",
        project_id="project-1",
        project_dir="D:/project",
    )
    assert await runtime.describe_session(session_id="missing") is None
    assert await runtime.describe_session(session_id="../invalid") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "work_mode"),
    [("agent.work.normal", "work"), ("agent.code.normal", "code")],
)
async def test_session_message_restores_persisted_target_and_starts_new_execution(
    mode: str,
    work_mode: str,
) -> None:
    manager = FakeAgentManager()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    descriptors = {
        "source": SessionDescriptor(
            session_id="source",
            channel_id="web",
            mode="agent.work.normal",
            work_mode="work",
            user_id="owner",
        ),
        "target": SessionDescriptor(
            session_id="target",
            channel_id="feishu",
            mode=mode,
            work_mode=work_mode,
            project_id="project-1",
            project_dir="D:/project",
            user_id="owner",
        ),
    }
    runtime.describe_session = AsyncMock(
        side_effect=lambda *, session_id: descriptors.get(session_id)
    )
    delivered = asyncio.Event()
    captured: list[AgentRequest] = []

    async def invoke_started(request: AgentRequest, **_kwargs: object):
        captured.append(request)
        delivered.set()
        return []

    runtime._invoke_started = invoke_started  # type: ignore[method-assign]

    receipt = await runtime.send_session_message(
        source_session_id="source",
        target_session_id="target",
        content="continue this work",
        request_id="message-1",
    )

    assert receipt.state is SessionExecutionState.QUEUED
    await asyncio.wait_for(delivered.wait(), timeout=1)
    assert manager.session_calls == [("feishu", "target")]
    assert captured[0].channel_id == "feishu"
    assert captured[0].params == {
        "query": "continue this work",
        "mode": mode,
        "work_mode": work_mode,
        "project_id": "project-1",
        "project_dir": "D:/project",
    }
    execution = runtime._session_coordinator.get_execution(receipt.execution_id)
    assert execution is not None
    assert execution.work_kind is SessionWorkKind.SESSION_MESSAGE
    await runtime.close()


@pytest.mark.asyncio
async def test_session_message_waits_until_target_control_is_resolved() -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    descriptor = SessionDescriptor(
        session_id="target",
        channel_id="web",
        mode="agent.work.normal",
        work_mode="work",
        user_id="owner",
    )
    runtime.describe_session = AsyncMock(
        side_effect=lambda *, session_id: (
            descriptor
            if session_id == "target"
            else SessionDescriptor(
                session_id="source",
                channel_id="web",
                mode="agent.work.normal",
                work_mode="work",
                user_id="owner",
            )
        )
    )
    await runtime.start()
    await runtime._register_session(session_id="target", channel_id="web")
    await runtime._session_coordinator.run_unary(
        "target",
        "question",
        SessionWorkKind.CHAT_UNARY,
        lambda: asyncio.sleep(0, result="ask"),
        interaction_ids=lambda _value: frozenset({"control-1"}),
    )
    delivered = asyncio.Event()

    async def invoke_started(_request: AgentRequest, **_kwargs: object):
        delivered.set()
        return []

    runtime._invoke_started = invoke_started  # type: ignore[method-assign]
    await runtime.send_session_message(
        source_session_id="source",
        target_session_id="target",
        content="queued work",
    )
    await asyncio.sleep(0.01)
    assert delivered.is_set() is False

    await runtime._session_coordinator.deliver_control(
        "target",
        ("control-1",),
        lambda: asyncio.sleep(0, result="answered"),
    )
    await asyncio.wait_for(delivered.wait(), timeout=1)
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_owner", "target_owner"),
    [("source", "target"), ("", "target"), ("source", "")],
)
async def test_session_message_rejects_cross_owner_delivery(
    source_owner: str,
    target_owner: str,
) -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime.describe_session = AsyncMock(
        side_effect=lambda *, session_id: SessionDescriptor(
            session_id=session_id,
            channel_id="web",
            mode="agent.work.normal",
            work_mode="work",
            user_id=source_owner if session_id == "source" else target_owner,
        )
    )

    with pytest.raises(PermissionError, match="different owners"):
        await runtime.send_session_message(
            source_session_id="source",
            target_session_id="target",
            content="not allowed",
        )
    await runtime.close()


@pytest.mark.asyncio
async def test_session_message_rejects_target_without_persisted_channel() -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime.describe_session = AsyncMock(
        side_effect=lambda *, session_id: SessionDescriptor(
            session_id=session_id,
            channel_id="web" if session_id == "source" else "",
            mode="agent.work.normal",
            work_mode="work",
            user_id="owner",
        )
    )

    with pytest.raises(ValueError, match="target session has no channel_id"):
        await runtime.send_session_message(
            source_session_id="source",
            target_session_id="target",
            content="not routable",
        )
    await runtime.close()


@pytest.mark.asyncio
async def test_session_operations_require_started_runtime() -> None:
    runtime = AgentRuntime(agent_manager=FakeAgentManager(), initializer=lambda: None)

    with pytest.raises(RuntimeStateError, match="not started"):
        await runtime.create_or_resume_session(channel_id="process_cli")
    with pytest.raises(RuntimeStateError, match="not started"):
        await runtime.describe_session(session_id="process_cli_target")


@pytest.mark.asyncio
async def test_prepare_chat_turn_uses_runtime_manager() -> None:
    manager = FakeAgentManager()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    await runtime.start()
    request = AgentRequest(
        request_id="process-cli-request",
        channel_id="process_cli",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    mode, sub_mode, agent = await runtime._prepare_chat_turn(
        request,
        "process_cli",
    )

    assert (mode, sub_mode, agent) == ("agent", None, manager.agent)
    assert manager.wait_calls == [None]
    assert manager.agent_calls == [
        {
            "channel_id": "process_cli",
            "mode": "agent",
            "project_dir": None,
            "sub_mode": None,
        }
    ]


@pytest.mark.asyncio
async def test_prepare_chat_turn_requires_atomic_manager_admission() -> None:
    manager = SimpleNamespace(
        wait_for_session_prewarm=AsyncMock(),
        get_agent=AsyncMock(),
    )
    request = AgentRequest(
        request_id="process-cli-request",
        channel_id="process_cli",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    with pytest.raises(TypeError, match="atomic get_agent_for_request"):
        await prepare_chat_turn(
            manager,
            request,
            "process_cli",
        )

    manager.get_agent.assert_not_awaited()


@pytest.mark.asyncio
async def test_single_agent_pause_keeps_stream_execution_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """issue #6163: 单 Agent pause 只挂起 ReAct 循环，不取消协调器执行。"""
    cancel_execution = AsyncMock()
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: SimpleNamespace(
            session_id=session_id,
            generation=2,
            state=RuntimeSessionState.READY,
            executions=(),
        ),
        cancel_execution=cancel_execution,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
    )
    adapter_interrupt = AsyncMock(
        return_value=AgentResponse(
            request_id="pause-request",
            channel_id="web",
            payload={"success": True},
        )
    )
    request = AgentRequest(
        request_id="pause-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "agent", "intent": "pause"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request", adapter_interrupt,
    )

    response = await runtime.cancel_request(request)

    assert response.ok is True
    adapter_interrupt.assert_awaited_once()
    cancel_execution.assert_not_awaited()
    test_logger.info("Single-agent pause kept the stream execution alive")


@pytest.mark.asyncio
async def test_single_agent_cancel_still_cancels_coordinator_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cancel 仍要取消协调器执行，pause 的豁免不能扩散。"""
    cancel_execution = AsyncMock(
        return_value=CancelExecutionResult(matched=1, cancelled=1, timed_out=())
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: SimpleNamespace(
            session_id=session_id,
            generation=2,
            state=RuntimeSessionState.READY,
            executions=(),
        ),
        cancel_execution=cancel_execution,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
    )
    adapter_interrupt = AsyncMock(
        return_value=AgentResponse(
            request_id="cancel-request",
            channel_id="web",
            payload={"success": True},
        )
    )
    request = AgentRequest(
        request_id="cancel-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "agent", "intent": "cancel"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request", adapter_interrupt,
    )

    response = await runtime.cancel_request(request)

    assert response.ok is True
    adapter_interrupt.assert_awaited_once()
    cancel_execution.assert_awaited_once()


@pytest.mark.asyncio
async def test_single_agent_cancel_timeout_reports_pending_not_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消超时不得声称已停止：响应必须携带 cancellation_pending（#12412）。"""
    cancel_execution = AsyncMock(
        return_value=CancelExecutionResult(matched=1, cancelled=0, timed_out=("exec-1",))
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: SimpleNamespace(
            session_id=session_id,
            generation=2,
            state=RuntimeSessionState.READY,
            executions=(),
        ),
        cancel_execution=cancel_execution,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
    )
    adapter_interrupt = AsyncMock(
        return_value=AgentResponse(
            request_id="cancel-request",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "cancel",
                "success": True,
            },
        )
    )
    request = AgentRequest(
        request_id="cancel-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "agent", "intent": "cancel"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request", adapter_interrupt,
    )

    response = await runtime.cancel_request(request)

    assert response.ok is True
    assert response.payload["success"] is False
    assert response.payload["cancellation_pending"] is True
    assert response.payload["has_active_task"] is True
    assert "取消请求已受理" in response.payload["message"]


@pytest.mark.asyncio
async def test_single_agent_cancel_drained_keeps_adapter_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消已收敛时不得给响应附加 pending 语义。"""
    cancel_execution = AsyncMock(
        return_value=CancelExecutionResult(matched=1, cancelled=1, timed_out=())
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: SimpleNamespace(
            session_id=session_id,
            generation=2,
            state=RuntimeSessionState.READY,
            executions=(),
        ),
        cancel_execution=cancel_execution,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
    )
    adapter_interrupt = AsyncMock(
        return_value=AgentResponse(
            request_id="cancel-request",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "cancel",
                "success": True,
            },
        )
    )
    request = AgentRequest(
        request_id="cancel-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "agent", "intent": "cancel"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request", adapter_interrupt,
    )

    response = await runtime.cancel_request(request)

    assert response.ok is True
    assert response.payload["success"] is True
    assert "cancellation_pending" not in response.payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("registered", "paused", "adapter_success", "timed_out", "expect_push"),
    [
        (True, True, False, (), True),
        (True, False, True, (), True),
        (True, False, False, (), False),
        (True, True, False, ("observer",), False),
        (False, True, True, (), True),
        (False, False, False, (), False),
    ],
)
async def test_team_pause_publishes_once_after_business_consumers_exit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    registered: bool,
    paused: bool,
    adapter_success: bool,
    timed_out: tuple[str, ...],
    expect_push: bool,
) -> None:
    monkeypatch.setattr(runtime_service_module.logger, "handlers", [caplog.handler])
    order: list[str] = []
    pushes: list[dict[str, Any]] = []
    observer = asyncio.create_task(asyncio.Event().wait())

    async def pause_session(*args: object, **kwargs: object) -> bool:
        order.append("pause")
        return paused

    async def cancel_agent(*args: object, **kwargs: object) -> AgentResponse:
        order.append("adapter")
        return AgentResponse(
            request_id="pause-request",
            channel_id="web",
            payload={"success": adapter_success},
        )

    async def cancel_execution(*args: object, **kwargs: object) -> CancelExecutionResult:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
        order.append("drained")
        return CancelExecutionResult(matched=1, cancelled=1, timed_out=timed_out)

    async def publish(session_id: str, *, generation: int | None, channel_id: str) -> None:
        if registered:
            assert observer.cancelled()
            assert order[-1] == "drained"
        pushes.append({"session_id": session_id, "generation": generation, "channel_id": channel_id})
        order.append("push")

    stop_holds: list[str] = []

    def begin_request_stop(session_id: str) -> None:
        stop_holds.append(f"begin:{session_id}")

    def end_request_stop(session_id: str) -> None:
        stop_holds.append(f"end:{session_id}")

    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: (
            SimpleNamespace(
                session_id=session_id,
                generation=2,
                state=RuntimeSessionState.READY,
                executions=(
                    # One live business execution: the pause fence binds to it
                    # and the drain below must cancel exactly this one.
                    SimpleNamespace(
                        execution_id="exec-round-2",
                        request_id="req-round-2",
                        team=SimpleNamespace(observation_only=False),
                    ),
                ),
            )
            if registered else None
        ),
        cancel_execution=AsyncMock(side_effect=cancel_execution),
    )
    lifecycle = SimpleNamespace(
        pause_session=AsyncMock(side_effect=pause_session),
        publish_pause_completed=AsyncMock(side_effect=publish),
        begin_request_stop=begin_request_stop,
        end_request_stop=end_request_stop,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=lifecycle,
    )
    request = AgentRequest(
        request_id="pause-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "team", "intent": "pause"},
    )
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", cancel_agent)
    try:
        response = await runtime.cancel_request(request)
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)

    assert response.ok is True
    assert len(pushes) == int(expect_push)
    if timed_out:
        assert "skipped after cancellation timeout" in caplog.text
        assert "session_id=session-a generation=2" in caplog.text
        assert "observer" in caplog.text
    if registered:
        # A successful lifecycle pause is the single pause entry: the adapter
        # forward only runs as the compat fallback when the lifecycle refused.
        expected_order = ["pause"] + ([] if paused else ["adapter"]) + ["drained"]
        assert order[: len(expected_order)] == expected_order
        assert stop_holds == ["begin:session-a", "end:session-a"]
    else:
        assert stop_holds == []
    if expect_push:
        assert pushes[0] == {
            "channel_id": "web",
            "session_id": "session-a",
            "generation": 2 if registered else None,
        }
    test_logger.info("Pause order=%s pushes=%s", order, len(pushes))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "resumable"),
    [("already_paused", True), ("already_idle", False)],
)
async def test_non_owner_team_pause_does_not_publish_completion(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
    resumable: bool,
) -> None:
    """A fanout target without the local runtime must not close out the pause."""
    monkeypatch.setattr(runtime_service_module.logger, "handlers", [caplog.handler])

    async def cancel_agent(*args: object, **kwargs: object) -> AgentResponse:
        return AgentResponse(
            request_id="pause-request",
            channel_id="web",
            payload={
                "event_type": "chat.interrupt_result",
                "intent": "pause",
                "success": True,
                "work_stopped": True,
                "resumable": resumable,
                "outcome": outcome,
                "has_active_task": resumable,
            },
        )

    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: None,
        cancel_execution=AsyncMock(),
    )
    lifecycle = SimpleNamespace(
        pause_session=AsyncMock(return_value=False),
        publish_pause_completed=AsyncMock(),
        begin_request_stop=lambda session_id: None,
        end_request_stop=lambda session_id: None,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=lifecycle,
    )
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", cancel_agent)

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause-request",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert response.ok is True
    assert response.payload["success"] is True
    assert response.payload["outcome"] == outcome
    lifecycle.pause_session.assert_not_awaited()
    lifecycle.publish_pause_completed.assert_not_awaited()
    coordinator.cancel_execution.assert_not_awaited()
    assert "Skipped Team pause completion without local pause transition" in caplog.text
    assert "session_id=session-a generation=None" in caplog.text
    test_logger.info("Non-owner pause outcome=%s suppressed close-out", outcome)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "resumable"),
    [("already_paused", True), ("already_idle", False)],
)
async def test_repeated_owner_team_pause_does_not_republish_completion(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
    resumable: bool,
) -> None:
    """A repeated pause on the owner stays successful without a second close-out."""
    from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult

    monkeypatch.setattr(runtime_service_module.logger, "handlers", [caplog.handler])
    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(),
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: snapshot,
        cancel_execution=AsyncMock(
            return_value=CancelExecutionResult(matched=0, cancelled=0, timed_out=()),
        ),
    )
    lifecycle = SimpleNamespace(
        pause_session=AsyncMock(
            return_value=PauseSessionResult(
                work_stopped=True,
                resumable=resumable,
                outcome=outcome,
            )
        ),
        publish_pause_completed=AsyncMock(),
        begin_request_stop=lambda session_id: None,
        end_request_stop=lambda session_id: None,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=lifecycle,
    )
    fallback = AsyncMock()
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", fallback)
    fake_team_manager = SimpleNamespace(active_round_request_id=lambda session_id: None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda channel_id=None: fake_team_manager,
    )

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause-request",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert response.ok is True
    assert response.payload["success"] is True
    assert response.payload["outcome"] == outcome
    lifecycle.pause_session.assert_awaited_once()
    lifecycle.publish_pause_completed.assert_not_awaited()
    fallback.assert_not_awaited()
    assert "Skipped Team pause completion without local pause transition" in caplog.text
    assert "session_id=session-a generation=2" in caplog.text
    test_logger.info("Repeated owner pause outcome=%s suppressed close-out", outcome)


@pytest.mark.asyncio
async def test_team_pause_retry_publishes_after_drain_timeout_once(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A timed-out drain defers close-out; an owner retry publishes it once."""
    from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult

    monkeypatch.setattr(runtime_service_module.logger, "handlers", [caplog.handler])
    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(
            SimpleNamespace(
                execution_id="exec-round-2",
                request_id="req-round-2",
                team=SimpleNamespace(observation_only=False),
            ),
        ),
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: snapshot,
        cancel_execution=AsyncMock(
            side_effect=[
                CancelExecutionResult(
                    matched=1, cancelled=0, timed_out=("exec-round-2",),
                ),
                CancelExecutionResult(matched=0, cancelled=0, timed_out=()),
                CancelExecutionResult(matched=0, cancelled=0, timed_out=()),
            ],
        ),
    )
    publish = AsyncMock()
    lifecycle = SimpleNamespace(
        pause_session=AsyncMock(
            side_effect=[
                PauseSessionResult(
                    work_stopped=True, resumable=True, outcome="parked",
                ),
                PauseSessionResult(
                    work_stopped=True, resumable=True, outcome="already_paused",
                ),
                PauseSessionResult(
                    work_stopped=True, resumable=True, outcome="already_paused",
                ),
            ],
        ),
        publish_pause_completed=publish,
        begin_request_stop=lambda session_id: None,
        end_request_stop=lambda session_id: None,
    )
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=lifecycle,
    )
    fallback = AsyncMock()
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", fallback)
    fake_team_manager = SimpleNamespace(active_round_request_id=lambda session_id: None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda channel_id=None: fake_team_manager,
    )
    request = AgentRequest(
        request_id="pause-request",
        channel_id="web",
        session_id="session-a",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "team", "intent": "pause"},
    )

    first = await runtime.cancel_request(request)

    assert first.ok is True
    assert first.payload["outcome"] == "parked"
    publish.assert_not_awaited()
    assert "skipped after cancellation timeout" in caplog.text
    assert "session_id=session-a generation=2" in caplog.text
    caplog.clear()

    retry = await runtime.cancel_request(request)

    assert retry.ok is True
    assert retry.payload["outcome"] == "already_paused"
    publish.assert_awaited_once_with("session-a", generation=2, channel_id="web")
    assert "Skipped Team pause completion without local pause transition" not in caplog.text
    caplog.clear()

    repeated = await runtime.cancel_request(request)

    assert repeated.ok is True
    assert repeated.payload["outcome"] == "already_paused"
    assert publish.await_count == 1
    assert "Skipped Team pause completion without local pause transition" in caplog.text
    assert "session_id=session-a generation=2" in caplog.text
    fallback.assert_not_awaited()
    test_logger.info("Retry after drain timeout published close-out once")


@pytest.mark.asyncio
@pytest.mark.parametrize("new_state", [RuntimeSessionState.READY, RuntimeSessionState.CLOSED])
async def test_team_pause_does_not_push_completion_to_replaced_session(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    new_state: RuntimeSessionState,
) -> None:
    monkeypatch.setattr(runtime_service_module.logger, "handlers", [caplog.handler])
    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(),
    )

    async def cancel_agent(*args: object, **kwargs: object) -> AgentResponse:
        snapshot.generation = 3
        snapshot.state = new_state
        return AgentResponse(request_id="pause", channel_id="web", payload={"success": True})

    # Return independent snapshots so replacement cannot mutate the captured generation.
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: SimpleNamespace(**vars(snapshot)),
        cancel_execution=AsyncMock(return_value=CancelExecutionResult(matched=0, cancelled=0, timed_out=())),
    )
    publish = AsyncMock()
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=SimpleNamespace(
            pause_session=AsyncMock(return_value=False),
            publish_pause_completed=publish,
            begin_request_stop=lambda session_id: None,
            end_request_stop=lambda session_id: None,
        ),
    )
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", cancel_agent)

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert response.ok is True
    publish.assert_not_awaited()
    assert "Skipped stale Team pause completion" in caplog.text
    assert "generation=2 current_generation=3" in caplog.text
    test_logger.info("Suppressed pause completion after Session replacement: state=%s", new_state)


@pytest.mark.asyncio
@pytest.mark.parametrize("fence_refused", [False, True])
async def test_team_pause_fallback_is_fenced_to_snapshot_rounds(
    monkeypatch: pytest.MonkeyPatch,
    fence_refused: bool,
) -> None:
    """The compat adapter pause must carry the snapshotted generation and rounds.

    The lifecycle refused to pause (nothing matched its generation), so the
    request falls back to the adapter; without the injected fence that path
    pauses by session id alone and can stop a newer round or generation.
    """
    from jiuwenswarm.runtime.session.model import (
        TEAM_PAUSE_FENCE_GENERATION_PARAM,
        TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM,
    )
    from jiuwenswarm.server.front.protocol import encode_response

    captured: dict[str, Any] = {}

    async def cancel_agent(agent: object, request: AgentRequest, *, allow_create: bool = False):
        captured["params"] = dict(request.params)
        if fence_refused:
            return AgentResponse(request_id="pause", channel_id="web", payload={
                "event_type": "chat.interrupt_result",
                "success": False,
                "work_stopped": False,
                "resumable": False,
                "outcome": "round_fence_refused",
            })
        return AgentResponse(request_id="pause", channel_id="web", payload={"success": True})

    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(
            SimpleNamespace(
                execution_id="exec-round-16",
                request_id="req-round-16",
                team=SimpleNamespace(observation_only=False),
            ),
            SimpleNamespace(
                execution_id="exec-attach",
                request_id="req-attach",
                team=SimpleNamespace(observation_only=True),
            ),
        ),
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: snapshot,
        cancel_execution=AsyncMock(
            return_value=CancelExecutionResult(matched=1, cancelled=1, timed_out=()),
        ),
    )
    publish = AsyncMock()
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=SimpleNamespace(
            pause_session=AsyncMock(return_value=False),
            publish_pause_completed=publish,
            begin_request_stop=lambda session_id: None,
            end_request_stop=lambda session_id: None,
        ),
    )
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", cancel_agent)

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert captured["params"][TEAM_PAUSE_FENCE_GENERATION_PARAM] == 2
    # Observation-only executions never owned the round, so only the
    # business request fences the fallback pause.
    assert captured["params"][TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM] == ["req-round-16"]
    if fence_refused:
        assert response.ok is False
        assert response.payload["success"] is False
        wire = encode_response(response, response_id="pause-response")
        assert wire["status"] == "failed"
        assert wire["body"]["details"]["outcome"] == "round_fence_refused"
        coordinator.cancel_execution.assert_not_awaited()
        publish.assert_not_awaited()
        return

    assert response.ok is True
    # The drain is bound to the snapshotted business execution: the newer
    # rounds the fence protects are never cancelled here.
    coordinator.cancel_execution.assert_awaited_once_with(
        "session-a",
        execution_id="exec-round-16",
        generation=2,
    )
    publish.assert_awaited_once()
    test_logger.info("Fallback pause carried fence: %s", captured["params"])


@pytest.mark.asyncio
async def test_team_pause_fence_pins_snapshot_round_without_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mailbox-driven round must stay fencable without a live execution.

    A follow-up submitted without waiter finishes its chat.send as a deferred
    short stream, and its round then runs in the Runner pool while the
    execution snapshot only holds observation-only streams. The fence must
    pin the snapshot-time round id, or every pause for such a round is
    refused until the round ends on its own.
    """
    from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult

    captured: dict[str, Any] = {}

    async def pause_session(
        context: object,
        *,
        reason: str,
        channel_id: str | None,
        expected_request_ids: frozenset[str] | None = None,
    ):
        captured["expected_request_ids"] = expected_request_ids
        return PauseSessionResult(
            work_stopped=True,
            resumable=True,
            outcome="parked",
        )

    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(
            # Only an attach observer survives in the snapshot: the business
            # execution of the round's follow-up already finished and left
            # the terminal registry TTL window.
            SimpleNamespace(
                execution_id="exec-attach",
                request_id="req-attach",
                team=SimpleNamespace(observation_only=True),
            ),
        ),
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: snapshot,
        cancel_execution=AsyncMock(
            return_value=CancelExecutionResult(matched=0, cancelled=0, timed_out=()),
        ),
    )
    fake_team_manager = SimpleNamespace(
        active_round_request_id=lambda session_id: "req-mailbox-round",
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda channel_id=None: fake_team_manager,
    )
    forward = AsyncMock()
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", forward)
    publish = AsyncMock()
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=SimpleNamespace(
            pause_session=AsyncMock(side_effect=pause_session),
            publish_pause_completed=publish,
            begin_request_stop=lambda session_id: None,
            end_request_stop=lambda session_id: None,
        ),
    )

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert response.ok is True
    # The round admitted at snapshot time is pinned into the fence even
    # though no business execution for it survives in the snapshot.
    assert captured["expected_request_ids"] == frozenset({"req-mailbox-round"})
    # A successful lifecycle pause is the single pause entry: no fallback.
    forward.assert_not_awaited()
    publish.assert_awaited_once()
    test_logger.info(
        "Mailbox-round pause fence: %s", sorted(captured["expected_request_ids"])
    )


@pytest.mark.asyncio
async def test_team_pause_fence_excludes_round_admitted_after_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the snapshot-time round joins the fence; later rounds stay protected.

    The fence captures the round admitted when the pause was requested, plus
    the snapshot's business executions. A round admitted after the snapshot
    (a message sent while the pause was in flight) never enters the set, so
    once it owns the session the pause is still refused.
    """
    from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult
    from jiuwenswarm.runtime.session.model import (
        TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM,
    )

    captured: dict[str, Any] = {}

    async def pause_session(
        context: object,
        *,
        reason: str,
        channel_id: str | None,
        expected_request_ids: frozenset[str] | None = None,
    ):
        captured["expected_request_ids"] = expected_request_ids
        # The round rotated after the snapshot: the newer round that now
        # owns the session is outside the fence, so the pause is refused.
        return PauseSessionResult(
            work_stopped=False,
            resumable=False,
            outcome="round_fence_refused",
        )

    async def cancel_agent(
        agent: object,
        request: AgentRequest,
        *,
        allow_create: bool = False,
    ):
        captured["params"] = dict(request.params)
        return AgentResponse(request_id="pause", channel_id="web", payload={"success": True})

    snapshot = SimpleNamespace(
        session_id="session-a",
        generation=2,
        state=RuntimeSessionState.READY,
        executions=(
            SimpleNamespace(
                execution_id="exec-round-16",
                request_id="req-round-16",
                team=SimpleNamespace(observation_only=False),
            ),
        ),
    )
    coordinator = SimpleNamespace(
        snapshot_session=lambda session_id: snapshot,
        cancel_execution=AsyncMock(
            return_value=CancelExecutionResult(matched=1, cancelled=1, timed_out=()),
        ),
    )
    fake_team_manager = SimpleNamespace(
        # The round that was running when the pause snapshotted; the newer
        # round admitted afterwards has no reason to appear in the set.
        active_round_request_id=lambda session_id: "req-snapshot-round",
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda channel_id=None: fake_team_manager,
    )
    monkeypatch.setattr("jiuwenswarm.runtime.request.cancel_request", cancel_agent)
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=SimpleNamespace(
            pause_session=AsyncMock(side_effect=pause_session),
            publish_pause_completed=AsyncMock(),
            begin_request_stop=lambda session_id: None,
            end_request_stop=lambda session_id: None,
        ),
    )

    response = await runtime.cancel_request(
        AgentRequest(
            request_id="pause",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert response.ok is True
    # Fence = snapshot business executions + the snapshot-time round id.
    assert captured["expected_request_ids"] == frozenset(
        {"req-round-16", "req-snapshot-round"}
    )
    # The compat fallback carries the same set; the newer round stays out.
    assert captured["params"][TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM] == [
        "req-round-16",
        "req-snapshot-round",
    ]
    # The drain still bounds itself to the snapshotted business execution.
    coordinator.cancel_execution.assert_awaited_once_with(
        "session-a",
        execution_id="exec-round-16",
        generation=2,
    )
    test_logger.info(
        "Post-snapshot round stayed fenced out: %s",
        captured["params"][TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM],
    )


@pytest.mark.asyncio
async def test_team_pause_publication_failure_preserves_completed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish = AsyncMock(side_effect=RuntimeError("Broadcast unavailable"))
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_runtime_lifecycle=SimpleNamespace(publish_pause_completed=publish),
    )
    response = AgentResponse(request_id="pause", channel_id="web", payload={"success": True})
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request",
        AsyncMock(return_value=response),
    )

    result = await runtime.cancel_request(
        AgentRequest(
            request_id="pause",
            channel_id="web",
            session_id="session-a",
            req_method=ReqMethod.CHAT_CANCEL,
            params={"mode": "team", "intent": "pause"},
        )
    )

    assert result is response
    publish.assert_awaited_once()
    test_logger.info("Broadcast failure did not replace the pause response")


@pytest.mark.asyncio
async def test_team_observer_alone_does_not_keep_session_running() -> None:
    from contextlib import aclosing

    from jiuwenswarm.runtime.session import RuntimeSessionCoordinator

    coordinator = RuntimeSessionCoordinator()
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
    )
    sid = "observer-only"
    await coordinator.register_session(sid, "web")

    async def operation(context: TeamExecutionContext) -> AsyncIterator[str]:
        yield "ready"
        await asyncio.Event().wait()

    def stream(request_id: str, observer: bool) -> AsyncIterator[str]:
        return coordinator.run_team_stream(
            sid, request_id, SessionWorkKind.TEAM_REQUEST, operation,
            details=TeamExecutionDetails(
                waiter_kind=TeamWaiterKind.PERSISTENT,
                observation_only=observer,
            ),
        )

    try:
        async with aclosing(stream("attach", True)) as observer:
            assert await anext(observer) == "ready"
            assert not runtime.is_session_running(sid)
            assert not runtime.is_session_running(sid, ignore_heartbeats=True)
            async with aclosing(stream("owner", False)) as owner:
                assert await anext(owner) == "ready"
                assert runtime.is_session_running(sid)
            assert not runtime.is_session_running(sid)
    finally:
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["pause", "cancel"])
async def test_team_pause_retains_attach_for_later_mailbox_output(
    monkeypatch: pytest.MonkeyPatch,
    intent: str,
) -> None:
    from contextlib import AsyncExitStack, aclosing

    from jiuwenswarm.agents.harness.team import TeamManager
    from jiuwenswarm.runtime.session import RuntimeSessionCoordinator
    from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _consume_attach_only_stream

    coordinator = RuntimeSessionCoordinator()
    session = await coordinator.register_session("session-a", "web")
    manager = TeamManager()
    manager.bind_generation("session-a", session.generation)
    from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult

    monkeypatch.setattr(
        manager,
        "pause_session_runtime",
        AsyncMock(
            return_value=PauseSessionResult(
                work_stopped=True,
                resumable=True,
                outcome="parked",
            )
        ),
    )
    monkeypatch.setattr(manager, "stop_session_runtime", AsyncMock(return_value=True))
    lifecycle = TeamSessionLifecycleAdapter(coordinator=coordinator, team_manager=manager)
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=lifecycle,
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.request.cancel_request",
        AsyncMock(
            return_value=AgentResponse(
                request_id="interrupt",
                channel_id="web",
                payload={"success": True},
            ),
        ),
    )
    attached = asyncio.Event()
    business_started = asyncio.Event()
    terminal_seen = asyncio.Event()
    next_round_seen = asyncio.Event()
    payloads: list[dict[str, Any]] = []
    request = AgentRequest(
        request_id="attach",
        channel_id="web",
        session_id="session-a",
        params={"mode": "team", TEAM_ATTACH_ONLY_PARAM: True},
    )
    startup = AsyncExitStack()

    async def signal_attached() -> None:
        attached.set()

    startup.push_async_callback(signal_attached)

    async def observe() -> None:
        stream = coordinator.run_team_stream(
            "session-a",
            "attach",
            SessionWorkKind.TEAM_REQUEST,
            lambda context: _consume_attach_only_stream(
                request=request,
                team_manager=manager,
                startup=startup,
                generation=context.session.generation,
            ),
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
        )
        async with aclosing(stream):
            async for chunk in stream:
                payloads.append(chunk.payload)
                if chunk.payload.get("is_processing") is False:
                    terminal_seen.set()
                if chunk.payload.get("content") == "mailbox reply after pause":
                    next_round_seen.set()

    async def business_operation(context: TeamExecutionContext) -> AsyncIterator[dict[str, Any]]:
        manager.add_waiter("session-a", "business", asyncio.Queue(), generation=context.session.generation)
        business_started.set()
        try:
            await asyncio.Event().wait()
            yield {}
        finally:
            manager.remove_waiter("session-a", "business", generation=context.session.generation)

    async def business() -> None:
        stream = coordinator.run_team_stream(
            "session-a",
            "business",
            SessionWorkKind.TEAM_REQUEST,
            business_operation,
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        )
        async with aclosing(stream):
            async for _chunk in stream:
                pass

    observer = asyncio.create_task(observe())
    worker = asyncio.create_task(business())
    try:
        await asyncio.wait_for(attached.wait(), timeout=2)
        await asyncio.wait_for(business_started.wait(), timeout=2)
        await runtime.cancel_request(
            AgentRequest(
                request_id="interrupt",
                channel_id="web",
                session_id="session-a",
                req_method=ReqMethod.CHAT_CANCEL,
                params={"mode": "team", "intent": intent},
            )
        )
        await asyncio.gather(worker, return_exceptions=True)
        assert worker.cancelled()
        if intent == "pause":
            await asyncio.wait_for(terminal_seen.wait(), timeout=2)
            assert not observer.done()
            assert [rid for rid, _queue in manager.get_waiters("session-a")] == ["attach"]
            executions = coordinator.snapshot_session("session-a").executions
            attach = next(item for item in executions if item.request_id == "attach")
            assert attach.state is SessionExecutionState.WAITING_FOR_INPUT
            assert attach.cancellation_requested is False
            assert sum(item.get("is_processing") is False for item in payloads) == 1
            coordinator.resume_waiting_for_input("session-a", session.generation)
            await manager.broadcast_event(
                "session-a",
                {"event_type": "chat.delta", "content": "mailbox reply after pause"},
            )
            await asyncio.wait_for(next_round_seen.wait(), timeout=2)
            await coordinator.close_session("session-a")
            await asyncio.gather(observer, return_exceptions=True)
            assert observer.cancelled()
        else:
            await asyncio.gather(observer, return_exceptions=True)
            assert observer.cancelled()
            assert manager.get_waiters("session-a") == []
    finally:
        observer.cancel()
        worker.cancel()
        await asyncio.gather(observer, worker, return_exceptions=True)
        await coordinator.close_session("session-a")
    assert manager.get_waiters("session-a") == []
    test_logger.info("Team interrupt=%s preserved observations only for pause", intent)


@pytest.mark.asyncio
async def test_cancel_and_cleanup_session_are_runtime_operations() -> None:
    manager = FakeAgentManager()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    await runtime.start()
    request = AgentRequest(
        request_id="cancel-request",
        channel_id="process_cli",
        session_id="process-cli-session",
        req_method=ReqMethod.CHAT_CANCEL,
        params={},
    )

    response = await runtime.cancel_request(request)
    cleaned = await runtime.cleanup_session(
        channel_id="process_cli",
        session_id="process-cli-session",
    )

    assert response.ok is True
    assert response.payload["event_type"] == "chat.interrupt_result"
    assert cleaned is True
    assert manager.cleanup_session_calls == [
        ("process_cli", "process-cli-session")
    ]


@pytest.mark.asyncio
async def test_cancel_all_inflight_work_delegates_without_starting_runtime() -> None:
    manager = FakeAgentManager()
    initializer = AsyncMock()
    runtime = AgentRuntime(agent_manager=manager, initializer=initializer)
    excluded = ("heartbeat-session",)

    await runtime.cancel_all_inflight_work(
        reason="[gateway ws closed] ",
        exclude_session_ids=excluded,
    )

    assert manager.cancel_calls == ["[gateway ws closed] "]
    assert manager.cancel_exclusion_calls == [{"heartbeat-session"}]
    assert runtime.started is False
    initializer.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_all_materializes_generator_for_every_agent() -> None:
    from jiuwenswarm.server.runtime.agent_manager import AgentManager

    class RecordingCancelAgent:
        def __init__(self) -> None:
            self.calls: list[tuple[str, set[str]]] = []

        async def cancel_inflight_work(
            self,
            reason: str,
            *,
            exclude_session_ids: Iterable[str] | None = None,
        ) -> None:
            self.calls.append((reason, set(exclude_session_ids or ())))

    first = RecordingCancelAgent()
    second = RecordingCancelAgent()
    manager = AgentManager()
    manager.agents = cast(
        Any,
        {
            "tui": {
                "first": first,
                "second": second,
            }
        },
    )
    initializer = AsyncMock()
    runtime = AgentRuntime(agent_manager=manager, initializer=initializer)
    exclusions = (session_id for session_id in ("heartbeat-1", "heartbeat-2"))

    await runtime.cancel_all_inflight_work(
        reason="[gateway ws closed] ",
        exclude_session_ids=exclusions,
    )

    expected = [
        (
            "[gateway ws closed] ",
            {"heartbeat-1", "heartbeat-2"},
        )
    ]
    assert first.calls == expected
    assert second.calls == expected
    assert runtime.started is False
    initializer.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_all_inflight_work_rejects_closed_runtime() -> None:
    manager = FakeAgentManager()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
    await runtime.close()
    manager.cancel_calls.clear()
    manager.cancel_exclusion_calls.clear()

    with pytest.raises(RuntimeStateError, match="runtime is already closed"):
        await runtime.cancel_all_inflight_work()

    assert manager.cancel_calls == []
    assert manager.cancel_exclusion_calls == []


@pytest.mark.asyncio
async def test_cancel_resolves_same_composed_mode_and_project_as_execution() -> None:
    class RecordingManager(FakeAgentManager):
        def __init__(self) -> None:
            super().__init__()
            self.nowait_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def get_agent_nowait(self, *args: object, **kwargs: object) -> object:
            self.nowait_calls.append((args, kwargs))
            return self.agent

    manager = RecordingManager()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
    request = AgentRequest(
        request_id="cancel-code-project",
        channel_id="tui",
        session_id="session-code-project",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "mode": "agent",
            "work_mode": "code",
            "project_dir": "D:/workspace/project-a",
        },
    )

    await runtime.cancel_request(request)

    assert manager.nowait_calls == [
        (
            ("tui",),
            {
                "mode": "code",
                "project_dir": "D:/workspace/project-a",
                "sub_mode": "normal",
            },
        )
    ]


@pytest.mark.asyncio
async def test_cancel_resolves_project_id_inside_target_runtime(monkeypatch) -> None:
    class RecordingManager(FakeAgentManager):
        def __init__(self) -> None:
            super().__init__()
            self.nowait_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def get_agent_nowait(self, *args: object, **kwargs: object) -> object:
            self.nowait_calls.append((args, kwargs))
            return self.agent

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.project_store.get_project_dir_by_id",
        lambda project_id: (
            "D:/workspace/project-from-id" if project_id == "project-a" else ""
        ),
    )
    manager = RecordingManager()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
    request = AgentRequest(
        request_id="cancel-project-id",
        channel_id="tui",
        session_id="cron-session",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "mode": "agent",
            "work_mode": "code",
            "project_id": "project-a",
        },
    )

    response = await runtime.cancel_request(request)

    assert response.ok is True
    assert manager.nowait_calls == [
        (
            ("tui",),
            {
                "mode": "code",
                "project_dir": "D:/workspace/project-from-id",
                "sub_mode": "normal",
            },
        )
    ]


@pytest.mark.asyncio
async def test_cleanup_session_does_not_require_runtime_start() -> None:
    manager = FakeAgentManager()
    plan = FakePlanController()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=plan,
    )

    cleaned = await runtime.cleanup_session(
        channel_id="tui",
        session_id="disconnect-during-start",
    )

    assert cleaned is True
    assert runtime.started is False
    assert manager.cleanup_session_calls == [
        ("tui", "disconnect-during-start")
    ]
    assert plan.reset_calls == ["disconnect-during-start"]


@pytest.mark.asyncio
async def test_cleanup_session_can_defer_plan_reset_for_transactional_delete() -> None:
    manager = FakeAgentManager()
    plan = FakePlanController()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=plan,
    )

    cleaned = await runtime.cleanup_session(
        channel_id="web",
        session_id="transactional-delete",
        reset_plan_state=False,
    )

    assert cleaned is True
    assert manager.cleanup_session_calls == [("web", "transactional-delete")]
    assert plan.reset_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cleanup_error",
    [RuntimeError("cleanup failed"), asyncio.CancelledError()],
)
async def test_cleanup_session_preserves_plan_and_original_failure(
    cleanup_error: BaseException,
) -> None:
    manager = FakeAgentManager()
    manager.cleanup_session_error = cleanup_error
    plan = FakePlanController()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=plan,
    )

    with pytest.raises(type(cleanup_error)) as caught:
        await runtime.cleanup_session(
            channel_id="web",
            session_id="cleanup-failure-session",
        )

    assert caught.value is cleanup_error
    assert manager.cleanup_session_calls == [
        ("web", "cleanup-failure-session")
    ]
    assert plan.reset_calls == []


@pytest.mark.asyncio
async def test_answer_interaction_preserves_contract_and_lifecycle_order() -> None:
    order: list[str] = []

    class InteractionAgent(FakeAgent):
        async def process_message(self, request: AgentRequest) -> AgentResponse:
            order.append("process")
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event_type": "chat.interaction_answered",
                    "interaction_id": "interaction-1",
                },
                metadata={"source": "interaction"},
                agent_ref={"mode": "agent", "id": "interaction-agent"},
            )

    class InteractionManager(FakeAgentManager):
        async def begin_foreground_chat(self) -> None:
            order.append("foreground.begin")
            await super().begin_foreground_chat()

        async def end_foreground_chat(self) -> None:
            order.append("cleanup.foreground")
            await super().end_foreground_chat()

    class InteractionPlanController(FakePlanController):
        async def ensure_state(
            self,
            *args: object,
        ) -> PlanStateResult:
            order.append("plan.ensure")
            return PlanStateResult()

        async def check_post_process_exit(
            self,
            *args: object,
        ) -> list[dict[str, object]]:
            order.append("cleanup.plan")
            return []

    async def initialize() -> None:
        order.append("start")

    manager = InteractionManager()
    manager.agent = InteractionAgent()

    class InteractionRuntime(AgentRuntime):
        async def _prepare_chat_turn(
            self,
            request: AgentRequest,
            channel_id: str,
            *,
            sync_metadata: bool = True,
        ) -> tuple[str, str | None, object]:
            order.append("prepare")
            assert channel_id == "web"
            assert sync_metadata is True
            return "agent", "normal", manager.agent

    runtime = InteractionRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=InteractionPlanController(),
    )

    async def trigger_hook(_request: AgentRequest) -> None:
        order.append("hook")

    runtime._trigger_before_chat_request_hook = trigger_hook
    request = AgentRequest(
        request_id="answer-request",
        channel_id="web",
        session_id="answer-session",
        req_method=ReqMethod.CHAT_ANSWER,
        params={
            "interaction_id": "interaction-1",
            "answer": "approve",
            "mode": "agent",
            "work_mode": "work",
        },
        metadata={"client": "web"},
    )

    events = await runtime.answer_interaction(request)

    assert order == [
        "start",
        "hook",
        "foreground.begin",
        "prepare",
        "plan.ensure",
        "process",
        "cleanup.plan",
        "cleanup.foreground",
    ]
    assert manager.foreground_calls == ["begin", "end"]
    assert len(events) == 1
    assert events[0].to_dict() == {
        "request_id": "answer-request",
        "channel_id": "web",
        "session_id": "answer-session",
        "payload": {
            "event_type": "chat.interaction_answered",
            "interaction_id": "interaction-1",
        },
        "agent_ref": {"mode": "agent", "id": "interaction-agent"},
        "metadata": {"source": "interaction"},
        "is_complete": True,
        "ok": True,
    }


@pytest.mark.asyncio
async def test_answer_interaction_rejects_non_answer_before_runtime_start() -> None:
    manager = FakeAgentManager()
    manager.agent = SimpleNamespace(process_message=AsyncMock())
    initializer = AsyncMock()
    runtime = AgentRuntime(agent_manager=manager, initializer=initializer)
    request = AgentRequest(
        request_id="not-an-answer",
        channel_id="web",
        session_id="answer-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    with pytest.raises(ValueError) as exc_info:
        await runtime.answer_interaction(request)

    assert str(exc_info.value) == ("interaction answer must use ReqMethod.CHAT_ANSWER")
    assert runtime.started is False
    initializer.assert_not_awaited()
    assert manager.foreground_calls == []
    assert manager.agent_calls == []
    manager.agent.process_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_answer_interaction_forwards_runtime_execution_options() -> None:
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(),
        initializer=AsyncMock(),
    )
    request = AgentRequest(
        request_id="answer-options",
        channel_id="tui",
        session_id="answer-session",
        req_method=ReqMethod.CHAT_ANSWER,
        params={"answer": "approve"},
    )
    control_handler = AsyncMock()
    expected_events = [
        RuntimeEvent(
            request_id=request.request_id,
            channel_id=request.channel_id,
            session_id=request.session_id,
            payload={"event_type": "chat.final", "content": "done"},
            is_complete=True,
        )
    ]
    runtime.invoke = AsyncMock(return_value=expected_events)

    events = await runtime.answer_interaction(
        request,
        trigger_hook=False,
        on_control_event=control_handler,
    )

    assert events is expected_events
    runtime.invoke.assert_awaited_once_with(
        request,
        trigger_hook=False,
        on_control_event=control_handler,
    )


@pytest.mark.asyncio
async def test_pending_interaction_blocks_heartbeat_until_matching_answer() -> None:
    admission = SessionRunAdmission()

    manager = FakeAgentManager()
    manager.agent = AskUserAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
        admission_controller=admission,
    )
    session_id = "ask-user-session"
    request = AgentRequest(
        request_id="ask-user-request",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "ask", "mode": "agent", "work_mode": "work"},
        is_stream=True,
    )

    events = [event async for event in runtime.stream(request, trigger_hook=False)]

    assert [event.event_type for event in events] == ["chat.ask_user_question"]
    assert admission.has_pending_interaction(session_id) is True
    assert await admission.try_begin_heartbeat(session_id, "heartbeat-1") is False

    answer = AgentRequest(
        request_id="answer-request",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "request_id": "call_ask_user",
            "answers": [{"question": "choose", "selected_options": ["A"]}],
            "source": "ask_user_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
        is_stream=True,
    )
    answer_events = [
        event async for event in runtime.stream(answer, trigger_hook=False)
    ]

    assert [event.event_type for event in answer_events] == ["chat.final"]
    assert admission.has_pending_interaction(session_id) is False
    assert await admission.try_begin_heartbeat(session_id, "heartbeat-2") is True
    await admission.end_heartbeat(session_id, "heartbeat-2")


class ResumingAskUserAgent(AskUserAgent):
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        if params.get("answers"):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "answered"},
            )
        return await super().process_message(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stale_ask_user_answer_resumes_via_normal_chat_round(streaming: bool) -> None:
    admission = SessionRunAdmission()

    class InteractionManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent

    session_id = f"ask-user-stale-session-{streaming}"
    manager = InteractionManager()
    manager.agent = ResumingAskUserAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
        admission_controller=admission,
    )
    # Post-restart state: no prior execution is waiting for this answer.
    answer = AgentRequest(
        request_id="stale-answer-request",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "request_id": "call_ask_user",
            "answers": [{"question": "choose", "selected_options": ["A"]}],
            "source": "ask_user_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
        is_stream=streaming,
    )

    try:
        if streaming:
            events = [
                event async for event in runtime.stream(answer, trigger_hook=False)
            ]
        else:
            events = await runtime.invoke(answer, trigger_hook=False)
        assert [event.event_type for event in events] == ["chat.final"]
        assert admission.has_pending_interaction(session_id) is False
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_session_input_waits_for_agent_late_registration_race() -> None:
    """竞态回归：轮次快照已登记（进入补充输入分支）但 agent 适配器晚 2 拍注册
    （session_assembler 冷启动窗口）——补充输入必须等待其上线并正常投递，
    不得按「session has no active agent」误杀。"""

    class _LateRegisterManager(FakeAgentManager):
        def __init__(self, agent):
            super().__init__()
            self.agent = agent
            self._pending = 2

        def get_agent_for_session_nowait(self, channel_id: str, session_id: str):
            if self._pending > 0:
                self._pending -= 1
                return None
            return self.agent

    class _SupplementAgent:
        async def deliver_session_input(self, request):
            yield AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "steered"},
            )

    manager = _LateRegisterManager(_SupplementAgent())
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    async def _fake_manager(_request):
        return manager

    runtime._get_request_manager = _fake_manager
    request = AgentRequest(
        request_id="race-supplement-request",
        channel_id="web",
        session_id="race-supplement-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "补充输入", "mode": "agent", "work_mode": "work",
                "input_mode": "steer"},
        is_stream=True,
    )
    try:
        events = [
            ev async for ev in runtime._stream_session_input_started(request, "web")
        ]
        assert [ev.event_type for ev in events][-1] == "chat.final"
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stale_permission_answer_still_requires_active_execution(streaming: bool) -> None:
    class InteractionManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent

    manager = InteractionManager()
    manager.agent = AskUserAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    answer = AgentRequest(
        request_id="stale-permission-request",
        channel_id="web",
        session_id=f"permission-stale-session-{streaming}",
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "request_id": "call_ask_user",
            "answers": [{"card_id": "opaque-card", "selected_options": ["allow"]}],
            "source": "permission_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
        is_stream=streaming,
    )

    try:
        with pytest.raises(RuntimeError, match="session has no active execution"):
            if streaming:
                async for _event in runtime.stream(answer, trigger_hook=False):
                    pass
            else:
                await runtime.invoke(answer, trigger_hook=False)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stale_ask_user_answer_resumes_on_idle_reregistered_session(streaming: bool) -> None:
    """A re-registered idle session (heartbeat/reconnect after restart) still recovers.

    The post-restart session record exists, so the cold-session probe alone
    would fail; with every execution settled the stale answer must still be
    routed to the chat round.
    """
    admission = SessionRunAdmission()

    class InteractionManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent

    session_id = f"ask-user-reregistered-session-{streaming}"
    manager = InteractionManager()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
        admission_controller=admission,
    )
    # First a plain turn: registers the session and settles.
    manager.agent = FakeAgent()
    first = AgentRequest(
        request_id="reregister-first-turn",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
        is_stream=True,
    )
    await _collect_events(runtime.stream(first, trigger_hook=False))

    # Then the stale ask_user answer on the now-idle session.
    manager.agent = ResumingAskUserAgent()
    answer = AgentRequest(
        request_id="reregister-stale-answer",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "request_id": "call_ask_user",
            "answers": [{"question": "choose", "selected_options": ["A"]}],
            "source": "ask_user_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
        is_stream=streaming,
    )

    try:
        if streaming:
            events = [event async for event in runtime.stream(answer, trigger_hook=False)]
        else:
            events = await runtime.invoke(answer, trigger_hook=False)
        assert [event.event_type for event in events] == ["chat.final"]
        assert admission.has_pending_interaction(session_id) is False
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_wrong_ask_user_answer_rejected_while_interaction_waits() -> None:
    """A wrong-id answer must not reach the agent while another interaction waits."""
    admission = SessionRunAdmission()

    class InteractionManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent

    session_id = "ask-user-wrong-id-session"
    manager = InteractionManager()
    manager.agent = AskUserAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
        admission_controller=admission,
    )
    original = AgentRequest(
        request_id="wrong-id-original",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "ask", "mode": "agent", "work_mode": "work"},
        is_stream=True,
    )
    events = [event async for event in runtime.stream(original, trigger_hook=False)]
    assert [event.event_type for event in events] == ["chat.ask_user_question"]
    assert admission.has_pending_interaction(session_id) is True

    wrong = AgentRequest(
        request_id="wrong-id-answer",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "request_id": "some-other-question",
            "answers": [{"question": "choose", "selected_options": ["A"]}],
            "source": "ask_user_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
        is_stream=True,
    )

    try:
        with pytest.raises(RuntimeError, match="session has no active execution"):
            async for _event in runtime.stream(wrong, trigger_hook=False):
                pass
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("action", ["set", "resume"])
async def test_goal_start_waits_for_active_session_message(streaming, action) -> None:
    admission = SessionRunAdmission()
    manager = FakeAgentManager()
    entered = asyncio.Event()

    class GoalAgent(FakeAgent):
        async def process_message(self, request):
            entered.set()
            return await super().process_message(request)

        async def process_message_stream(self, request):
            entered.set()
            async for chunk in super().process_message_stream(request):
                yield chunk

    manager.agent = GoalAgent()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(),
        plan_controller=FakePlanController(), admission_controller=admission,
    )
    sid = f"goal-mailbox-{action}-{streaming}"
    await admission.begin_session_message(sid, "mailbox-run")
    request = AgentRequest(
        request_id="goal", session_id=sid, channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL, is_stream=streaming,
        params={"mode": "agent", "action": action, "objective": "finish"},
    )
    task = asyncio.create_task(
        _collect_events(runtime.stream(request, trigger_hook=False))
        if streaming else runtime.invoke(request, trigger_hook=False)
    )
    try:
        # Wait until the runtime has either queued admission or called the agent.
        async with asyncio.timeout(1):
            while not admission.is_user_active(sid) and not entered.is_set():
                await asyncio.sleep(0)
        assert not entered.is_set()
        await admission.end_session_message(sid, "mailbox-run")
        await asyncio.wait_for(task, timeout=1)
        assert entered.is_set()
        assert not admission.is_user_active(sid)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await admission.end_session_message(sid, "mailbox-run")
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("action", [None, "get", " GET "])
async def test_slow_goal_read_does_not_publish_running_session_work(streaming, action) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    class GoalReader(FakeAgent):
        async def process_message(self, request):
            entered.set()
            await release.wait()
            return await super().process_message(request)

        async def process_message_stream(self, request):
            entered.set()
            await release.wait()
            async for chunk in super().process_message_stream(request):
                yield chunk

    manager = FakeAgentManager()
    manager.agent = GoalReader()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    sid = "readonly-goal-session"
    params = {"mode": "agent"}
    if action is not None:
        params["action"] = action
    query = AgentRequest(
        request_id="goal-observer", session_id=sid, channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL, is_stream=streaming, params=params,
    )
    task = asyncio.create_task(
        _collect_events(runtime.stream(query, trigger_hook=False))
        if streaming else runtime.invoke(query, trigger_hook=False)
    )
    try:
        await asyncio.wait_for(entered.wait(), 1)
        snapshot = runtime.get_session_snapshot(sid)
        assert snapshot is None or snapshot.executions == ()
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["pause", "cancel"])
async def test_goal_stop_releases_waiting_session_message(stop) -> None:
    admission = SessionRunAdmission()
    entered, release = asyncio.Event(), asyncio.Event()

    class GoalAgent(FakeAgent):
        async def process_message_stream(self, request):
            entered.set()
            await release.wait()
            async for chunk in super().process_message_stream(request):
                yield chunk

        async def process_message(self, request):
            assert request.params["action"] == "pause"
            release.set()
            return await super().process_message(request)

    manager = FakeAgentManager()
    manager.agent = GoalAgent()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(),
        plan_controller=FakePlanController(), admission_controller=admission,
    )
    sid = f"goal-stop-mailbox-{stop}"
    request = AgentRequest(
        request_id="goal", session_id=sid, channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL, is_stream=True,
        params={"mode": "agent", "action": "set", "objective": "finish"},
    )
    task = asyncio.create_task(_collect_events(runtime.stream(request, trigger_hook=False)))
    message = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        message = asyncio.create_task(admission.begin_session_message(sid, "run-1"))
        await asyncio.sleep(0)
        assert not message.done()
        if stop == "cancel":
            task.cancel()
        else:
            pause = AgentRequest(
                request_id="pause", session_id=sid, channel_id="web",
                req_method=ReqMethod.COMMAND_GOAL,
                params={"mode": "agent", "action": "pause"},
            )
            await asyncio.wait_for(runtime.invoke(pause, trigger_hook=False), 1)
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(message, 1)
        assert not admission.is_user_active(sid)
    finally:
        task.cancel()
        if message is not None:
            message.cancel()
            await asyncio.gather(message, return_exceptions=True)
        await asyncio.gather(task, return_exceptions=True)
        await admission.end_session_message(sid, "run-1")
        await runtime.close()


@pytest.mark.asyncio
async def test_session_message_waits_for_goal_after_output_stream_ends() -> None:
    admission = SessionRunAdmission()

    class GoalAgent(FakeAgent):
        goal_active = True

        def has_active_goal(self, session_id):
            return self.goal_active

    class GoalManager(FakeAgentManager):
        def has_active_goal(self, channel_id, session_id):
            return self.agent.has_active_goal(session_id)

    manager = GoalManager()
    manager.agent = GoalAgent()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(),
        plan_controller=FakePlanController(), admission_controller=admission,
    )
    sid = "goal-background-mailbox"
    request = AgentRequest(
        request_id="goal", session_id=sid, channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL, is_stream=True,
        params={"mode": "agent", "action": "set", "objective": "finish"},
    )
    await _collect_events(runtime.stream(request, trigger_hook=False))
    assert not admission.is_user_active(sid)
    message = asyncio.create_task(admission.begin_session_message(sid, "run-1"))
    try:
        await asyncio.sleep(0)
        assert not message.done()
        # A different session remains usable while this Goal runs.
        await asyncio.wait_for(admission.begin_session_message("other", "run-2"), 1)
        await admission.end_session_message("other", "run-2")
        # No foreground event is required to wake the waiting mailbox.
        manager.agent.goal_active = False
        await asyncio.wait_for(message, timeout=1)
    finally:
        message.cancel()
        await asyncio.gather(message, return_exceptions=True)
        await admission.end_session_message(sid, "run-1")
        await runtime.close()


@pytest.mark.asyncio
async def test_stale_answer_does_not_clear_current_pending_interaction() -> None:
    admission = SessionRunAdmission()
    await admission.mark_interaction_pending("session-1", "current-question")

    await admission.begin_user("session-1")
    await admission.clear_interaction_pending("session-1", "stale-question")
    await admission.end_user("session-1")

    assert admission.has_pending_interaction("session-1") is True
    assert await admission.try_begin_heartbeat("session-1", "heartbeat-1") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_method", "request_params", "expected_work_kind"),
    [
        (
            ReqMethod.CHAT_SEND,
            {"query": "choose", "mode": "agent", "work_mode": "work"},
            "chat_stream",
        ),
        (
            ReqMethod.COMMAND_GOAL,
            {
                "action": "set",
                "objective": "finish the task",
                "mode": "agent",
                "work_mode": "work",
            },
            "goal_stream",
        ),
    ],
)
async def test_interrupt_answer_resumes_session_execution_after_stream_ends(
    request_method: ReqMethod,
    request_params: dict[str, object],
    expected_work_kind: str,
) -> None:
    class InteractionAgent(FakeAgent):
        async def process_message_stream(self, request: AgentRequest):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.ask_user_question",
                    "request_id": "call_ask_user",
                    "source": "ask_user_interrupt",
                    "questions": [],
                },
            )

        async def deliver_control_input(self, request: AgentRequest):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "continued"},
                is_complete=True,
            )

    manager = FakeAgentManager()
    manager.agent = InteractionAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime._trigger_before_chat_request_hook = AsyncMock()
    # Keep parameter cases separate from asynchronous metadata writes.
    session_id = f"ask-user-stream-session-{expected_work_kind}"
    original = AgentRequest(
        request_id="original",
        channel_id="web",
        session_id=session_id,
        req_method=request_method,
        is_stream=True,
        params=request_params,
    )
    original_events = await _collect_events(runtime.stream(original, trigger_hook=False))
    assert [event.event_type for event in original_events] == [
        "chat.ask_user_question"
    ]
    waiting_snapshot = runtime._session_coordinator.snapshot_session(session_id)
    assert waiting_snapshot is not None
    parent = next(
        item
        for item in waiting_snapshot.executions
        if item.work_kind.value == expected_work_kind
    )
    assert parent.state.value == "waiting_for_control"

    answer = AgentRequest(
        request_id="answer-dispatch",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={
            "query": "",
            "request_id": "call_ask_user",
            "answers": [{"question": "选择方案", "selected_options": ["A"]}],
            "source": "ask_user_interrupt",
            "mode": "agent",
            "work_mode": "work",
        },
    )
    control_events = await asyncio.wait_for(
        _collect_events(runtime.stream(answer, trigger_hook=False)),
        timeout=0.2,
    )
    assert [event.event_type for event in control_events] == ["chat.final"]
    assert control_events[0].payload["content"] == "continued"
    snapshot = runtime._session_coordinator.snapshot_session(session_id)
    assert snapshot is not None
    control = next(
        item
        for item in snapshot.executions
        if item.work_kind.value == "control_input"
    )
    assert control.parent_execution_id == parent.execution_id
    completed_parent = next(
        item for item in snapshot.executions if item.execution_id == parent.execution_id
    )
    assert completed_parent.state.value == "succeeded"
    assert control.state.value == "succeeded"


@pytest.mark.asyncio
async def test_stream_uses_selected_existing_agent_and_runtime_events() -> None:
    manager = FakeAgentManager()
    plan = FakePlanController()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=plan,
    )

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime._trigger_before_chat_request_hook = no_hook
    request = AgentRequest(
        request_id="stream-request",
        channel_id="process_cli",
        session_id=None,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    events = [event async for event in runtime.stream(request)]

    assert [event.event_type for event in events] == ["chat.delta", "chat.final"]
    assert events[-1].is_complete is True
    assert manager.foreground_calls == ["begin", "end"]


@pytest.mark.asyncio
async def test_stream_preserves_none_terminal_sentinel() -> None:
    manager = FakeAgentManager()
    manager.agent = TerminalSentinelAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime._trigger_before_chat_request_hook = AsyncMock()
    request = AgentRequest(
        request_id="terminal-sentinel-request",
        channel_id="web",
        session_id="terminal-sentinel-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "team", "work_mode": "work"},
    )

    events = [event async for event in runtime.stream(request)]

    assert len(events) == 1
    assert events[0].payload is None
    assert events[0].event_type == ""
    assert events[0].is_complete is True
    assert events[0].metadata == {"route": "stream"}
    assert events[0].to_dict()["payload"] is None


@pytest.mark.asyncio
async def test_stream_preserves_cancellation_and_checks_plan_exit() -> None:
    manager = FakeAgentManager()
    manager.agent = CancellingAgent()
    plan = FakePlanController()
    plan.check_post_process_exit = AsyncMock(return_value=[])

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=plan,
    )

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime._trigger_before_chat_request_hook = no_hook
    request = AgentRequest(
        request_id="cancelled-stream-request",
        channel_id="process_cli",
        session_id=None,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    with pytest.raises(asyncio.CancelledError):
        async for _event in runtime.stream(request):
            pass

    assert manager.foreground_calls == ["begin", "end"]
    plan.check_post_process_exit.assert_awaited_once()


@pytest.mark.asyncio
async def test_closed_runtime_cannot_restart() -> None:
    manager = FakeAgentManager()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    await runtime.close()

    with pytest.raises(RuntimeStateError, match="already closed"):
        await runtime.start()


@pytest.mark.asyncio
async def test_close_still_cleans_up_when_cancel_fails() -> None:
    manager = FakeAgentManager()
    manager.cancel_error = RuntimeError("cancel failed")
    runtime = AgentRuntime(agent_manager=manager)

    with pytest.raises(RuntimeError, match="cancel failed"):
        await runtime.close()

    assert manager.cleanup_calls == 1
    assert runtime.closed is True


@pytest.mark.asyncio
async def test_close_retries_retained_adapter_owner_before_releasing_dependencies(monkeypatch) -> None:
    from jiuwenswarm.runtime.kernel import KernelIdentity, ResourceKernel, ResourceKey
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.agent_adapter.session_assembler import SessionAssembler
    from jiuwenswarm.server.runtime.agent_manager import AgentManager

    kernel = ResourceKernel()
    identity = KernelIdentity("owner", "data", "project", "agent", "def", "cap", "cfg")
    lease = kernel.acquire(ResourceKey(identity, "model", "selected", "", "", ""), object)
    attempts = 0

    async def cleanup_child():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("SDK stop is incomplete")
        await lease.release()

    assembler = SessionAssembler(SimpleNamespace())
    assembler.failed_cleanup["retained-session"] = SimpleNamespace(cleanup=cleanup_child)
    adapter = SimpleNamespace(cleanup=assembler.cleanup_children)
    facade = object.__new__(JiuWenSwarm)
    facade._adapter = adapter
    facade._session_manager = SimpleNamespace(close_all_sessions=AsyncMock())
    manager = AgentManager()
    manager.cancel_all_inflight_work = AsyncMock()
    manager.agents["web"] = {"agent-mode": facade}
    healthy = SimpleNamespace(cleanup=AsyncMock())
    manager.agents["web"]["healthy-mode"] = healthy
    application_lease = SimpleNamespace(release=AsyncMock())
    runtime = AgentRuntime(agent_manager=manager, resource_lease=application_lease)
    runtime._started = True
    runtime._shared_dependencies_acquired = True
    runtime._shared_extensions_acquired = True
    release_dependencies, release_extensions = AsyncMock(), AsyncMock()
    monkeypatch.setattr(runtime_service_module, "_release_process_runtime_dependencies", release_dependencies)
    monkeypatch.setattr(runtime_service_module, "_release_process_runtime_extensions", release_extensions)

    with pytest.raises(RuntimeError, match="session_cleanup_pending"):
        await runtime.close()
    assert runtime.started and not runtime.closed
    assert manager.agents == {"web": {"agent-mode": facade}}
    assert facade._adapter is adapter and assembler.failed_cleanup
    healthy.cleanup.assert_awaited_once()
    application_lease.release.assert_not_awaited()
    release_dependencies.assert_not_awaited()
    release_extensions.assert_not_awaited()
    with pytest.raises(RuntimeStateError, match="closing"):
        await runtime.start()
    with pytest.raises(RuntimeStateError, match="closing"):
        await runtime.invoke(AgentRequest(request_id="rejected", channel_id="web", params={}))
    with pytest.raises(RuntimeError, match="active resource leases"):
        await kernel.close()

    await runtime.close()
    assert runtime.closed and not runtime.started
    assert manager.agents == {} and facade._adapter is None
    assert assembler.failed_cleanup == {} and attempts == 2
    healthy.cleanup.assert_awaited_once()
    application_lease.release.assert_awaited_once()
    release_dependencies.assert_awaited_once()
    release_extensions.assert_awaited_once()
    await kernel.close()


@pytest.mark.asyncio
async def test_close_retains_failed_stateless_owner_until_same_runtime_retry() -> None:
    manager = FakeAgentManager()
    owner = SimpleNamespace(cleanup=AsyncMock(side_effect=[OSError("stateless SDK busy"), None]))
    runtime = AgentRuntime(agent_manager=manager)
    runtime._stateless_agents["web"] = owner
    with pytest.raises(OSError, match="stateless SDK busy"):
        await runtime.close()
    assert not runtime.closed and runtime._stateless_agents == {"web": owner}
    await runtime.close()
    assert runtime.closed and runtime._stateless_agents == {}
    assert owner.cleanup.await_count == 2


def test_agent_server_owns_the_same_runtime_manager() -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    server = AgentWebSocketServer()

    assert server.get_runtime().agent_manager is server.get_agent_manager()


@pytest.mark.asyncio
async def test_agent_server_cancel_delegates_to_runtime_public_api() -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    manager = object()
    expected = AgentResponse(
        request_id="cancel-request",
        channel_id="tui",
        payload={"event_type": "chat.interrupt_result", "success": True},
    )
    runtime = SimpleNamespace(
        agent_manager=manager,
        cancel_request=AsyncMock(return_value=expected),
    )
    server = object.__new__(AgentWebSocketServer)
    server._runtime = runtime
    server._agent_manager = manager
    request = AgentRequest(
        request_id="cancel-request",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel"},
    )

    response = await server._handle_cancel(
        None,
        request,
        asyncio.Lock(),
        send_response=False,
    )

    assert response is expected
    runtime.cancel_request.assert_awaited_once_with(request, allow_create=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cleanup_result", "expected_cleaned"),
    [(True, True), (RuntimeError("cleanup failed"), False)],
)
async def test_agent_server_disconnect_cleanup_delegates_to_runtime_public_api(
    cleanup_result: bool | RuntimeError,
    expected_cleaned: bool,
) -> None:
    from jiuwenswarm.server import agent_ws_server as agent_ws_server_module

    AgentWebSocketServer = agent_ws_server_module.AgentWebSocketServer

    manager = object()
    cleanup_session = (
        AsyncMock(side_effect=cleanup_result)
        if isinstance(cleanup_result, RuntimeError)
        else AsyncMock(return_value=cleanup_result)
    )
    runtime = SimpleNamespace(
        agent_manager=manager,
        cleanup_session=cleanup_session,
        plan_controller=agent_ws_server_module._SERVER_PLAN_CONTROLLER,
    )
    server = object.__new__(AgentWebSocketServer)
    server._runtime = runtime
    server._agent_manager = manager
    request = AgentRequest(
        request_id="disconnect-cleanup",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel"},
    )
    agent_ws_server_module._plan_active_sessions.add("session-1")
    agent_ws_server_module._plan_exited_sessions.add("session-1")

    try:
        cleaned = await server._cleanup_client_disconnect_session_runtime(request)

        assert cleaned is expected_cleaned
        assert "session-1" not in agent_ws_server_module._plan_active_sessions
        assert "session-1" not in agent_ws_server_module._plan_exited_sessions
        runtime.cleanup_session.assert_awaited_once_with(
            channel_id="tui",
            session_id="session-1",
        )
    finally:
        agent_ws_server_module._plan_active_sessions.discard("session-1")
        agent_ws_server_module._plan_exited_sessions.discard("session-1")


@pytest.mark.asyncio
async def test_agent_server_auto_fork_uses_runtime_public_api() -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    manager = object()
    prepared = SimpleNamespace(
        state=SessionProvisionState.PREPARED,
    )
    result = SessionForkResult(
        channel_id="tui",
        source_session_id="fork-source",
        session_id="fork-target",
        title="Forked session",
    )
    async def commit_fork(
        _prepared: object,
        *,
        timing: object,
    ) -> object:
        del timing
        prepared.state = SessionProvisionState.COMMITTED
        return result

    runtime = SimpleNamespace(
        agent_manager=manager,
        start=AsyncMock(),
        prepare_session_fork=AsyncMock(return_value=prepared),
        commit_session_provision=AsyncMock(side_effect=commit_fork),
        abort_session_provision=AsyncMock(),
    )

    server = object.__new__(AgentWebSocketServer)
    server._runtime = runtime
    server._agent_manager = manager
    ws = SimpleNamespace(send=AsyncMock())
    request = AgentRequest(
        request_id="fork-request",
        channel_id="tui",
        session_id="fork-source",
        req_method=ReqMethod.SESSION_FORK,
        params={"source_session_id": "fork-source", "title": "Forked session"},
    )

    await server._handle_session_fork(ws, request, asyncio.Lock())

    runtime.start.assert_awaited_once_with()
    runtime.prepare_session_fork.assert_awaited_once_with(
        SessionForkInput(
            channel_id="tui",
            source_session_id="fork-source",
            target_session_id=None,
            title="Forked session",
        )
    )
    runtime.commit_session_provision.assert_awaited_once_with(
        prepared,
        timing=SessionProvisionCommitTiming.BEFORE_RESULT_DELIVERY,
    )
    ws.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_server_explicit_fork_waits_for_runtime() -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    order: list[str] = []
    manager = object()
    prepared = SimpleNamespace(
        state=SessionProvisionState.PREPARED,
    )

    async def start_runtime() -> None:
        order.append("runtime.start")

    async def prepare_fork(_provision_input: object) -> object:
        order.append("runtime.prepare")
        return prepared

    async def commit_fork(
        _prepared: object,
        *,
        timing: object,
    ) -> object:
        del timing
        order.append("runtime.commit")
        prepared.state = SessionProvisionState.COMMITTED
        return SessionForkResult(
            channel_id="tui",
            source_session_id="fork-source",
            session_id="fork-target",
            title="Forked session",
        )

    runtime = SimpleNamespace(
        agent_manager=manager,
        start=AsyncMock(side_effect=start_runtime),
        prepare_session_fork=AsyncMock(side_effect=prepare_fork),
        commit_session_provision=AsyncMock(side_effect=commit_fork),
        abort_session_provision=AsyncMock(),
    )

    server = object.__new__(AgentWebSocketServer)
    server._runtime = runtime
    server._agent_manager = manager
    ws = SimpleNamespace(send=AsyncMock())
    request = AgentRequest(
        request_id="fork-request",
        channel_id="tui",
        session_id="fork-source",
        req_method=ReqMethod.SESSION_FORK,
        params={
            "source_session_id": "fork-source",
            "target_session_id": "fork-target",
            "title": "Forked session",
        },
    )

    await server._handle_session_fork(ws, request, asyncio.Lock())

    runtime.start.assert_awaited_once_with()
    runtime.prepare_session_fork.assert_awaited_once_with(
        SessionForkInput(
            channel_id="tui",
            source_session_id="fork-source",
            target_session_id="fork-target",
            title="Forked session",
        )
    )
    assert order == ["runtime.start", "runtime.prepare", "runtime.commit"]
    ws.send.assert_awaited_once()


def test_runtime_error_event_metadata_is_optional_and_copied() -> None:
    metadata = {"trace_id": "runtime-error"}

    event = RuntimeEvent.error(
        request_id="error-with-metadata",
        channel_id="process_cli",
        session_id="session-1",
        error=ValueError("boom"),
        metadata=metadata,
    )
    event_without_metadata = RuntimeEvent.error(
        request_id="error-without-metadata",
        channel_id="process_cli",
        session_id=None,
        error=ValueError("boom"),
    )
    metadata["trace_id"] = "mutated"

    assert event.metadata == {"trace_id": "runtime-error"}
    assert event_without_metadata.metadata is None


@pytest.mark.asyncio
async def test_runtime_events_preserve_unary_and_stream_metadata() -> None:
    manager = FakeAgentManager()
    plan = FakePlanController()

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=plan,
    )
    runtime._trigger_before_chat_request_hook = no_hook
    request = AgentRequest(
        request_id="metadata-request",
        channel_id="process_cli",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )

    unary = await runtime.invoke(request)
    streamed = [event async for event in runtime.stream(request)]

    assert unary[-1].metadata == {"route": "unary"}
    assert [event.metadata for event in streamed] == [
        {"route": "stream"},
        {"route": "stream"},
    ]


@pytest.mark.asyncio
async def test_unary_control_event_is_delivered_before_agent_execution() -> None:
    order: list[str] = []

    class OrderedAgent(FakeAgent):
        async def process_message(self, request: AgentRequest) -> AgentResponse:
            order.append("agent")
            return await super().process_message(request)

    class OrderedPlanController(FakePlanController):
        async def ensure_state(self, *args: object) -> PlanStateResult:
            order.append("plan")
            return PlanStateResult(
                events=[{"event_type": "plan.mode_exited", "mode": "code.normal"}]
            )

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    manager = FakeAgentManager()
    manager.agent = OrderedAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=OrderedPlanController(),
    )
    runtime._trigger_before_chat_request_hook = no_hook

    async def control_handler(event) -> None:
        order.append(f"control:{event.event_type}")

    events = await runtime.invoke(
        _chat_request("ordered-control"),
        on_control_event=control_handler,
    )

    assert order[:3] == ["plan", "control:plan.mode_exited", "agent"]
    assert [event.event_type for event in events] == ["chat.final"]


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["pause", "cancel", "resume"])
@pytest.mark.parametrize("mode", ["agent", "team"])
async def test_cold_interrupt_returns_complete_idle_contract(intent, mode) -> None:
    """A replacement Worker has no old agent or resumable in-memory task."""
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = AgentRequest(
        request_id="cold-interrupt",
        channel_id="web",
        session_id="cold-session",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": mode, "intent": intent},
    )
    response = await runtime.cancel_request(request)
    assert response.ok is True
    assert response.payload["intent"] == intent
    assert response.payload["success"] is True
    assert response.payload["has_active_task"] is False
    assert response.payload["work_stopped"] is True
    assert response.payload["resumable"] is False
    assert response.payload["outcome"] == "already_idle"


@pytest.mark.asyncio
async def test_cancel_does_not_wait_for_first_runtime_start() -> None:
    manager = FakeAgentManager()
    initialize_started = asyncio.Event()
    allow_initialize = asyncio.Event()

    async def initialize() -> None:
        initialize_started.set()
        await allow_initialize.wait()

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    start_task = asyncio.create_task(runtime.start())
    await initialize_started.wait()
    request = AgentRequest(
        request_id="cancel-during-start",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.CHAT_CANCEL,
        params={},
    )

    response = await asyncio.wait_for(runtime.cancel_request(request), timeout=0.1)

    assert response.ok is True
    assert response.payload["event_type"] == "chat.interrupt_result"
    allow_initialize.set()
    await start_task


@pytest.mark.asyncio
async def test_cancel_with_agent_creation_waits_for_runtime_start() -> None:
    manager = FakeAgentManager()
    initialize_started = asyncio.Event()
    allow_initialize = asyncio.Event()

    async def initialize() -> None:
        initialize_started.set()
        await allow_initialize.wait()

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    request = AgentRequest(
        request_id="cancel-create-during-start",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"mode": "agent"},
    )
    cancel_task = asyncio.create_task(
        runtime.cancel_request(request, allow_create=True)
    )
    await initialize_started.wait()
    await asyncio.sleep(0)

    assert manager.agent_calls == []
    assert cancel_task.done() is False

    allow_initialize.set()
    response = await cancel_task

    assert response.ok is True
    assert len(manager.agent_calls) == 1


class _FailingPlanController(FakePlanController):
    async def check_post_process_exit(self, *args: object) -> list[dict[str, object]]:
        raise RuntimeError("plan post failed")


class _FailingAgent(FakeAgent):
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        raise ValueError("agent execution failed")

    async def process_message_stream(self, request: AgentRequest):
        if False:
            yield
        raise ValueError("agent stream failed")


def _chat_request(request_id: str) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="process_cli",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("mode", ["normal", "plan"])
async def test_recovery_error_ends_code_request_without_a_second_cold_start(streaming, mode):
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

    manager = FakeAgentManager()
    agent = manager.agent
    agent.get_live_session_instance = lambda _sid: None
    error = HistoryReplayError("restore queue full", code="HISTORY_RESTORE_BUSY")
    agent.ensure_live_session_instance = AsyncMock(side_effect=error)
    agent.ensure_instance = AsyncMock()
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock(), plan_controller=PlanModeController())
    request = _plan_turn_request("busy-code-session", "code")
    request.params["mode"] = f"agent.code.{mode}"
    if streaming:
        events = [event async for event in runtime.stream(request, trigger_hook=False)]
    else:
        events = await runtime.invoke(request, trigger_hook=False)
    assert events[-1].event_type == "runtime.error"
    assert events[-1].payload["code"] == error.code
    agent.ensure_live_session_instance.assert_awaited_once()
    agent.ensure_instance.assert_not_awaited()
    assert manager.foreground_calls == ["begin", "end"]


@pytest.mark.asyncio
async def test_plan_post_error_always_ends_foreground_chat() -> None:
    manager = FakeAgentManager()

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=_FailingPlanController(),
    )
    runtime._trigger_before_chat_request_hook = no_hook

    with pytest.raises(RuntimeError, match="plan post failed"):
        await runtime.invoke(_chat_request("plan-post-unary"))
    assert manager.foreground_calls == ["begin", "end"]

    manager.foreground_calls.clear()
    with pytest.raises(RuntimeError, match="plan post failed"):
        async for _event in runtime.stream(_chat_request("plan-post-stream")):
            pass
    assert manager.foreground_calls == ["begin", "end"]


@pytest.mark.asyncio
async def test_plan_post_error_does_not_replace_agent_error() -> None:
    manager = FakeAgentManager()
    manager.agent = _FailingAgent()

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=_FailingPlanController(),
    )
    runtime._trigger_before_chat_request_hook = no_hook

    unary_request = _chat_request("primary-unary-error")
    unary_request.metadata = {"trace_id": "unary-error"}
    stream_request = _chat_request("primary-stream-error")
    stream_request.metadata = {"trace_id": "stream-error"}

    unary = await runtime.invoke(unary_request)
    streamed = [
        event async for event in runtime.stream(stream_request)
    ]

    assert unary[-1].event_type == "runtime.error"
    assert unary[-1].ok is False
    assert unary[-1].payload["error"] == "agent execution failed"
    assert unary[-1].metadata == {"trace_id": "unary-error"}
    assert streamed[-1].event_type == "runtime.error"
    assert streamed[-1].ok is False
    assert streamed[-1].is_complete is True
    assert streamed[-1].payload["error"] == "agent stream failed"
    assert streamed[-1].metadata == {"trace_id": "stream-error"}
    assert manager.foreground_calls == ["begin", "end", "begin", "end"]


@pytest.mark.asyncio
async def test_runtime_context_is_inherited_by_child_tasks_and_isolated() -> None:
    observed: list[tuple[object, object, object, object]] = []

    class ContextAgent(FakeAgent):
        def __init__(self, runtime_getter, manager_getter) -> None:
            self._runtime_getter = runtime_getter
            self._manager_getter = manager_getter

        async def process_message(self, request: AgentRequest) -> AgentResponse:
            direct = (self._runtime_getter(), self._manager_getter())

            async def child_context() -> tuple[object, object]:
                await asyncio.sleep(0)
                return self._runtime_getter(), self._manager_getter()

            child = await asyncio.create_task(child_context())
            observed.append((*direct, *child))
            return await super().process_message(request)

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtimes: list[AgentRuntime] = []
    managers: list[FakeAgentManager] = []
    for index in range(2):
        manager = FakeAgentManager()
        runtime = AgentRuntime(
            agent_manager=manager,
            initializer=initialize,
            plan_controller=FakePlanController(),
        )
        manager.agent = ContextAgent(
            get_current_runtime,
            get_current_agent_manager,
        )
        runtime._trigger_before_chat_request_hook = no_hook
        managers.append(manager)
        runtimes.append(runtime)

    await asyncio.gather(
        runtimes[0].invoke(_chat_request("context-a")),
        runtimes[1].invoke(_chat_request("context-b")),
    )

    assert set(observed) == {
        (runtimes[0], managers[0], runtimes[0], managers[0]),
        (runtimes[1], managers[1], runtimes[1], managers[1]),
    }
    assert get_runtime_context() is None


@pytest.mark.asyncio
async def test_unary_receipt_cleanup_failure_still_resets_runtime_context(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.session import session_receipts

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(), initializer=initialize,
        plan_controller=FakePlanController(),
    )
    monkeypatch.setattr(runtime, "_is_session_input_request", lambda _: False)
    monkeypatch.setattr(runtime, "session_work_kind", lambda _: None)
    monkeypatch.setattr(runtime, "_invoke_started", AsyncMock(return_value=[]))

    def fail_cleanup(_):
        assert get_current_runtime() is runtime
        raise RuntimeError("receipt cleanup failed")

    monkeypatch.setattr(session_receipts, "finish_request", fail_cleanup)
    previous = get_runtime_context()
    with pytest.raises(RuntimeError, match="receipt cleanup failed"):
        await runtime.invoke(_chat_request("cleanup-failure"))
    assert get_runtime_context() is previous


@pytest.mark.asyncio
async def test_runtime_context_is_available_during_early_stream_close() -> None:
    manager = FakeAgentManager()
    observed: list[tuple[object, object]] = []
    agent_stream_closed = False

    class ClosingAgent(FakeAgent):
        async def process_message_stream(self, request: AgentRequest):
            nonlocal agent_stream_closed
            try:
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"event_type": "chat.delta", "delta": "ok"},
                )
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"event_type": "chat.final", "content": "ok"},
                    is_complete=True,
                )
            finally:
                agent_stream_closed = True

    class ContextPlanController(FakePlanController):
        async def check_post_process_exit(
            self,
            *args: object,
        ) -> list[dict[str, object]]:
            observed.append(
                (
                    get_current_runtime(),
                    get_current_agent_manager(),
                )
            )
            return [{"event_type": "plan.mode_exited", "mode": "agent"}]

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=ContextPlanController(),
    )
    manager.agent = ClosingAgent()
    runtime._trigger_before_chat_request_hook = no_hook
    stream = runtime.stream(_chat_request("context-early-close"))

    await anext(stream)
    await stream.aclose()

    assert observed == [(runtime, manager)]
    assert agent_stream_closed is True
    assert manager.foreground_calls == ["begin", "end"]
    assert get_runtime_context() is None


@pytest.mark.asyncio
async def test_early_stream_close_delivers_post_event_to_callback() -> None:
    manager = FakeAgentManager()
    delivered: list[str] = []

    class ExitPlanController(FakePlanController):
        async def check_post_process_exit(
            self,
            *args: object,
        ) -> list[dict[str, object]]:
            return [{"event_type": "plan.mode_exited", "mode": "agent"}]

    async def initialize() -> None:
        return None

    async def no_hook(request: AgentRequest) -> None:
        return None

    async def control_handler(event) -> None:
        delivered.append(event.event_type)

    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initialize,
        plan_controller=ExitPlanController(),
    )
    runtime._trigger_before_chat_request_hook = no_hook
    stream = runtime.stream(
        _chat_request("callback-early-close"),
        on_control_event=control_handler,
    )

    await anext(stream)
    await stream.aclose()

    assert delivered == ["plan.mode_exited"]
    assert manager.foreground_calls == ["begin", "end"]


@pytest.mark.asyncio
async def test_runtime_owned_extensions_are_reference_counted(monkeypatch) -> None:
    from openjiuwen.core.runner import Runner

    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.runtime import checkpointer

    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    ExtensionRegistry.reset_instance()
    load_extensions = AsyncMock()
    shutdown_extensions = AsyncMock()
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        AsyncMock(),
    )
    monkeypatch.setattr(Runner, "start", AsyncMock(return_value=True))
    monkeypatch.setattr(Runner, "stop", AsyncMock(return_value=True))
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        AsyncMock(),
    )
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load_extensions)
    monkeypatch.setattr(
        ExtensionManager,
        "shutdown_all_extensions",
        shutdown_extensions,
    )
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_EXTENSION_USERS", 0)
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_MANAGER",
        None,
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_REGISTRY",
        None,
    )

    first = AgentRuntime()
    second = AgentRuntime()
    await first.start()
    registry = ExtensionRegistry.get_instance()
    await second.start()

    load_extensions.assert_awaited_once_with(include_transport_extensions=False)
    assert ExtensionRegistry.get_instance() is registry
    await first.close()
    shutdown_extensions.assert_not_awaited()
    assert ExtensionRegistry.get_instance() is registry

    await second.close()
    shutdown_extensions.assert_awaited_once()
    with pytest.raises(RuntimeError, match="ExtensionRegistry"):
        ExtensionRegistry.get_instance()
    assert runtime_service_module._PROCESS_RUNTIME_EXTENSION_USERS == 0


@pytest.mark.asyncio
async def test_runtime_does_not_close_externally_owned_extensions(monkeypatch) -> None:
    from openjiuwen.core.runner import Runner

    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.runtime import checkpointer

    ExtensionRegistry.reset_instance()
    external_registry = ExtensionRegistry.create_instance(
        callback_framework=Runner.callback_framework,
        config={},
        logger=None,
    )
    shutdown_extensions = AsyncMock()
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        AsyncMock(),
    )
    monkeypatch.setattr(Runner, "start", AsyncMock(return_value=True))
    monkeypatch.setattr(Runner, "stop", AsyncMock(return_value=True))
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        AsyncMock(),
    )
    monkeypatch.setattr(
        ExtensionManager,
        "shutdown_all_extensions",
        shutdown_extensions,
    )
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_EXTENSION_USERS", 0)
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_MANAGER",
        None,
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_REGISTRY",
        None,
    )

    runtime = AgentRuntime()
    await runtime.start()
    await runtime.close()

    shutdown_extensions.assert_not_awaited()
    assert ExtensionRegistry.get_instance() is external_registry
    ExtensionRegistry.reset_instance()


@pytest.mark.asyncio
async def test_process_dependencies_are_reference_counted(monkeypatch) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    initialize = AsyncMock()
    runner_start = AsyncMock(return_value=True)
    runner_stop = AsyncMock(return_value=True)
    close_checkpointer = AsyncMock()
    ensure_extensions = AsyncMock()
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        initialize,
    )
    monkeypatch.setattr(Runner, "start", runner_start)
    monkeypatch.setattr(Runner, "stop", runner_stop)
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(AgentRuntime, "_ensure_extensions", ensure_extensions)
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    first = AgentRuntime()
    second = AgentRuntime()
    await first.start()
    await second.start()

    initialize.assert_awaited_once()
    runner_start.assert_awaited_once()
    await first.close()
    runner_stop.assert_not_awaited()
    close_checkpointer.assert_not_awaited()

    await second.close()
    runner_stop.assert_awaited_once()
    close_checkpointer.assert_awaited_once()
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_process_dependency_lease_rolls_back_on_start_failure(
    monkeypatch,
) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        AsyncMock(),
    )
    runner_stop = AsyncMock(return_value=True)
    close_checkpointer = AsyncMock()
    monkeypatch.setattr(Runner, "start", AsyncMock(return_value=True))
    monkeypatch.setattr(Runner, "stop", runner_stop)
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    runtime = AgentRuntime()
    runtime._ensure_extensions = AsyncMock(side_effect=RuntimeError("extension failed"))

    with pytest.raises(RuntimeError, match="extension failed"):
        await runtime.start()

    runner_stop.assert_awaited_once()
    close_checkpointer.assert_awaited_once()
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_checkpointer_init_error_survives_close_error_and_allows_retry(
    monkeypatch,
) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    initialize = AsyncMock(
        side_effect=[ValueError("checkpointer init failed"), None],
    )
    runner_start = AsyncMock(return_value=True)
    runner_stop = AsyncMock(return_value=True)
    close_checkpointer = AsyncMock(
        side_effect=[RuntimeError("checkpointer rollback failed"), None],
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        initialize,
    )
    monkeypatch.setattr(Runner, "start", runner_start)
    monkeypatch.setattr(Runner, "stop", runner_stop)
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(AgentRuntime, "_ensure_extensions", AsyncMock())
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    failed_runtime = AgentRuntime()
    with pytest.raises(ValueError, match="checkpointer init failed"):
        await failed_runtime.start()

    assert runner_start.await_count == 0
    assert runner_stop.await_count == 0
    assert close_checkpointer.await_count == 1
    assert failed_runtime._shared_dependencies_acquired is False
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0

    retry_runtime = AgentRuntime()
    await retry_runtime.start()
    await retry_runtime.close()
    await failed_runtime.close()

    assert initialize.await_count == 2
    assert runner_start.await_count == 1
    assert runner_stop.await_count == 1
    assert close_checkpointer.await_count == 2
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_dispose_error_resets_checkpointer_state_and_reinitializes(
    monkeypatch,
    tmp_path,
) -> None:
    from openjiuwen.core.session.checkpointer import CheckpointerFactory, NoopCheckpointer

    from jiuwenswarm.runtime import checkpointer
    from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer

    dispose_error = RuntimeError("dispose failed")
    dispose = AsyncMock(side_effect=dispose_error)
    stale_checkpointer = SimpleNamespace(
        _kv_store=SimpleNamespace(engine=SimpleNamespace(dispose=dispose))
    )
    replacement_checkpointer = NoopCheckpointer()
    monkeypatch.setattr(checkpointer, "_shared_checkpointer", None, raising=False)
    create_checkpointer = AsyncMock(return_value=replacement_checkpointer)
    installed: list[object | None] = []

    monkeypatch.setattr(checkpointer, "_PERSISTENT_CHECKPOINTER_READY", True)
    for name in ("_shared_checkpointer", "_shared_engine", "_shared_engine_kind"):
        if hasattr(checkpointer, name):
            monkeypatch.setattr(checkpointer, name, None)
    monkeypatch.setattr(
        checkpointer,
        "PersistenceCheckpointerProvider",
        lambda: None,
    )
    monkeypatch.setattr(checkpointer, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(
        CheckpointerFactory,
        "get_checkpointer",
        lambda: stale_checkpointer,
    )
    monkeypatch.setattr(CheckpointerFactory, "create", create_checkpointer)
    monkeypatch.setattr(
        CheckpointerFactory,
        "set_default_checkpointer",
        installed.append,
    )

    with pytest.raises(RuntimeError, match="dispose failed") as caught:
        await checkpointer.close_persistent_checkpointer()

    assert caught.value is dispose_error
    dispose.assert_awaited_once()
    assert installed == [None]
    assert checkpointer._PERSISTENT_CHECKPOINTER_READY is False

    await checkpointer.ensure_persistent_checkpointer()

    create_checkpointer.assert_awaited_once()
    assert len(installed) == 2
    assert installed[0] is None
    assert isinstance(installed[1], ContextCheckpointer)
    assert installed[1].delegate is replacement_checkpointer
    assert checkpointer._shared_checkpointer is installed[1]
    assert checkpointer._PERSISTENT_CHECKPOINTER_READY is True


@pytest.mark.asyncio
async def test_runner_start_error_survives_checkpointer_rollback_error_and_retries(
    monkeypatch,
) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    initialize = AsyncMock()
    runner_start = AsyncMock(
        side_effect=[ValueError("runner start failed"), True],
    )
    close_checkpointer = AsyncMock(
        side_effect=[RuntimeError("checkpointer close failed"), None],
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        initialize,
    )
    monkeypatch.setattr(Runner, "start", runner_start)
    monkeypatch.setattr(Runner, "stop", AsyncMock(return_value=True))
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(AgentRuntime, "_ensure_extensions", AsyncMock())
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    failed_runtime = AgentRuntime()
    with pytest.raises(ValueError, match="runner start failed"):
        await failed_runtime.start()

    assert failed_runtime.started is False
    assert failed_runtime._shared_dependencies_acquired is False
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0

    retry_runtime = AgentRuntime()
    await retry_runtime.start()
    await retry_runtime.close()
    await failed_runtime.close()

    assert initialize.await_count == 2
    assert runner_start.await_count == 2
    assert close_checkpointer.await_count == 2
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_runner_false_start_result_is_rolled_back(monkeypatch) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    runner_stop = AsyncMock(return_value=True)
    close_checkpointer = AsyncMock()
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        AsyncMock(),
    )
    monkeypatch.setattr(Runner, "start", AsyncMock(return_value=False))
    monkeypatch.setattr(Runner, "stop", runner_stop)
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    runtime = AgentRuntime()
    with pytest.raises(RuntimeError, match="Runner failed to start"):
        await runtime.start()

    runner_stop.assert_awaited_once()
    close_checkpointer.assert_awaited_once()
    assert runtime.started is False
    assert runtime._shared_dependencies_acquired is False
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_runner_false_stop_result_closes_runtime_and_allows_retry(
    monkeypatch,
) -> None:
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.runtime import checkpointer

    runner_start = AsyncMock(return_value=True)
    runner_stop = AsyncMock(side_effect=[False, True])
    close_checkpointer = AsyncMock()
    monkeypatch.setattr(
        runtime_service_module,
        "_initialize_runtime_dependencies",
        AsyncMock(),
    )
    monkeypatch.setattr(Runner, "start", runner_start)
    monkeypatch.setattr(Runner, "stop", runner_stop)
    monkeypatch.setattr(
        checkpointer,
        "close_persistent_checkpointer",
        close_checkpointer,
    )
    monkeypatch.setattr(AgentRuntime, "_ensure_extensions", AsyncMock())
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_DEPENDENCY_USERS", 0)

    first = AgentRuntime()
    await first.start()
    with pytest.raises(RuntimeError, match="Runner failed to stop"):
        await first.close()

    assert first.closed is True
    assert first.started is False
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0

    second = AgentRuntime()
    await second.start()
    await second.close()

    assert runner_start.await_count == 2
    assert runner_stop.await_count == 2
    assert close_checkpointer.await_count == 2
    assert runtime_service_module._PROCESS_RUNTIME_DEPENDENCY_USERS == 0


@pytest.mark.asyncio
async def test_extension_load_error_survives_shutdown_error_and_retries(
    monkeypatch,
) -> None:
    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry

    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    ExtensionRegistry.reset_instance()
    load_extensions = AsyncMock(
        side_effect=[ValueError("extension load failed"), None],
    )
    shutdown_extensions = AsyncMock(
        side_effect=[RuntimeError("extension shutdown failed"), None],
    )
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load_extensions)
    monkeypatch.setattr(
        ExtensionManager,
        "shutdown_all_extensions",
        shutdown_extensions,
    )
    monkeypatch.setattr(runtime_service_module, "_PROCESS_RUNTIME_EXTENSION_USERS", 0)
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_MANAGER",
        None,
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_PROCESS_RUNTIME_EXTENSION_REGISTRY",
        None,
    )

    try:
        with pytest.raises(ValueError, match="extension load failed"):
            await runtime_service_module._acquire_process_runtime_extensions()

        with pytest.raises(RuntimeError, match="ExtensionRegistry"):
            ExtensionRegistry.get_instance()
        assert runtime_service_module._PROCESS_RUNTIME_EXTENSION_USERS == 0

        assert await runtime_service_module._acquire_process_runtime_extensions()
        await runtime_service_module._release_process_runtime_extensions()

        assert load_extensions.await_count == 2
        assert shutdown_extensions.await_count == 2
        assert runtime_service_module._PROCESS_RUNTIME_EXTENSION_USERS == 0
        with pytest.raises(RuntimeError, match="ExtensionRegistry"):
            ExtensionRegistry.get_instance()
    finally:
        ExtensionRegistry.reset_instance()


@pytest.mark.asyncio
async def test_start_preserves_primary_error_when_rollback_is_cancelled(
    monkeypatch,
) -> None:
    acquire_dependencies = AsyncMock()
    release_dependencies = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(
        runtime_service_module,
        "_acquire_process_runtime_dependencies",
        acquire_dependencies,
    )
    monkeypatch.setattr(
        runtime_service_module,
        "_release_process_runtime_dependencies",
        release_dependencies,
    )

    runtime = AgentRuntime()
    runtime._ensure_extensions = AsyncMock(
        side_effect=ValueError("extension initialization failed")
    )

    with pytest.raises(ValueError, match="extension initialization failed"):
        await runtime.start()

    acquire_dependencies.assert_awaited_once()
    release_dependencies.assert_awaited_once()
    assert runtime._shared_dependencies_acquired is False
    assert runtime.started is False


@pytest.mark.asyncio
async def test_close_finishes_cleanup_before_propagating_cancellation() -> None:
    manager = FakeAgentManager()
    manager.cancel_error = asyncio.CancelledError()

    async def initialize() -> None:
        return None

    runtime = AgentRuntime(agent_manager=manager, initializer=initialize)
    await runtime.start()

    with pytest.raises(asyncio.CancelledError):
        await runtime.close()

    assert manager.cancel_calls == ["[runtime close] "]
    assert manager.cleanup_calls == 1
    assert runtime.started is False
    assert runtime.closed is True

    await runtime.close()
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [TimeoutError, RuntimeError])
async def test_close_drain_failure_still_runs_host_and_agent_cleanup(error_type) -> None:
    manager = FakeAgentManager()
    lease = SimpleNamespace(release=AsyncMock())
    runtime = AgentRuntime(agent_manager=manager, resource_lease=lease)
    coordinator_close = AsyncMock(side_effect=error_type("drain failed"))
    runtime._session_coordinator.close = coordinator_close

    with pytest.raises(error_type, match="drain failed"):
        await runtime.close()

    assert runtime.closed
    assert manager.cleanup_calls == 1
    lease.release.assert_awaited_once()
    coordinator_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_timeout_keeps_runtime_and_agent_resources_alive() -> None:
    manager = FakeAgentManager()
    lease = SimpleNamespace(release=AsyncMock())
    runtime = AgentRuntime(agent_manager=manager, resource_lease=lease)
    error = SessionCloseTimeoutError("runtime", ("heartbeat-run",))
    runtime._session_coordinator.close = AsyncMock(side_effect=error)

    with pytest.raises(SessionCloseTimeoutError):
        await runtime.close()

    assert not runtime.closed
    assert manager.cleanup_calls == 0
    lease.release.assert_not_awaited()


@pytest.mark.asyncio
async def test_resource_lease_failure_propagates_after_agent_cleanup() -> None:
    manager = FakeAgentManager()
    lease = SimpleNamespace(
        release=AsyncMock(side_effect=RuntimeError("lease release failed"))
    )
    runtime = AgentRuntime(agent_manager=manager, resource_lease=lease)

    with pytest.raises(RuntimeError, match="lease release failed"):
        await runtime.close()
    await runtime.close()

    lease.release.assert_awaited_once()
    assert manager.cleanup_calls == 1
    assert runtime.closed


@pytest.mark.asyncio
async def test_plain_runtime_does_not_release_another_runtimes_lease() -> None:
    lease = SimpleNamespace(release=AsyncMock())
    owner = AgentRuntime(agent_manager=FakeAgentManager(), resource_lease=lease)
    plain = AgentRuntime(agent_manager=FakeAgentManager())

    await plain.close()
    lease.release.assert_not_awaited()
    await owner.close()
    lease.release.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_server_stop_never_closes_kvc_runtime(monkeypatch) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_application_runtime

    server = AgentWebSocketServer()
    previous_runtime = server.get_runtime()
    personal_context = SimpleNamespace(stop=AsyncMock())
    server._personal_context_host_instance = personal_context
    close_kvc = AsyncMock()
    monkeypatch.setattr(kv_cache_application_runtime, "close_kv_cache_runtime", close_kvc)

    await server.stop()

    close_kvc.assert_not_awaited()
    assert previous_runtime.closed
    assert server.get_runtime() is not previous_runtime
    personal_context.stop.assert_awaited_once()
    assert server._personal_context_host_instance is None


@pytest.mark.asyncio
async def test_agent_server_drain_cancellation_still_closes_runtime(monkeypatch) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_model_provider

    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda *args, **kwargs: True,
    )

    server = AgentWebSocketServer()
    previous_runtime = server.get_runtime()
    previous_runtime._session_coordinator.close = AsyncMock(
        side_effect=asyncio.CancelledError
    )
    personal_context = SimpleNamespace(stop=AsyncMock())
    server._personal_context_host_instance = personal_context

    with pytest.raises(asyncio.CancelledError):
        await server.stop()

    assert previous_runtime.closed
    assert server.get_runtime() is not previous_runtime
    personal_context.stop.assert_awaited_once()
    assert server._personal_context_host_instance is None


@pytest.mark.asyncio
@pytest.mark.parametrize("affinity_enabled", [False, True])
async def test_agent_server_close_does_not_schedule_remote_kvc_cleanup(
    monkeypatch, affinity_enabled,
) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session.kv_cache import (
        kv_cache_application_runtime,
        kv_cache_model_provider,
    )

    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda *args, **kwargs: affinity_enabled,
    )
    events: list[str] = []

    async def record(event: str) -> None:
        events.append(event)

    server = AgentWebSocketServer()
    closing_runtime = server.get_runtime()
    async def drain_sessions():
        await record("session-drain")

    async def cancel_work(*args):
        await record("inflight-cancel")

    async def dispose_agents():
        await record("agent-cleanup")

    closing_runtime._session_coordinator.close = AsyncMock(side_effect=drain_sessions)
    closing_runtime.agent_manager.cancel_all_inflight_work = AsyncMock(side_effect=cancel_work)
    closing_runtime.agent_manager.cleanup = AsyncMock(side_effect=dispose_agents)
    server._suspend_kv_cache = AsyncMock(
        side_effect=lambda: events.append("kvc-suspend")
    )
    close_kvc = AsyncMock(side_effect=lambda: record("kvc-runtime-close"))
    monkeypatch.setattr(kv_cache_application_runtime, "close_kv_cache_runtime", close_kvc)

    await server.stop()

    assert events == [
        "kvc-suspend",
        "session-drain",
        "inflight-cancel",
        "agent-cleanup",
    ]
    close_kvc.assert_not_awaited()
    closing_runtime._session_coordinator.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_server_stop_replaces_closed_one_shot_runtime(monkeypatch) -> None:
    from jiuwenswarm.server import agent_ws_server as server_module
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    server = AgentWebSocketServer()
    previous_runtime = server.get_runtime()
    previous_plan_controller = previous_runtime.plan_controller
    previous_plan_controller.active_sessions.add("session-before-stop")
    previous_plan_controller.exited_sessions.add("session-before-stop")
    previous_lock = previous_plan_controller.lock_for("session-before-stop")
    previous_runtime.close = AsyncMock(wraps=previous_runtime.close)
    await server.stop()

    previous_runtime.close.assert_awaited_once()
    assert previous_runtime.closed
    assert server.get_runtime() is not previous_runtime
    assert server.get_runtime().closed is False
    assert server.get_runtime().agent_manager is server.get_agent_manager()
    recovered_plan_controller = server.get_runtime().plan_controller
    assert recovered_plan_controller is not previous_plan_controller
    assert recovered_plan_controller.active_sessions == set()
    assert recovered_plan_controller.exited_sessions == set()
    assert recovered_plan_controller.sync_locks.get("session-before-stop") is None
    assert server_module._plan_active_sessions is recovered_plan_controller.active_sessions
    assert server_module._plan_exited_sessions is recovered_plan_controller.exited_sessions
    assert server_module._session_mode_sync_locks is recovered_plan_controller.sync_locks
    assert previous_lock is not None


@pytest.mark.asyncio
async def test_agent_server_stop_does_not_recreate_kvc_runtime(monkeypatch) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session.kv_cache import (
        kv_cache_application_owner,
        kv_cache_application_runtime,
        kv_cache_model_provider,
    )

    runtime_lookups: list[str] = []
    monkeypatch.setattr(kv_cache_application_owner, "_OWNER", None)
    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda *args, **kwargs: True,
    )
    kvc_runtime = object()
    monkeypatch.setattr(
        kv_cache_application_runtime,
        "get_kv_cache_runtime",
        lambda *args, **kwargs: runtime_lookups.append("get") or kvc_runtime,
    )
    close_kvc = AsyncMock()
    monkeypatch.setattr(kv_cache_application_runtime, "close_kv_cache_runtime", close_kvc)
    server = AgentWebSocketServer()
    assert server._personal_context_host_instance is None

    assert runtime_lookups == []
    await server._kv_cache_application_owner.set_enabled(True)
    assert runtime_lookups == ["get"]
    await server.stop()

    assert runtime_lookups == ["get"]
    assert server._kv_cache_application_owner.state.value == "suspended"
    close_kvc.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_server_stop_retains_runtime_when_close_is_rejected(
    monkeypatch,
) -> None:
    from jiuwenswarm.server.worker import execution_host as host_module
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session.kv_cache import (
        kv_cache_application_runtime,
        kv_cache_model_provider,
    )

    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda *args, **kwargs: True,
    )

    class FakeWebSocketServer:
        def __init__(self) -> None:
            self.closed = False
            self.wait_closed = AsyncMock()

        def close(self) -> None:
            self.closed = True

    server = AgentWebSocketServer()
    previous_runtime = server.get_runtime()
    listener = FakeWebSocketServer()
    server._server = listener
    runtime_push_handler = object()
    previous_runtime_push_handler = object()
    server._runtime_push_handler = runtime_push_handler
    server._previous_runtime_push_handler = previous_runtime_push_handler
    restore_runtime_push_handler = MagicMock()
    monkeypatch.setattr(
        host_module,
        "restore_runtime_push_handler",
        restore_runtime_push_handler,
    )
    server._jiuwenbox_runner.stop = AsyncMock()
    personal_context = SimpleNamespace(stop=AsyncMock())
    server._personal_context_host_instance = personal_context
    close_rejected = RuntimeStateError(
        "runtime has unfinished session provisions; commit or abort them before close"
    )
    previous_runtime._session_provision_prepares = 1
    previous_runtime.close = AsyncMock(wraps=previous_runtime.close)
    await server._kv_cache_application_owner.activate_from_config()
    assert server._kv_cache_application_owner.state.value == "enabled"
    close_kv_cache_runtime = AsyncMock()
    monkeypatch.setattr(
        kv_cache_application_runtime,
        "close_kv_cache_runtime",
        close_kv_cache_runtime,
    )

    with pytest.raises(RuntimeStateError) as caught:
        await server.stop()

    assert str(caught.value) == str(close_rejected)
    assert server.get_runtime() is previous_runtime
    assert server.get_agent_manager() is previous_runtime.agent_manager
    assert listener.closed is True
    listener.wait_closed.assert_awaited_once_with()
    restore_runtime_push_handler.assert_called_once_with(
        runtime_push_handler,
        previous_runtime_push_handler,
    )
    server._jiuwenbox_runner.stop.assert_awaited_once_with()
    personal_context.stop.assert_awaited_once_with()
    previous_runtime.close.assert_awaited_once_with()
    close_kv_cache_runtime.assert_not_awaited()
    assert server._kv_cache_application_owner.state.value == "suspended"

    previous_runtime._session_provision_prepares = 0
    await server.stop()

    assert previous_runtime.close.await_count == 2
    assert personal_context.stop.await_count == 2
    close_kv_cache_runtime.assert_not_awaited()
    assert server.get_runtime() is not previous_runtime
    assert server.get_runtime().agent_manager is server.get_agent_manager()


@pytest.mark.asyncio
async def test_agent_server_stop_replaces_runtime_after_closed_cleanup_error(
    monkeypatch,
) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    server = AgentWebSocketServer()
    previous_runtime = server.get_runtime()

    async def close_with_cleanup_error() -> None:
        previous_runtime._started = False
        previous_runtime._closed = True
        raise RuntimeError("runtime cleanup failed")

    previous_runtime.close = AsyncMock(side_effect=close_with_cleanup_error)

    await server.stop()

    previous_runtime.close.assert_awaited_once_with()
    assert previous_runtime.closed is True
    assert server.get_runtime() is not previous_runtime
    assert server.get_runtime().agent_manager is server.get_agent_manager()


@pytest.fixture
def stub_bundled_memory_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime import managed_memory_http

    monkeypatch.setattr(managed_memory_http, "start_bundled_memory_http", lambda: None)


@pytest.mark.usefixtures("stub_bundled_memory_http")
@pytest.mark.asyncio
async def test_agent_server_stop_joins_startup_before_closing_preparation(
    monkeypatch,
) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime import managed_memory_http
    # Only the stop ordering matters here; skip the real bundled memory HTTP startup.
    monkeypatch.setattr(managed_memory_http, "start_bundled_memory_http", lambda: None)
    server = AgentWebSocketServer()
    runtime = server.get_runtime()
    entered = asyncio.Event()
    release = asyncio.Event()
    order: list[str] = []

    async def start_runtime() -> None:
        entered.set()
        try:
            await release.wait()
        finally:
            order.append("startup_finished")

    runtime.start = AsyncMock(side_effect=start_runtime)
    server._heartbeat_runtime.start = AsyncMock()
    runtime_ready = MagicMock()
    server._on_runtime_ready = runtime_ready
    server._bootstrap_internal_jiuwenbox = AsyncMock()
    await server.start()
    warmup = server._checkpointer_warmup_task
    preparation = server._preparation_registry
    close_preparation = preparation.close

    async def close_and_release() -> None:
        await close_preparation()
        order.append("preparation_closed")
        release.set()
        await asyncio.sleep(0)

    try:
        await asyncio.wait_for(entered.wait(), 1)
        monkeypatch.setattr(preparation, "close", close_and_release)
    finally:
        await server.stop()

    assert order == ["startup_finished", "preparation_closed"]
    assert warmup.cancelled()
    assert server._checkpointer_warmup_task is None
    runtime_ready.assert_not_called()


@pytest.mark.asyncio
async def test_agent_server_stop_retrieves_completed_startup_failure(caplog) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    server = AgentWebSocketServer()

    async def fail_startup() -> None:
        raise RuntimeError("startup failed before stop")

    warmup = asyncio.create_task(fail_startup(), name="runtime-start")
    server._checkpointer_warmup_task = warmup
    await asyncio.wait({warmup})
    with caplog.at_level(logging.WARNING):
        await server.stop()

    assert "checkpointer warmup stop failed: startup failed before stop" in caplog.text
    assert server._checkpointer_warmup_task is None


@pytest.mark.usefixtures("stub_bundled_memory_http")
@pytest.mark.asyncio
async def test_agent_server_start_restores_remote_service_after_stop(
    monkeypatch,
) -> None:
    from jiuwenswarm.server.worker import execution_host as host_module
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    class FakeWebSocketServer:
        def __init__(self) -> None:
            self.closed = False
            self.wait_closed = AsyncMock()

        def close(self) -> None:
            self.closed = True

    listeners: list[FakeWebSocketServer] = []

    async def serve(*args: object, **kwargs: object) -> FakeWebSocketServer:
        listener = FakeWebSocketServer()
        listeners.append(listener)
        return listener

    monkeypatch.setattr("websockets.legacy.server.serve", serve)
    install_runtime_push_handler = MagicMock(return_value=None)
    monkeypatch.setattr(
        host_module,
        "install_runtime_push_handler",
        install_runtime_push_handler,
    )
    restore_runtime_push_handler = MagicMock()
    monkeypatch.setattr(
        host_module,
        "restore_runtime_push_handler",
        restore_runtime_push_handler,
    )

    server = AgentWebSocketServer()
    server._bootstrap_internal_jiuwenbox = AsyncMock()
    monkeypatch.setattr(server._jiuwenbox_runner, "stop", AsyncMock())
    first_runtime = server.get_runtime()
    first_manager = server.get_agent_manager()
    start_web = AsyncMock()
    monkeypatch.setattr(server._jiuwenmate_web, "start", start_web)
    first_runtime.start = AsyncMock()
    first_runtime.close = AsyncMock(wraps=first_runtime.close)

    await server.start(bind_transport=True)
    await server._checkpointer_warmup_task
    start_web.assert_awaited_once_with()
    await server.stop()

    recovered_runtime = server.get_runtime()
    recovered_manager = server.get_agent_manager()
    recovered_runtime.start = AsyncMock()
    recovered_runtime.close = AsyncMock(wraps=recovered_runtime.close)
    recovered_start_web = AsyncMock()
    monkeypatch.setattr(server._jiuwenmate_web, "start", recovered_start_web)

    await server.start(bind_transport=True)
    await server._checkpointer_warmup_task

    assert len(listeners) == 2
    assert listeners[0].closed is True
    listeners[0].wait_closed.assert_awaited_once_with()
    first_runtime.start.assert_awaited_once_with()
    first_runtime.close.assert_awaited_once_with()
    assert recovered_runtime is not first_runtime
    assert recovered_manager is not first_manager
    assert recovered_runtime.agent_manager is recovered_manager
    recovered_runtime.start.assert_awaited_once_with()
    start_web.assert_awaited_once_with()
    recovered_start_web.assert_awaited_once_with()
    assert server._server is listeners[1]
    assert install_runtime_push_handler.call_count == 2
    restore_runtime_push_handler.assert_called_once()

    await server.stop()
    recovered_runtime.close.assert_awaited_once_with()
    assert listeners[1].closed is True


class _ArchiveStopAgentManager(FakeAgentManager):
    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self._order = order
        self.release_calls: list[tuple[str, str, str]] = []
        self.cancel_session_calls: list[tuple[str, str]] = []

    async def release_subagent_runtime_for_session(
        self,
        *,
        channel_id: str = "",
        session_id: str,
        reason: str = "",
    ) -> bool:
        self.release_calls.append((channel_id, session_id, reason))
        return False

    async def cancel_session_tasks(
        self,
        *,
        channel_id: str = "",
        session_id: str,
    ) -> None:
        self._order.append("cancel_session_tasks")
        self.cancel_session_calls.append((channel_id, session_id))

    async def cleanup_session_runtime(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> bool:
        self._order.append("cleanup_session_runtime")
        return await super().cleanup_session_runtime(
            channel_id=channel_id, session_id=session_id
        )


class _RecordingTeamManager:
    """TeamManager stand-in capturing stop_session_runtime archive calls."""

    def __init__(
        self,
        order: list[str],
        *,
        error: Exception | None = None,
    ) -> None:
        self._order = order
        self._error = error
        self.stop_calls: list[tuple[str, str, bool]] = []
        self.channel_ids: list[str | None] = []

    async def stop_session_runtime(
        self,
        session_id: str,
        reason: str = "",
        *,
        stop_runner: bool = True,
        generation: int | None = None,
    ) -> bool:
        self._order.append("team_stop")
        self.stop_calls.append((session_id, reason, stop_runner))
        if self._error is not None:
            raise self._error
        return True


@pytest.mark.asyncio
async def test_stop_session_for_archive_stops_parked_team_runtime_first(
    monkeypatch,
) -> None:
    """Delete stop drains the parked Team leader stream before the strict check.

    A swarmflow pause/stop parks the persistent leader stream; its per-session
    state keeps ``has_session_runtime`` true forever, so without this teardown
    session.delete always fails with ``cleanup_session_runtime failed``.
    """
    from jiuwenswarm.agents.harness import team as team_harness
    from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle

    monkeypatch.setattr(
        session_lifecycle, "assert_runtime_owner", lambda session_id: None
    )
    monkeypatch.setattr(session_lifecycle, "release_runtime", lambda session_id: None)

    order: list[str] = []
    team_manager = _RecordingTeamManager(order)

    def fake_get_team_manager(channel_id=None):
        team_manager.channel_ids.append(channel_id)
        return team_manager

    monkeypatch.setattr(team_harness, "get_team_manager", fake_get_team_manager)
    manager = _ArchiveStopAgentManager(order)
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    await runtime.stop_session_for_archive(
        channel_id="web", session_id="web_parked_1"
    )

    assert team_manager.stop_calls == [("web_parked_1", "session.lifecycle: ", False)]
    assert team_manager.channel_ids == ["web"]
    assert order == [
        "team_stop",
        "cancel_session_tasks",
        "cleanup_session_runtime",
    ]
    assert manager.cleanup_session_calls == [("web", "web_parked_1")]
    assert manager.cancel_session_calls == [("web", "web_parked_1")]
    assert manager.release_calls == [("web", "web_parked_1", "session_archived")]


@pytest.mark.asyncio
async def test_stop_session_for_archive_survives_team_stop_failure(
    monkeypatch,
) -> None:
    """A failing team teardown is logged, not fatal: the strict drain continues."""
    from jiuwenswarm.agents.harness import team as team_harness
    from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle

    monkeypatch.setattr(
        session_lifecycle, "assert_runtime_owner", lambda session_id: None
    )
    monkeypatch.setattr(session_lifecycle, "release_runtime", lambda session_id: None)

    team_manager = _RecordingTeamManager(
        [], error=RuntimeError("team stop exploded")
    )
    monkeypatch.setattr(
        team_harness, "get_team_manager", lambda channel_id=None: team_manager
    )
    manager = _ArchiveStopAgentManager([])
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    await runtime.stop_session_for_archive(
        channel_id="web", session_id="web_parked_2"
    )

    assert team_manager.stop_calls == [("web_parked_2", "session.lifecycle: ", False)]
    assert manager.cleanup_session_calls == [("web", "web_parked_2")]


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_archive", [False, True])
async def test_unarchive_after_stop_timeout_accepts_a_new_turn(
    monkeypatch: pytest.MonkeyPatch,
    finish_archive: bool,
) -> None:
    from jiuwenswarm.runtime.session import RuntimeSessionState
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session.session_archive import SessionArchiveService

    sid = "web_archive_timeout"
    directory = lc.session_paths(sid)[0]
    directory.mkdir(parents=True)
    lc.atomic_json(
        directory / "metadata.json",
        {"session_id": sid, "channel_id": "web", "project_id": "default"},
    )
    manager = _ArchiveStopAgentManager([])
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    monkeypatch.setattr(runtime, "_stop_team_runtime_for_lifecycle", AsyncMock())
    await runtime.start()
    await runtime._register_session(session_id=sid, channel_id="web")
    coordinator = runtime._session_coordinator
    started = asyncio.Event()
    release = asyncio.Event()

    async def resistant() -> None:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    old_turn = asyncio.create_task(
        coordinator.run_unary(sid, "old", SessionWorkKind.CHAT_UNARY, resistant)
    )
    service = SessionArchiveService(runtime)
    try:
        await started.wait()
        lc.begin("session", sid, "archive")
        result = await coordinator.close_session(sid, wait_timeout=0.01)
        assert result.timed_out
        lc.update("session", sid, status="failed", errors=["stop timed out"])
        release.set()
        await old_turn
        assert coordinator.snapshot_session(sid).state is RuntimeSessionState.QUIESCING

        if finish_archive:
            await service._finalize_session(sid, "archive", "web", "default", 1)
            assert lc.state("session", sid)["operation"]["status"] == "completed"
            assert coordinator.snapshot_session(sid).state is RuntimeSessionState.CLOSED
        restored = await service.session(sid, "unarchive", "web")
        assert restored["restored"] is True
        request = AgentRequest(
            request_id="after-unarchive",
            channel_id="web",
            session_id=sid,
            req_method=ReqMethod.CHAT_SEND,
            is_stream=True,
            params={"query": "continue", "mode": "agent.work.normal"},
        )
        events = await _collect_events(runtime.stream(request, trigger_hook=False))

        assert events[-1].event_type == "chat.final"
        assert coordinator.snapshot_session(sid).generation == 2
        assert manager.cleanup_session_calls == [("web", sid)]
    finally:
        release.set()
        await old_turn
        await service.close()
        await runtime.close()


@pytest.mark.asyncio
async def test_quiescing_session_cannot_resume_through_archive_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.runtime.session import RuntimeSessionState
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    sid = "web_archive_fenced"
    runtime = AgentRuntime(agent_manager=FakeAgentManager(), initializer=AsyncMock())
    await runtime.start()
    await runtime._register_session(session_id=sid, channel_id="web")
    await runtime._session_coordinator.quiesce_session(sid)
    stopper = AsyncMock()
    monkeypatch.setattr(runtime, "stop_session_for_archive", stopper)
    lc.begin("session", sid, "archive")
    request = AgentRequest(
        request_id="still-archiving",
        channel_id="web",
        session_id=sid,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "continue"},
    )
    try:
        with pytest.raises(lc.LifecycleError) as error:
            await runtime.invoke(request)
        assert error.value.code == "OPERATION_IN_PROGRESS"
        stopper.assert_not_awaited()
        snapshot = runtime._session_coordinator.snapshot_session(sid)
        assert snapshot.state is RuntimeSessionState.QUIESCING
        assert snapshot.generation == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("generation", [1, 2])
async def test_lifecycle_stop_only_cancels_its_heartbeat_generation(
    monkeypatch: pytest.MonkeyPatch,
    generation: int,
) -> None:
    from jiuwenswarm.runtime.session import RuntimeSessionState

    sid = "web_restored_heartbeat"
    manager = _ArchiveStopAgentManager([])
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
    monkeypatch.setattr(runtime, "_stop_team_runtime_for_lifecycle", AsyncMock())
    await runtime.start()
    await runtime._register_session(session_id=sid, channel_id="web")
    await runtime._session_coordinator.close_session(sid)
    await runtime._register_session(session_id=sid, channel_id="web")
    heartbeat_stop = AsyncMock(return_value=False)
    runtime._admission_controller = SimpleNamespace(stop_active_heartbeat=heartbeat_stop)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def heartbeat() -> None:
        entered.set()
        await release.wait()

    task = asyncio.create_task(runtime._session_coordinator.run_unary(
        sid, "new-heartbeat", SessionWorkKind.HEARTBEAT, heartbeat
    ))
    try:
        await entered.wait()
        await runtime.stop_session_for_lifecycle(
            channel_id="web", session_id=sid, generation=generation, stop_runner=True
        )

        snapshot = runtime._session_coordinator.snapshot_session(sid)
        assert snapshot.generation == 2
        if generation == 1:
            heartbeat_stop.assert_not_awaited()
            runtime._stop_team_runtime_for_lifecycle.assert_not_awaited()
            assert snapshot.state is RuntimeSessionState.ACTIVE
            assert not task.done()
            assert manager.cleanup_session_calls == []
        else:
            heartbeat_stop.assert_awaited_once_with(sid)
            assert snapshot.state is RuntimeSessionState.CLOSED
            assert task.done()
            assert manager.cleanup_session_calls == [("web", sid)]
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_lifecycle_stop_rechecks_generation_after_heartbeat_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.runtime.session import RuntimeSessionState

    sid = "web_replaced_during_heartbeat_stop"
    manager = _ArchiveStopAgentManager([])
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
    monkeypatch.setattr(runtime, "_stop_team_runtime_for_lifecycle", AsyncMock())
    await runtime.start()
    await runtime._register_session(session_id=sid, channel_id="web")
    entered = asyncio.Event()
    release = asyncio.Event()
    tasks = []

    async def new_heartbeat() -> None:
        entered.set()
        await release.wait()

    async def replace_while_stopping(session_id: str) -> bool:
        await runtime._session_coordinator.close_session(session_id, generation=1)
        await runtime._register_session(session_id=session_id, channel_id="web")
        tasks.append(asyncio.create_task(runtime._session_coordinator.run_unary(
            sid, "new-heartbeat", SessionWorkKind.HEARTBEAT, new_heartbeat
        )))
        await entered.wait()
        return True

    runtime._admission_controller = SimpleNamespace(stop_active_heartbeat=replace_while_stopping)
    try:
        await runtime.stop_session_for_lifecycle(
            channel_id="web", session_id=sid, generation=1, stop_runner=True
        )

        snapshot = runtime._session_coordinator.snapshot_session(sid)
        assert snapshot.generation == 2
        assert snapshot.state is RuntimeSessionState.ACTIVE
        assert not tasks[0].done()
        runtime._stop_team_runtime_for_lifecycle.assert_not_awaited()
        assert manager.cleanup_session_calls == []
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_lifecycle_stop_does_not_select_replacement_admission_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = "web_heartbeat_admission_replaced"
    runtime = AgentRuntime(
        agent_manager=_ArchiveStopAgentManager([]), initializer=AsyncMock()
    )
    monkeypatch.setattr(runtime, "_stop_team_runtime_for_lifecycle", AsyncMock())
    await runtime.start()
    await runtime._register_session(session_id=sid, channel_id="web")
    admission = SessionRunAdmission()
    runtime._admission_controller = admission

    async def preempt(run_id: str) -> bool:
        await admission.end_heartbeat(sid, run_id)
        return True

    preemptor = AsyncMock(side_effect=preempt)
    admission.set_heartbeat_preemptor(preemptor)
    assert await admission.try_begin_heartbeat(sid, "old-run")
    await admission._condition.acquire()
    task = asyncio.create_task(runtime.stop_session_for_lifecycle(
        channel_id="web", session_id=sid, generation=1, stop_runner=True
    ))
    try:
        await asyncio.sleep(0)
        assert not task.done()
        await runtime._session_coordinator.close_session(sid, generation=1)
        await runtime._register_session(session_id=sid, channel_id="web")
        # Model the lock holder replacing its admission marker before release.
        admission._states[sid].heartbeat_run_id = "new-run"
        admission._condition.release()
        await asyncio.wait_for(task, 1)

        preemptor.assert_not_awaited()
        assert admission._states[sid].heartbeat_run_id == "new-run"
        assert runtime._session_coordinator.snapshot_session(sid).generation == 2
        runtime._stop_team_runtime_for_lifecycle.assert_not_awaited()
    finally:
        if admission._condition.locked():
            admission._condition.release()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("parked_request", [False, True])
async def test_stop_session_for_archive_cancels_requests_without_waiting_for_caches(
    monkeypatch, parked_request,
) -> None:
    """Real cached adapters clean promptly, with or without a parked request."""
    from collections import Counter

    from jiuwenswarm.agents.harness import team as team_harness
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.agent_manager import AgentManager
    from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle
    from jiuwenswarm.server.runtime.session.session_manager import SessionManager

    sid = "web_parked_3"
    other_sid = "web_other"
    monkeypatch.setattr(
        session_lifecycle, "assert_runtime_owner", lambda session_id: None
    )
    monkeypatch.setattr(session_lifecycle, "release_runtime", lambda session_id: None)
    monkeypatch.setattr(
        team_harness,
        "get_team_manager",
        lambda channel_id=None: _RecordingTeamManager([]),
    )
    root = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    root._is_session_scoped_adapter = False
    root._active_session_ids = Counter()
    root._session_agent_tasks = {}
    root._session_adapter_locks = {sid: asyncio.Lock()}
    root._session_adapter_last_used = {}
    root._session_adapter_versions = {}
    root._session_adapter_reload_failures = {}

    def child_adapter(session_id):
        child = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
        child._is_session_scoped_adapter = True
        child._parent_session_id = session_id
        child._active_session_ids = Counter()
        child._session_agent_tasks = {}
        child._permission_state = SimpleNamespace(permission_isolated=False)
        child._has_live_root_permission_owner = lambda sid: False
        child.is_deep_agent_executing_for_session = lambda sid: False
        child.cleanup = AsyncMock()
        return child

    child = child_adapter(sid)
    other = child_adapter(other_sid)
    root._session_adapters = {sid: child, other_sid: other}
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._adapter = root
    facade._session_manager = SessionManager()
    manager = AgentManager()
    manager.agents["web"] = {"team::": facade}
    manager.release_subagent_runtime_for_session = AsyncMock(return_value=False)
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    async def parked_handler(adapter, session_id, ready):
        adapter._register_session_agent_task(session_id)
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            adapter._unregister_session_agent_task(session_id)

    ready = asyncio.Event()
    other_task = asyncio.create_task(parked_handler(other, other_sid, ready))
    await ready.wait()
    request_task = None
    if parked_request:
        ready = asyncio.Event()
        request_task = asyncio.create_task(parked_handler(child, sid, ready))
        await ready.wait()
    try:
        assert facade.has_session_runtime(sid)
        # Cached adapters are retained until cleanup. A permanently parked
        # request must be cancelled and joined instead of waiting for a tick.
        await asyncio.wait_for(
            runtime.stop_session_for_archive(channel_id="web", session_id=sid),
            timeout=0.5,
        )
        assert not facade.has_session_runtime(sid)
        assert not child.is_session_active(sid)
        child.cleanup.assert_awaited_once()
        if request_task is not None:
            assert request_task.cancelled()
        assert not other_task.done()
        assert facade.has_session_runtime(other_sid)
        other.cleanup.assert_not_awaited()
    finally:
        for task in (request_task, other_task):
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *[task for task in (request_task, other_task) if task is not None],
            return_exceptions=True,
        )

@pytest.mark.asyncio
@pytest.mark.parametrize("stop_fails", [False, True])
async def test_close_stops_owned_team_via_session_lifecycle(stop_fails) -> None:
    """The unified Team lifecycle replaces the removed global stream API."""
    from jiuwenswarm.runtime.session_lifecycle import (
        SessionDescriptor as LifecycleDescriptor,
        SessionKind,
        SessionLifecycleTarget,
    )

    manager = FakeAgentManager()
    initializer = AsyncMock()
    lifecycle = SimpleNamespace(stop_session=AsyncMock(
        side_effect=RuntimeError("team stop failed") if stop_fails else None,
    ))
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=initializer,
        session_runtime_lifecycle=lifecycle,
    )
    snapshot = await runtime._session_coordinator.register_session("owned-team", "web")
    await runtime._session_coordinator.register_session("ordinary-agent", "web")
    runtime._participant_registry.remember_target(SessionLifecycleTarget(
        descriptor=LifecycleDescriptor(
            session_id="owned-team", channel_id="web", mode="team", work_mode="work",
        ),
        kind=SessionKind.TEAM,
    ))
    if stop_fails:
        with pytest.raises(RuntimeError, match="team stop failed"):
            await runtime.close()
    else:
        await runtime.close()
    lifecycle.stop_session.assert_awaited_once()
    context = lifecycle.stop_session.await_args.args[0]
    assert context.session_id == "owned-team"
    assert context.generation == snapshot.generation
    assert lifecycle.stop_session.await_args.kwargs == {"reason": "runtime_closed"}
    assert manager.cleanup_calls == 1
    assert runtime.closed is True
    initializer.assert_not_awaited()
    await runtime.close()
    assert lifecycle.stop_session.await_count == 1


@pytest.mark.asyncio
async def test_runtime_close_does_not_clear_another_runtime_managers() -> None:
    first_manager, second_manager = FakeAgentManager(), FakeAgentManager()
    first = AgentRuntime(agent_manager=first_manager, initializer=AsyncMock())
    second = AgentRuntime(agent_manager=second_manager, initializer=AsyncMock())
    await first.close()
    assert first_manager.cleanup_calls == 1
    assert second_manager.cleanup_calls == 0
    assert second.agent_manager is second_manager
    await second.start()
    await second.close()
    assert second_manager.cleanup_calls == 1


@pytest.mark.parametrize("browser_attached", [False, True])
@pytest.mark.parametrize("managed_design", [False, True])
def test_managed_design_request_keeps_its_own_result_waiter(monkeypatch, browser_attached, managed_design):
    from jiuwenswarm.agents.harness import team

    monkeypatch.setattr(team, "get_team_manager", lambda _: SimpleNamespace(
        has_interactive_waiter=lambda _: browser_attached,
    ))
    runtime = AgentRuntime(agent_manager=FakeAgentManager())
    request = AgentRequest(
        request_id="voice-task", channel_id="video_tool", session_id="design-chat",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": "team.design", **({"managed_task_binding": {"endpoint": "gateway", "task_id": "task"}}
                                         if managed_design else {})},
    )
    kind = runtime._team_waiter_kind(request, work_kind=SessionWorkKind.TEAM_REQUEST, background=False)
    expected = (TeamWaiterKind.REQUEST if managed_design else
                TeamWaiterKind.NONE if browser_attached else TeamWaiterKind.PERSISTENT)
    assert kind is expected

def _session_waiting_on_card() -> SimpleNamespace:
    waiting = SimpleNamespace(state=SessionExecutionState.WAITING_FOR_CONTROL)
    return SimpleNamespace(
        _session_coordinator=SimpleNamespace(
            snapshot_session=lambda _sid: SimpleNamespace(executions=(waiting,))
        )
    )


async def test_voice_task_is_refused_before_admission_and_the_card_stays_clickable() -> None:
    """#5487: admitting a voice turn cancels the execution that waits on a card,
    so the card could no longer be clicked. The refusal must happen before
    admission and be a terminal chat.error, so the voice task fails instead of
    becoming unknown and holding the voice queue."""
    seen: list[str] = []

    class CardAgent(FakeAgent):
        async def process_message_stream(self, request: AgentRequest):
            seen.append(request.request_id)
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.ask_user_question",
                    "request_id": "call_cua",
                    "source": "confirm_interrupt",
                    "questions": [],
                },
            )

        async def deliver_control_input(self, request: AgentRequest):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "approved"},
                is_complete=True,
            )

    class CardManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent

    manager = CardManager()
    manager.agent = CardAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime._trigger_before_chat_request_hook = AsyncMock()
    session_id = "voice-card-session"
    params = {"mode": "agent", "work_mode": "work"}
    typed = AgentRequest(
        request_id="typed", channel_id="web", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=True, params={**params, "query": "open notepad"},
    )
    await _collect_events(runtime.stream(typed, trigger_hook=False))

    voice = AgentRequest(
        request_id="task-voice", channel_id="video_tool", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=True, params={**params, "query": "append a line"},
    )
    events = await _collect_events(runtime.stream(voice, trigger_hook=False))

    assert [(event.event_type, event.ok, event.is_complete) for event in events] == [
        ("chat.error", False, True)
    ]
    assert seen == ["typed"]
    snapshot = runtime._session_coordinator.snapshot_session(session_id)
    assert snapshot is not None
    assert [item.state.value for item in snapshot.executions] == ["waiting_for_control"]

    click = AgentRequest(
        request_id="click", channel_id="web", session_id=session_id,
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={
            **params, "query": "", "request_id": "call_cua", "source": "confirm_interrupt",
            "answers": [{"question": "", "selected_options": ["allow_once"]}],
        },
    )
    clicked = await asyncio.wait_for(_collect_events(runtime.stream(click, trigger_hook=False)), timeout=0.5)
    assert [event.event_type for event in clicked] == ["chat.final"]


def test_typed_input_still_supersedes_a_waiting_card() -> None:
    request = AgentRequest(
        request_id="r1", channel_id="web", session_id="chat-1",
        req_method=ReqMethod.CHAT_SEND, params={"mode": "agent.code.normal"},
    )

    assert AgentRuntime._voice_task_card_refusal(_session_waiting_on_card(), request) == []


async def test_voice_task_approval_resume_reaches_the_chat_agent_that_owns_it() -> None:
    """#5885: a voice task runs on its chat's agent (#9603), so the approval it
    raises waits there. The resume arrives on ``video_tool``; looking the agent
    up by that ingress channel found nothing, the resumed turn produced no final
    and the task became unknown, blocking every later voice task in the chat."""
    seen: list[tuple[str, str]] = []

    class ChatAgent(FakeAgent):
        async def process_message_stream(self, request: AgentRequest):
            seen.append(("stream", request.request_id))
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.ask_user_question",
                    "request_id": "call_notepad",
                    "source": "permission_interrupt",
                    "questions": [],
                },
            )

        async def deliver_control_input(self, request: AgentRequest):
            seen.append(("control", request.request_id))
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "notepad typed"},
                is_complete=True,
            )

    class ChatOwnedManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str) -> object:
            return self.agent if channel_id == "web" else None

    manager = ChatOwnedManager()
    manager.agent = ChatAgent()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )
    runtime._trigger_before_chat_request_hook = AsyncMock()
    session_id = "voice-task-chat"
    params = {"mode": "agent", "work_mode": "work"}
    with patch(
        "jiuwenswarm.runtime.request.resolve_request_owner_channel",
        side_effect=lambda request: "web" if request.channel_id == "video_tool" else request.channel_id,
    ):
        task = AgentRequest(
            request_id="task-1", channel_id="video_tool", session_id=session_id,
            req_method=ReqMethod.CHAT_SEND, is_stream=True,
            params={**params, "query": "open notepad and type hello"},
        )
        await _collect_events(runtime.stream(task, trigger_hook=False))

        resume = AgentRequest(
            request_id="task-1", channel_id="video_tool", session_id=session_id,
            req_method=ReqMethod.CHAT_SEND, is_stream=True,
            params={
                **params, "query": "", "request_id": "call_notepad",
                "source": "permission_interrupt",
                "answers": [{"question": "", "selected_options": ["allow_once"]}],
            },
        )
        resumed = await asyncio.wait_for(
            _collect_events(runtime.stream(resume, trigger_hook=False)), timeout=0.5,
        )

    assert [event.event_type for event in resumed] == ["chat.final"]
    assert seen == [("stream", "task-1"), ("control", "task-1")]


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_chat_runtime_works_without_duplex_plugin(monkeypatch, streaming):
    import builtins

    original_import = builtins.__import__

    def without_duplex(name, *args, **kwargs):
        if name == "jiuwenswarm.extensions.video_duplex" or name.startswith(
            "jiuwenswarm.extensions.video_duplex."
        ):
            raise ModuleNotFoundError(name, name=name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_duplex)
    from jiuwenswarm.server.runtime.agent_adapter.adapter_hooks import ExtensionAdapterHookServices
    from jiuwenswarm.server.runtime.video_task.server_adapter import VoiceTaskServerAdapter

    await ExtensionAdapterHookServices().sync_conversation_context(object(), "ordinary-chat")
    assert VoiceTaskServerAdapter.methods
    manager = FakeAgentManager()

    async def no_op(*args):
        return None

    runtime = AgentRuntime(
        agent_manager=manager, initializer=no_op, plan_controller=FakePlanController()
    )
    runtime._trigger_before_chat_request_hook = no_op
    request = AgentRequest(
        request_id="without-duplex", channel_id="process_cli", req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent", "work_mode": "work"},
    )
    events = ([event async for event in runtime.stream(request)] if streaming
              else await runtime.invoke(request))
    assert events[-1].event_type == "chat.final"
    assert events[-1].is_complete
    assert manager.foreground_calls == ["begin", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["subagent_skill_load", "subagent_tool_permission"])
async def test_expired_child_question_releases_only_its_own_wait(source: str) -> None:
    control_id = f"{source}_probe"
    admission = SessionRunAdmission()
    session_id = "expiry-session"

    class ExpiringAgent(FakeAgent):
        async def process_message_stream(self, request: AgentRequest):
            for event in ("chat.ask_user_question", "chat.ask_user_question_expired"):
                yield AgentResponseChunk(
                    request_id=request.request_id, channel_id=request.channel_id,
                    payload={"event_type": event, "request_id": control_id, "source": source},
                )
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "chat.final", "content": "timeout"}, is_complete=True,
            )

    manager = FakeAgentManager()
    manager.agent = ExpiringAgent()
    runtime = AgentRuntime(
        agent_manager=manager, initializer=AsyncMock(), plan_controller=FakePlanController(),
        admission_controller=admission,
    )
    request = AgentRequest(
        request_id="expiring", channel_id="web", session_id=session_id, req_method=ReqMethod.CHAT_SEND,
        params={"query": "ask", "mode": "agent", "work_mode": "work"}, is_stream=True,
    )
    try:
        events = [event.event_type async for event in runtime.stream(request, trigger_hook=False)]
        assert events[-2:] == ["chat.ask_user_question_expired", "chat.final"]
        assert not admission.has_pending_interaction(session_id)
        assert not runtime._session_coordinator.unanswered_interactions(session_id)
        assert await admission.try_begin_heartbeat(session_id, "after-timeout")
    finally:
        await runtime.close()

@pytest.mark.asyncio
async def test_session_input_rejects_immediately_without_lookup() -> None:
    """Manager 未实现查询接口时确定性拒绝，不得白等满预算（review #205401688）。"""

    class _NoLookupManager(FakeAgentManager):
        pass

    manager = _NoLookupManager()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    async def _fake_manager(_request):
        return manager

    runtime._get_request_manager = _fake_manager
    request = AgentRequest(
        request_id="no-lookup-request",
        channel_id="web",
        session_id="no-lookup-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "补充输入", "mode": "agent", "work_mode": "work",
                "input_mode": "steer"},
        is_stream=True,
    )
    started = time.monotonic()
    try:
        with pytest.raises(SessionInputRejectedError, match="session has no active agent"):
            async for _ in runtime._stream_session_input_started(request, "web"):
                pass
    finally:
        await runtime.close()
    assert time.monotonic() - started < 2.0


@pytest.mark.asyncio
async def test_session_input_late_registration_timeout_is_logged(monkeypatch, caplog) -> None:
    """等待超时必须留痕并携带预算与 session（review #205401705）。"""

    class _NeverManager(FakeAgentManager):
        def get_agent_for_session_nowait(self, channel_id: str, session_id: str):
            return None

    monkeypatch.setattr(
        "jiuwenswarm.runtime.service._AGENT_LATE_REG_WAIT_SECONDS", 0.2, raising=True
    )
    manager = _NeverManager()
    runtime = AgentRuntime(
        agent_manager=manager,
        initializer=AsyncMock(),
        plan_controller=FakePlanController(),
    )

    async def _fake_manager(_request):
        return manager

    runtime._get_request_manager = _fake_manager
    request = AgentRequest(
        request_id="never-registered-request",
        channel_id="web",
        session_id="never-registered-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "补充输入", "mode": "agent", "work_mode": "work",
                "input_mode": "steer"},
        is_stream=True,
    )
    try:
        with caplog.at_level(logging.INFO):
            with pytest.raises(SessionInputRejectedError, match="session has no active agent"):
                async for _ in runtime._stream_session_input_started(request, "web"):
                    pass
    finally:
        await runtime.close()
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "waiting for agent late registration" in messages
    assert "did not register within" in messages
    assert "never-registered-session" in messages
