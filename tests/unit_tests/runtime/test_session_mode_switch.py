"""Explicit mode switches from Web keep one Session and its project index."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace
from unittest.mock import AsyncMock
from weakref import WeakValueDictionary

import psutil
import pytest

from agent_gateway.channel_manager.web import app_web_handlers
from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.service import AgentRuntime, SessionModeSwitchError
from jiuwenswarm.runtime.session import SessionWorkKind
from jiuwenswarm.server.runtime.session import lifecycle, session_history, session_metadata


@pytest.fixture(params=sorted(session_metadata.MODE_SWITCH_CHANNELS))
def session_channel(request):
    """Every mode-switch channel must run the same mode.set and mode.get logic."""
    return request.param


@pytest.fixture(params=[("default_code", ""), ("project-123", "C:/projects/sample")])
def mode_session(session_channel, tmp_path, monkeypatch, request):
    sessions = tmp_path / "sessions"
    project_id, project_dir = request.param
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lifecycle, "get_agent_root_dir", lambda: tmp_path)
    session_metadata.init_session_metadata(
        session_id="one-session",
        channel_id=session_channel,
        user_id="user-1",
        mode="agent.code.normal",
        project_id=project_id,
        project_dir=project_dir,
        work_mode="code",
    )
    yield project_id, project_dir
    session_metadata._METADATA_QUEUE.join()
    session_metadata.remove_session_metadata_cache("one-session")


def _switch(runtime, channel_id, target_mode, expected_mode, *, user_id="user-1"):
    """Call the public mode.set entry for the fixture Session."""
    return runtime.switch_session_mode(
        session_id="one-session",
        target_mode=target_mode,
        expected_mode=expected_mode,
        channel_id=channel_id,
        user_id=user_id,
    )


def _get_mode(channel_id, *, user_id="user-1"):
    """Call the public mode.get entry for the fixture Session."""
    return AgentRuntime.get_session_mode(
        session_id="one-session", channel_id=channel_id, user_id=user_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario,blocked", [
    ("observer", False),
    ("observer_without_stream", False),
    ("finished_turn", False),
    ("pending_turn", True),
    ("inflight_turn", True),
    ("active_round", True),
    ("removed_observer", True),
])
async def test_mode_switch_with_team_observer(
    mode_session, session_channel, monkeypatch, scenario, blocked,
):
    from jiuwenswarm.agents.harness.team import team_manager

    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    manager = team_manager.TeamManager()
    monkeypatch.setattr(team_manager, "_team_manager", manager)
    stream = asyncio.get_running_loop().create_future()
    if scenario != "observer_without_stream":
        manager._stream_tasks["one-session"] = stream
    manager.add_waiter("one-session", "observer", asyncio.Queue(), attach_only=True)
    runtime.begin_chat_request("one-session", "observer")
    if scenario == "finished_turn":
        runtime.begin_chat_request("one-session", "turn")
        manager.begin_round("one-session", "turn")
        assert await manager.release_round("one-session", "turn")
    elif scenario == "pending_turn":
        runtime.begin_chat_request("one-session", "turn")
    elif scenario == "inflight_turn":
        manager.begin_request("one-session", "automation")
    elif scenario == "active_round":
        manager.begin_round("one-session", "automation")
    elif scenario == "removed_observer":
        manager.remove_waiter("one-session", "observer")

    try:
        if blocked:
            with pytest.raises(SessionModeSwitchError) as busy:
                _switch(runtime, session_channel, "agent.work.normal", "team.work.normal")
            assert busy.value.code == "SESSION_BUSY"
            assert _get_mode(session_channel)["mode"] == "team.work.normal"
        else:
            result = _switch(runtime, session_channel, "agent.work.normal", "team.work.normal")
            assert result["changed"] is True
            assert _get_mode(session_channel)["mode"] == "agent.work.normal"
    finally:
        stream.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("team_work,tracked,blocked", [
    (None, True, False),
    ("round", True, True),
    ("round", False, True),
    ("request", False, True),
])
async def test_mode_switch_with_observer_attached_after_the_round(
    mode_session, session_channel, monkeypatch, team_work, tracked, blocked,
):
    """A page reloaded after a Team round re-attaches while the leader stream lives on.

    Nothing parks that observer until the next round, so its execution stays
    RUNNING. It owns no turn and must not refuse the switch; Team work does.
    """
    from contextlib import AsyncExitStack, aclosing

    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.runtime.session import RuntimeSessionCoordinator
    from jiuwenswarm.runtime.session.model import (
        TEAM_ATTACH_ONLY_PARAM,
        SessionExecutionState,
        TeamExecutionDetails,
        TeamWaiterKind,
    )
    from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _consume_attach_only_stream

    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    coordinator = RuntimeSessionCoordinator()
    session = await coordinator.register_session("one-session", session_channel)
    manager = team_manager.TeamManager()
    monkeypatch.setattr(team_manager, "_team_manager", manager)
    manager.bind_generation("one-session", session.generation)
    runtime = AgentRuntime(
        agent_manager=AsyncMock(),
        initializer=AsyncMock(),
        session_coordinator=coordinator,
        session_runtime_lifecycle=TeamSessionLifecycleAdapter(coordinator=coordinator, team_manager=manager),
    )
    _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    # The round is over; the persistent leader stream is still registered.
    leader_stream = asyncio.get_running_loop().create_future()
    manager._stream_tasks["one-session"] = leader_stream
    attached = asyncio.Event()
    startup = AsyncExitStack()

    async def signal_attached() -> None:
        attached.set()

    startup.push_async_callback(signal_attached)
    request = AgentRequest(
        request_id="observer",
        channel_id=session_channel,
        session_id="one-session",
        params={"mode": "team", TEAM_ATTACH_ONLY_PARAM: True},
    )

    async def observe() -> None:
        events = coordinator.run_team_stream(
            "one-session",
            "observer",
            SessionWorkKind.TEAM_REQUEST,
            lambda context: _consume_attach_only_stream(
                request=request,
                team_manager=manager,
                startup=startup,
                generation=context.session.generation,
            ),
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
        )
        async with aclosing(events):
            async for _chunk in events:
                pass

    observer = asyncio.create_task(observe())
    if tracked:
        runtime.begin_chat_request("one-session", "observer")
    try:
        await asyncio.wait_for(attached.wait(), timeout=2)
        execution = next(
            item for item in coordinator.snapshot_session("one-session").executions
            if item.request_id == "observer"
        )
        assert execution.state is SessionExecutionState.RUNNING
        if team_work == "round":
            manager.begin_round("one-session", "automation")
        elif team_work == "request":
            manager.begin_request("one-session", "automation")

        if blocked:
            with pytest.raises(SessionModeSwitchError) as busy:
                _switch(runtime, session_channel, "agent.work.normal", "team.work.normal")
            assert busy.value.code == "SESSION_BUSY"
            assert _get_mode(session_channel)["mode"] == "team.work.normal"
        else:
            result = _switch(runtime, session_channel, "agent.work.normal", "team.work.normal")
            assert result["changed"] is True
            assert _get_mode(session_channel)["mode"] == "agent.work.normal"
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
        leader_stream.cancel()
        await coordinator.close_session("one-session")


def test_mode_set_preserves_project_index_and_blocks_stale_write(mode_session, session_channel, monkeypatch):
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    stale = session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )

    project_id, project_dir = mode_session
    assert _switch(runtime, session_channel, "agent.work.normal", "agent.code.normal") == {
        "previous_mode": "agent.code.normal",
        "mode": "agent.work.normal",
        "work_mode": "code",
        "project_id": project_id,
        "changed": True,
    }
    assert [item["mode"] for item in markers] == ["agent.work.normal"]

    stale["mode"] = "agent.code.normal"
    stale["title"] = "late title"
    session_metadata._write_metadata_sync(
        "one-session",
        stale,
        session_metadata._MetadataWriteOptions(merge_fields=frozenset({"mode", "title"})),
    )
    persisted = session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )
    assert persisted["mode"] == "agent.work.normal"
    assert persisted["title"] == "late title"
    assert (persisted["project_id"], persisted["project_dir"], persisted["work_mode"]) == (
        project_id, project_dir, "code",
    )

    # A partial payload without session_id must not undo the guard through
    # identity recovery.
    session_metadata._write_metadata_sync(
        "one-session", {"mode": "agent.code.normal", "title": "partial write"},
    )
    persisted = session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )
    assert (persisted["mode"], persisted["mode_revision"]) == ("agent.work.normal", 1)

    assert _switch(runtime, session_channel, "agent.work.normal", "agent.code.normal")["changed"] is False
    assert len(markers) == 1


def test_mode_set_rejects_stale_expectation_busy_and_foreign_user(mode_session, session_channel):
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    with pytest.raises(SessionModeSwitchError) as conflict:
        _switch(runtime, session_channel, "team.work.normal", "agent.work.normal")
    assert conflict.value.code == "MODE_CONFLICT"

    with pytest.raises(SessionModeSwitchError) as denied:
        _switch(runtime, session_channel, "agent.work.normal", "agent.code.normal", user_id="user-2")
    assert denied.value.code == "NOT_FOUND"

    runtime.begin_chat_request("one-session", "in-flight")
    with pytest.raises(SessionModeSwitchError) as busy:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    assert busy.value.code == "SESSION_BUSY"
    runtime.end_chat_request("one-session", "in-flight")

    assert session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )["mode"] == "agent.code.normal"


def test_mode_get_reads_persisted_mode_and_checks_user(mode_session, session_channel):
    project_id, _project_dir = mode_session
    assert _get_mode(session_channel, user_id="user-1") == {
        "mode": "agent.code.normal",
        "work_mode": "code",
        "project_id": project_id,
    }
    with pytest.raises(SessionModeSwitchError) as denied:
        _get_mode(session_channel, user_id="user-2")
    assert denied.value.code == "NOT_FOUND"


def test_mode_set_is_refused_in_the_enterprise_edition(mode_session, session_channel, monkeypatch):
    """The enterprise edition fixes a conversation's mode on the server too; mode.get keeps answering."""
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    for target in ("team.code.normal", "agent.code.normal"):
        with pytest.raises(SessionModeSwitchError) as refused:
            _switch(runtime, session_channel, target, "agent.code.normal")
        assert refused.value.code == "BAD_REQUEST"
        assert "enterprise" in str(refused.value)
    assert _get_mode(session_channel)["mode"] == "agent.code.normal"
    assert markers == []
    assert "mode_revision" not in session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    assert _switch(runtime, session_channel, "team.code.normal", "agent.code.normal")["changed"] is True
    assert len(markers) == 1


@pytest.mark.parametrize("mode_fields", [
    {}, {"mode": None}, {"mode": "unknown"}, {"mode": ""},
    {"mode": "future.mode"}, {"mode": 1}, {"mode": []}, {"mode": {}},
    {"mode": "team.design"},
])
def test_unknown_mode_requires_explicit_repair(mode_session, session_channel, monkeypatch, mode_fields):
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    stored.pop("mode", None)
    stored.update(mode_fields)
    metadata_path.write_text(json.dumps(stored), encoding="utf-8")

    with pytest.raises(SessionModeSwitchError) as unknown:
        _get_mode(session_channel, user_id="user-1")
    assert unknown.value.code == "MODE_UNKNOWN"
    assert "explicit mode" in str(unknown.value)
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == stored

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    with pytest.raises(SessionModeSwitchError) as denied:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal", user_id="user-2")
    assert denied.value.code == "NOT_FOUND"

    runtime.begin_chat_request("one-session", "in-flight")
    with pytest.raises(SessionModeSwitchError) as busy:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    assert busy.value.code == "SESSION_BUSY"
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == stored
    runtime.end_chat_request("one-session", "in-flight")

    result = _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    assert result["mode"] == "team.work.normal"
    assert result["previous_mode"] is None
    assert result["changed"] is True
    persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert persisted["mode"] == "team.work.normal"
    assert persisted["mode_revision"] == 1
    for field in ("project_id", "project_dir", "work_mode"):
        assert persisted[field] == stored[field]
    assert _get_mode(session_channel, user_id="user-1")["mode"] == result["mode"]
    assert len(markers) == 1
    assert markers[0]["previous_mode"] is None

    # A later client cannot use the unknown-route repair to overwrite a known route.
    with pytest.raises(SessionModeSwitchError) as conflict:
        _switch(runtime, session_channel, "agent.work.normal", "agent.code.normal")
    assert conflict.value.code == "MODE_CONFLICT"


@pytest.mark.parametrize("stored, client", [
    ("agent.code.plan", "agent.code.normal"),
    ("agent.code.normal", "agent.code.plan"),
])
def test_mode_set_accepts_plan_drift_and_keeps_queued_fields(
    mode_session, session_channel, monkeypatch, stored, client,
):
    """Plan state bypasses mode.set, and a commit drops only the queued route."""
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    session_metadata.patch_session_metadata("one-session", {"mode": stored})
    queued = {"title": (10**9, "queued"), "mode": (10**9, stored), "mode_revision": (10**9, 0)}
    with session_metadata._CACHE_LOCK:
        session_metadata._PENDING_FIELDS[session_metadata._metadata_cache_key("one-session")] = queued
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    result = _switch(runtime, session_channel, "team.code.normal", client)
    assert (result["previous_mode"], result["mode"], result["changed"]) == (stored, "team.code.normal", True)
    cached = session_metadata.get_session_metadata("one-session", enable_writeback=False)
    assert (cached["title"], cached["mode"], cached["mode_revision"]) == ("queued", "team.code.normal", 1)
    with pytest.raises(SessionModeSwitchError) as conflict:
        _switch(runtime, session_channel, "agent.code.normal", "agent.work.plan")
    assert conflict.value.code == "MODE_CONFLICT"


@pytest.mark.parametrize("legacy, canonical", [
    ("team", "team.work.normal"), ("code.team", "team.code.normal"),
    ("code.normal", "agent.code.normal"), ("agent.plan", "agent.work.plan"),
])
def test_legacy_idempotent_mode_set_returns_canonical(mode_session, session_channel, monkeypatch, legacy, canonical):
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    session_metadata.patch_session_metadata("one-session", {"mode": legacy})
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    result = _switch(runtime, session_channel, canonical, canonical)
    assert result["mode"] == canonical
    assert result["previous_mode"] == canonical
    assert result["changed"] is False
    assert _get_mode(session_channel, user_id="user-1")["mode"] == canonical
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    assert json.loads(metadata_path.read_text(encoding="utf-8"))["mode"] == legacy
    assert markers == []


@pytest.mark.parametrize("stored_mode", ["agent.code.normal", "unknown"])
def test_mode_set_rejects_foreign_live_runtime_owner(mode_session, session_channel, stored_mode):
    session_metadata.patch_session_metadata("one-session", {"mode": stored_mode})
    owner = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        with lifecycle.resource_lock("session", "one-session"):
            state = lifecycle.state("session", "one-session")
            state["runtime_owner"] = {
                "pid": owner.pid,
                "started_at": psutil.Process(owner.pid).create_time(),
            }
            lifecycle.save_locked("session", "one-session", state)

        runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
        with pytest.raises(SessionModeSwitchError) as busy:
            _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
        assert busy.value.code == "SESSION_BUSY"
        assert session_metadata.get_session_metadata(
            "one-session", cache_bust=True, enable_writeback=False,
        )["mode"] == stored_mode
    finally:
        owner.terminate()
        owner.wait(timeout=5)


def test_uncommitted_cross_profile_chat_uses_committed_mode(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _switch(runtime, session_channel, "agent.work.normal", "agent.code.normal")
    request = AgentRequest(
        request_id="late-chat",
        channel_id=session_channel,
        session_id="one-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent.code.normal", "work_mode": "code", "query": "hello"},
    )
    normalized = AgentRuntime.normalize_request(request)
    assert normalized.params["mode"] == "agent.work.normal"
    assert normalized.params["work_mode"] == "code"


@pytest.mark.asyncio
async def test_cold_chat_reclassifies_after_remote_switch_before_claim(mode_session, session_channel, monkeypatch):
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    request = AgentRequest(
        request_id="cold-chat",
        channel_id=session_channel,
        session_id="one-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent.code.normal", "query": "hello"},
    )
    assert AgentRuntime.session_work_kind(AgentRuntime.normalize_request(request)) is SessionWorkKind.CHAT_UNARY

    async def claim_after_remote_commit(_request):
        session_metadata.compare_and_set_session_mode(
            "one-session", "team.work.normal", "agent.code.normal",
            channel_id=session_channel, user_id="user-1",
        )
        lifecycle.claim_runtime("one-session")

    monkeypatch.setattr(runtime, "_ensure_session_registered", claim_after_remote_commit)
    normalized, _ = await runtime._normalize_chat_after_claim(request)
    assert normalized.params["mode"] == "team.work.normal"
    assert AgentRuntime.session_work_kind(normalized) is SessionWorkKind.TEAM_REQUEST


@pytest.mark.asyncio
async def test_adopted_chat_reads_authoritative_metadata_once(mode_session, session_channel, monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.runtime.session.model import RuntimeSessionState

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    monkeypatch.setattr(
        runtime._session_coordinator, "snapshot_session",
        lambda _session_id: SimpleNamespace(state=RuntimeSessionState.READY),
    )
    registered = AsyncMock()
    monkeypatch.setattr(runtime, "_ensure_session_registered", registered)
    original_read = session_metadata.get_session_metadata
    reads = []

    def read_metadata(*args, **kwargs):
        reads.append(kwargs)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(session_metadata, "get_session_metadata", read_metadata)
    request = AgentRequest(
        request_id="warm-chat", channel_id=session_channel, session_id="one-session",
        req_method=ReqMethod.CHAT_SEND, params={"mode": "agent.code.normal", "query": "hello"},
    )
    normalized, _ = await runtime._normalize_chat_after_claim(request)
    assert normalized.params["mode"] == "agent.code.normal"
    assert len(reads) == 1
    assert reads[0]["cache_bust"] is True
    registered.assert_awaited_once_with(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_mode, params, work_kind", [
    # Upstream classifies a plan chat as single-Agent chat work; the early claim must leave that as it is.
    ("agent.code.normal", {"mode": "agent.code.plan", "query": "plan this"}, SessionWorkKind.CHAT_UNARY),
    ("agent.code.normal", {"mode": "auto_harness", "query": "run"}, None),
    ("agent.code.normal", {"mode": "agent.code.normal", "query": "hello"}, SessionWorkKind.CHAT_UNARY),
    ("team.code.normal", {"mode": "team.code.normal", "query": ""}, SessionWorkKind.TEAM_REQUEST),
], ids=["plan-chat", "auto-harness-chat", "agent-chat", "team-attach"])
async def test_chat_on_never_switched_session_keeps_its_route(
    mode_session, session_channel, monkeypatch, stored_mode, params, work_kind,
):
    """Without a committed mode.set (switch off), the early claim changes no chat's route or work kind."""
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    session_metadata.patch_session_metadata("one-session", {"mode": stored_mode})
    assert "mode_revision" not in session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )
    if work_kind is SessionWorkKind.TEAM_REQUEST:
        # Opening a Team conversation in the Web UI subscribes with attach_only.
        params = {**params, TEAM_ATTACH_ONLY_PARAM: True}
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    monkeypatch.setattr(runtime, "_ensure_session_registered", AsyncMock())
    request = AgentRequest(
        request_id="plain-chat", channel_id=session_channel, session_id="one-session",
        req_method=ReqMethod.CHAT_SEND, params=dict(params),
    )
    normalized, _ = await runtime._normalize_chat_after_claim(request)
    assert normalized.params["mode"] == params["mode"]
    assert AgentRuntime.session_work_kind(normalized) is work_kind
    assert runtime._non_team_attachment_completion(normalized) is None


@pytest.mark.parametrize("method", ["mode.set", "mode.get"])
def test_mode_requests_are_forwarded_by_the_web_channel(method):
    """The Gateway must hand Web mode requests to AgentServer."""
    assert ReqMethod(method).value == method
    assert method in app_web_handlers._FORWARD_REQ_METHODS
    assert method in app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS


@pytest.mark.parametrize("stored, caller, owns", [
    ("web", "web", True),
    ("web", "feishu", False),
    ("", "web", False),
    (None, "web", False),
    ("process_cli", "process_cli", False),
    ("feishu", "web", False),
])
def test_mode_switch_channel_owns_only_its_own_sessions(stored, caller, owns):
    """Web addresses only Sessions it created; other channels and unchanneled Sessions are refused."""
    assert session_metadata.mode_switch_channel_owns({"channel_id": stored}, caller) is owns


@pytest.mark.parametrize("stored_channel", ["feishu", ""])
def test_mode_switch_rejects_a_session_owned_by_another_channel(
    mode_session, session_channel, monkeypatch, stored_channel,
):
    """A Session another channel created, or one without a recorded channel, cannot be switched."""
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    stored["channel_id"] = stored_channel
    metadata_path.write_text(json.dumps(stored), encoding="utf-8")
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    with pytest.raises(SessionModeSwitchError) as switch:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    assert switch.value.code == "NOT_FOUND"
    with pytest.raises(SessionModeSwitchError) as read:
        _get_mode(session_channel)
    assert read.value.code == "NOT_FOUND"
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == stored
    assert markers == []


_NPC_ROSTER = {"members": [{"name": "fisherman", "role_instructions": "You are the fisherman.", "title": "", "desc": "fish"}]}


@pytest.mark.parametrize("bound_fields", [
    {"agent_group_name": "research-experts"},
    {"team_group_identity": {"name": "research-experts"}},
    {"session_runtime_binding": {"agent": "claude"}},
    {"cron_id": "daily-report"},
    {"execution_profile": "app_role", "role_instructions": "You are the village chief."},
    {"execution_profile": "app_role", "role_instructions": "You are the village chief.",
     "npc_team": _NPC_ROSTER, "npc_member_sessions": {"fisherman": "member-session"}},
])
def test_mode_set_rejects_sessions_with_a_bound_executor(mode_session, session_channel, monkeypatch, bound_fields):
    """Agent groups, external agents, scheduled tasks and application roles keep their executor for life."""
    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    stored.update(bound_fields)
    metadata_path.write_text(json.dumps(stored), encoding="utf-8")
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    with pytest.raises(SessionModeSwitchError) as rejected:
        _switch(runtime, session_channel, "team.code.normal", "agent.code.normal")
    assert rejected.value.code == "BAD_REQUEST"
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == stored
    assert markers == []
    # Reading the route stays available so a client can show why it is fixed.
    assert _get_mode(session_channel)["mode"] == "agent.code.normal"


def test_mode_set_cannot_move_a_native_npc_team_out_of_team_mode(mode_session, session_channel, monkeypatch):
    """An application role on the native Team runtime keeps the Team mode it was created with."""
    from jiuwenswarm.runtime.app_role import is_app_role_team

    markers = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: markers.append(item))
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    stored.update({"execution_profile": "app_role", "role_instructions": "You are the village chief.",
                   "npc_team": _NPC_ROSTER, "mode": "team.code.normal"})
    metadata_path.write_text(json.dumps(stored), encoding="utf-8")
    assert is_app_role_team(stored)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    with pytest.raises(SessionModeSwitchError) as rejected:
        _switch(runtime, session_channel, "agent.code.normal", "team.code.normal")
    assert rejected.value.code == "BAD_REQUEST"
    assert "application role" in str(rejected.value)
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == stored
    assert markers == []
    assert _get_mode(session_channel)["mode"] == "team.code.normal"


@pytest.mark.asyncio
async def test_mode_get_waits_for_timed_out_mode_sets_during_runtime_start(monkeypatch, session_channel):
    from jiuwenswarm.server import agent_ws_server

    started = asyncio.Event()
    ready = asyncio.Event()
    stored_mode = "agent.code.normal"
    read_modes = []
    completed_sets = []
    responses = []

    class Runtime:
        async def start(self):
            started.set()
            await ready.wait()

        def switch_session_mode(self, *, target_mode, **_kwargs):
            nonlocal stored_mode
            changed = stored_mode != target_mode
            stored_mode = target_mode
            completed_sets.append(changed)
            return {"mode": stored_mode, "changed": changed}

    def get_session_mode(*, session_id, channel_id, user_id):
        assert (session_id, channel_id, user_id) == ("one-session", session_channel, "user-1")
        assert completed_sets == [True, False]
        read_modes.append(stored_mode)
        return {"mode": stored_mode}

    async def send_wire(_ws, payload):
        responses.append(payload)

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._mode_request_locks = WeakValueDictionary()
    monkeypatch.setattr(server, "_execution_runtime", lambda: Runtime())
    monkeypatch.setattr(AgentRuntime, "get_session_mode", staticmethod(get_session_mode))
    monkeypatch.setattr(agent_ws_server, "send_wire_payload", send_wire)
    send_lock = asyncio.Lock()

    def request(request_id, method):
        return AgentRequest(
            request_id=request_id,
            channel_id=session_channel,
            session_id="one-session",
            user_id="user-1",
            req_method=method,
            params={
                "session_id": "one-session",
                "mode": "team.work.normal",
                "expected_mode": "agent.code.normal",
            },
        )

    first = asyncio.create_task(server._handle_mode_set(None, request("set-1", ReqMethod.MODE_SET), send_lock))
    await asyncio.wait_for(started.wait(), timeout=1)
    second = asyncio.create_task(server._handle_mode_set(None, request("set-2", ReqMethod.MODE_SET), send_lock))
    await asyncio.sleep(0)
    read = asyncio.create_task(server._handle_mode_get(None, request("get", ReqMethod.MODE_GET), send_lock))
    await asyncio.sleep(0)
    assert not read.done()
    assert read_modes == []

    ready.set()
    await asyncio.wait_for(asyncio.gather(first, second, read), timeout=1)
    assert read_modes == ["team.work.normal"]
    assert len(responses) == 3


def _capture_transcript_items(monkeypatch, session_history):
    """Capture written transcript items while keeping the metadata write real."""
    items: list[dict[str, object]] = []
    monkeypatch.setattr(
        session_history,
        "_enqueue_history_item",
        lambda _sid, item, **_kwargs: items.append(item),
    )
    return items


def _commit_and_flush(runtime, channel_id, target_mode="agent.work.normal"):
    _switch(runtime, channel_id, target_mode, "agent.code.normal")
    session_metadata.flush_pending_writes()


def _persisted_mode():
    metadata = session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )
    return metadata["mode"], metadata.get("mode_revision")


def test_late_team_record_keeps_label_but_not_routing_mode(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    items = _capture_transcript_items(monkeypatch, session_history)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _commit_and_flush(runtime, session_channel)
    assert _persisted_mode() == ("agent.work.normal", 1)

    # A team monitor frame flushed after the switch: ``mode`` here is the
    # transcript label (``_is_team_relevant`` reads it), never a routing
    # decision. Writing it back would resurrect the route mode.set committed.
    session_history.append_history_record(
        session_id="one-session",
        request_id="team-member-1",
        channel_id=session_channel,
        role="assistant",
        content="",
        timestamp=1_700_000_000.0,
        event_type="chat.tool_call",
        extra={"tool_call": {"name": "team_member", "arguments": {}}},
        mode="team",
    )
    session_metadata.flush_pending_writes()

    assert _persisted_mode() == ("agent.work.normal", 1)
    assert items[-1]["mode"] == "team"


def test_late_subagent_record_cannot_restore_stale_routing_mode(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    items = _capture_transcript_items(monkeypatch, session_history)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _commit_and_flush(runtime, session_channel)
    assert _persisted_mode() == ("agent.work.normal", 1)

    # agent_observability forwards a sub-agent LLM record into the parent
    # Session without ``subagent_id``, carrying the mode captured when the
    # parent request started — already stale after the switch above.
    session_history.append_history_record(
        session_id="one-session",
        request_id="llm-end-1",
        channel_id=session_channel,
        role="assistant",
        content="sub-agent llm record",
        timestamp=1_700_000_001.0,
        event_type="llm.end",
        mode="agent.code.normal",
    )
    session_metadata.flush_pending_writes()

    assert _persisted_mode() == ("agent.work.normal", 1)
    assert items[-1]["mode"] == "agent.code.normal"


def test_child_transcript_record_still_ignores_its_subagent_label(mode_session, session_channel, monkeypatch):
    items = _capture_transcript_items(monkeypatch, session_history)
    before = _persisted_mode()

    session_history.append_history_record(
        session_id="one-session",
        request_id="subagent-1",
        channel_id="subagent",
        role="assistant",
        content="child record",
        timestamp=1_700_000_002.0,
        event_type="chat.tracer_agent",
        subagent_id="child-a",
        mode="subagent",
    )
    session_metadata.flush_pending_writes()

    assert _persisted_mode() == before
    assert items[-1]["mode"] == "subagent"


def _legacy_snapshot(mode="team.plan"):
    """Snapshot shape a read-time migration sees: legacy route, no revision."""
    snapshot = session_metadata.get_session_metadata(
        "one-session", cache_bust=True, enable_writeback=False,
    )
    snapshot["mode"] = mode
    snapshot.pop("mode_revision", None)
    return snapshot


def test_single_read_mode_migration_cannot_undo_a_committed_switch(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    stale = _legacy_snapshot()  # read before the switch: legacy "team.plan"
    migrated = dict(stale, mode="team.work.plan")  # what the migration computes

    _commit_and_flush(runtime, session_channel)  # mode.set lands between read and write-back
    assert _persisted_mode() == ("agent.work.normal", 1)

    # Single-read write-back path: no expected_fields, only the revision guard.
    session_metadata._enqueue_write(
        "one-session", migrated, preserve_pin_fields=True,
        merge_fields=frozenset({"mode"}),
    )
    session_metadata.flush_pending_writes()

    assert _persisted_mode() == ("agent.work.normal", 1)


def test_batch_mode_migration_skips_a_route_changed_after_the_read(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    stale = _legacy_snapshot()
    # Equal revision on purpose: only the field-level CAS can reject this write.
    migrated = dict(stale, mode="team.work.plan", mode_revision=1)

    _commit_and_flush(runtime, session_channel)
    assert _persisted_mode() == ("agent.work.normal", 1)

    session_metadata._enqueue_inference_write("one-session", migrated, {"mode"}, stale)
    session_metadata.flush_pending_writes()

    assert _persisted_mode() == ("agent.work.normal", 1)


def _sync_request_mode(channel_id, mode):
    """Write a request's explicit mode the way chat metadata sync does."""
    session_metadata.sync_session_request_metadata(
        session_id="one-session", channel_id=channel_id, mode=mode,
        explicit_mode_provided=True, user_id="user-1",
    )
    session_metadata.flush_pending_writes()


@pytest.mark.parametrize("requested, stored", [
    ("agent.code.normal", "team.code.normal"),
    ("agent.work.normal", "team.code.normal"),
    ("team.work.normal", "team.code.normal"),
    # Plan entry and exit do not go through mode.set, so plan state may drift.
    ("team.code.plan", "team.code.plan"),
])
def test_stale_request_mode_cannot_undo_a_committed_switch(
    mode_session, session_channel, monkeypatch, requested, stored,
):
    """A request that reaches metadata sync without Runtime normalization keeps the committed route."""
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _switch(runtime, session_channel, "team.code.normal", "agent.code.normal")

    _sync_request_mode(session_channel, requested)

    assert _persisted_mode() == (stored, 1)


def test_request_mode_still_sets_a_never_switched_session(mode_session, session_channel):
    """Without a committed mode.set the explicit request mode is stored as on develop."""
    _sync_request_mode(session_channel, "team.code.normal")

    assert _persisted_mode() == ("team.code.normal", None)


def test_team_history_filter_still_reads_the_record_mode():
    relevant = session_history._is_team_relevant
    assert relevant({"event_type": "chat.tool_call", "mode": "team"}) is True
    assert relevant({"event_type": "chat.tool_call", "mode": "team.code.normal"}) is True
    assert relevant({"event_type": "chat.tool_call", "mode": "agent.work.normal"}) is False

@pytest.mark.asyncio
@pytest.mark.parametrize("method,channel_id,params", [
    (ReqMethod.MODE_SET, "process_cli", {"session_id": "one-session", "mode": "team.work.normal"}),
    (ReqMethod.MODE_GET, "process_cli", {"session_id": "one-session"}),
    (ReqMethod.MODE_SET, "feishu", {"session_id": "one-session", "mode": "team.work.normal"}),
    (ReqMethod.MODE_SET, "web", {
        "session_id": "one-session", "mode": "agent.work.normal", "expected_mode": 3,
    }),
    (ReqMethod.MODE_SET, "web", {"session_id": "other-session", "mode": "agent.work.normal"}),
    (ReqMethod.MODE_SET, "web", {"session_id": "one-session"}),
    # A switch must name the mode it expects to replace; a blind overwrite is refused.
    (ReqMethod.MODE_SET, "web", {"session_id": "one-session", "mode": "team.work.normal"}),
    (ReqMethod.MODE_SET, "web", {"session_id": "one-session", "mode": "team.work.normal", "expected_mode": None}),
    (ReqMethod.MODE_SET, "web", {"session_id": "one-session", "mode": "team.work.normal", "expected_mode": " "}),
])
async def test_mode_handlers_reject_foreign_channel_and_malformed_params(
    monkeypatch, method, channel_id, params,
):
    """Every entry guard runs before Runtime work, so a bad caller costs nothing."""
    from jiuwenswarm.server import agent_ws_server

    responses = []

    async def send_wire(_ws, payload):
        responses.append(payload)

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._mode_request_locks = WeakValueDictionary()
    monkeypatch.setattr(agent_ws_server, "send_wire_payload", send_wire)
    monkeypatch.setattr(
        agent_ws_server, "encode_agent_response_for_wire",
        lambda response, response_id=None: response,
    )
    monkeypatch.setattr(
        server, "_execution_runtime",
        lambda: pytest.fail("a rejected request must not start the Runtime"),
    )
    request = AgentRequest(
        request_id="reject-1",
        channel_id=channel_id,
        session_id="one-session",
        user_id="user-1",
        req_method=method,
        params=params,
    )
    handler = server._handle_mode_set if method is ReqMethod.MODE_SET else server._handle_mode_get
    await handler(None, request, asyncio.Lock())

    assert len(responses) == 1
    assert responses[0].ok is False
    assert responses[0].payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_concurrent_conflicting_mode_sets_commit_one_and_refuse_the_other(
    mode_session, session_channel, monkeypatch,
):
    """Two tabs switch one Session at once from the same view: one commits, the stale one conflicts."""
    from jiuwenswarm.server import agent_ws_server

    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    responses = []

    async def send_wire(_ws, payload):
        responses.append(payload)

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._mode_request_locks = WeakValueDictionary()
    monkeypatch.setattr(server, "_execution_runtime", lambda: runtime)
    monkeypatch.setattr(agent_ws_server, "send_wire_payload", send_wire)
    monkeypatch.setattr(
        agent_ws_server, "encode_agent_response_for_wire",
        lambda response, response_id=None: response,
    )

    def request(request_id, target):
        return AgentRequest(
            request_id=request_id,
            channel_id=session_channel,
            session_id="one-session",
            user_id="user-1",
            req_method=ReqMethod.MODE_SET,
            params={"session_id": "one-session", "mode": target, "expected_mode": "agent.code.normal"},
        )

    _, revision_before = _persisted_mode()
    send_lock = asyncio.Lock()
    try:
        await asyncio.wait_for(asyncio.gather(
            server._handle_mode_set(None, request("tab-a", "team.work.normal"), send_lock),
            server._handle_mode_set(None, request("tab-b", "agent.work.normal"), send_lock),
        ), timeout=5)
    finally:
        await runtime.close()

    committed = [response for response in responses if response.ok]
    refused = [response for response in responses if not response.ok]
    assert len(committed) == 1 and len(refused) == 1
    assert refused[0].payload["code"] == "MODE_CONFLICT"
    mode, revision = _persisted_mode()
    assert mode == committed[0].payload["mode"]
    assert session_metadata._mode_revision(revision) == session_metadata._mode_revision(revision_before) + 1


@pytest.mark.parametrize("target", ["team.design", "team", "agent.work", "agent.work.bogus", ""])
def test_mode_set_refuses_a_target_that_is_not_a_canonical_switchable_mode(mode_session, session_channel, target):
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    before = _persisted_mode()
    with pytest.raises(SessionModeSwitchError) as refused:
        _switch(runtime, session_channel, target, "agent.code.normal")
    assert refused.value.code == "BAD_REQUEST"
    assert _persisted_mode() == before


def test_mode_requests_for_an_unknown_session_are_not_found(mode_session, session_channel):
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    with pytest.raises(SessionModeSwitchError) as switch:
        runtime.switch_session_mode(
            session_id="no-such-session", target_mode="team.work.normal", expected_mode="agent.code.normal",
            channel_id=session_channel, user_id="user-1",
        )
    assert switch.value.code == "NOT_FOUND"
    with pytest.raises(SessionModeSwitchError) as read:
        AgentRuntime.get_session_mode(session_id="no-such-session", channel_id=session_channel, user_id="user-1")
    assert read.value.code == "NOT_FOUND"


# --- Only the recorded owner may switch; a blank owner is the anonymous user ------

def _set_stored_owner(owner):
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    stored["user_id"] = owner
    metadata_path.write_text(json.dumps(stored), encoding="utf-8")
    session_metadata.remove_session_metadata_cache("one-session")


def _stored_owner():
    metadata_path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    return json.loads(metadata_path.read_text(encoding="utf-8")).get("user_id")


@pytest.mark.parametrize("stored, caller, visible", [
    ("user-1", "user-1", True),
    ("user-1", "user-2", False),
    ("user-1", "", False),
    ("", "", True),
    (None, "", True),
    ("", "user-1", False),
    (" ", "user-1", False),
])
def test_mode_switch_caller_must_be_the_recorded_owner(session_channel, stored, caller, visible):
    """A blank owner is the anonymous user: only an anonymous caller (the single-user edition) matches it."""
    metadata = {"channel_id": session_channel, "user_id": stored}
    assert session_metadata.mode_switch_session_visible_to(
        metadata, channel_id=session_channel, user_id=caller,
    ) is visible


def test_identified_caller_cannot_switch_or_read_an_ownerless_session(mode_session, session_channel, monkeypatch):
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    _set_stored_owner("")
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    with pytest.raises(SessionModeSwitchError) as switch:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal", user_id="user-1")
    assert switch.value.code == "NOT_FOUND"
    with pytest.raises(SessionModeSwitchError) as read:
        _get_mode(session_channel, user_id="user-1")
    assert read.value.code == "NOT_FOUND"
    assert _persisted_mode()[0] == "agent.code.normal"

    # The single-user edition's anonymous caller still owns its own Sessions.
    switched = _switch(runtime, session_channel, "team.work.normal", "agent.code.normal", user_id="")
    assert switched["mode"] == "team.work.normal"
    assert _get_mode(session_channel, user_id="")["mode"] == "team.work.normal"


def test_a_prompt_from_an_identified_user_does_not_claim_an_ownerless_session(
    mode_session, session_channel, monkeypatch,
):
    """Owners are fixed at creation; a prompt cannot grant what mode.set would have refused."""
    from jiuwenswarm.runtime.request import sync_chat_request_metadata

    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: None)
    _set_stored_owner("")
    prompt = AgentRequest(
        request_id="claim-1", channel_id=session_channel, session_id="one-session", user_id="user-2",
        req_method=ReqMethod.CHAT_SEND, params={"query": "hello"},
    )
    sync_chat_request_metadata(prompt, None, "agent.code.normal", user_id="user-2")
    session_metadata.flush_pending_writes()
    assert _stored_owner() == ""

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    with pytest.raises(SessionModeSwitchError) as switch:
        _switch(runtime, session_channel, "team.work.normal", "agent.code.normal", user_id="user-2")
    assert switch.value.code == "NOT_FOUND"


def test_a_session_created_by_a_request_still_records_its_owner(mode_session, session_channel):
    """The request sync's own creation path keeps recording the creator."""
    from jiuwenswarm.runtime.request import sync_chat_request_metadata

    prompt = AgentRequest(
        request_id="create-1", channel_id=session_channel, session_id="fresh-session", user_id="user-2",
        req_method=ReqMethod.CHAT_SEND, params={"query": "hello"},
    )
    try:
        sync_chat_request_metadata(prompt, None, "agent.code.normal", user_id="user-2")
        session_metadata.flush_pending_writes()
        stored = session_metadata.get_session_metadata("fresh-session", cache_bust=True, enable_writeback=False)
        assert stored["user_id"] == "user-2"
    finally:
        session_metadata.remove_session_metadata_cache("fresh-session")


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [False, True])
async def test_team_plan_mode_commit_requires_current_approval_proof(mode_session, session_channel, monkeypatch, smart):
    from jiuwenswarm.runtime import team_plan_admission

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    original = lifecycle.raw_metadata("one-session")
    target = "team.code.plan"
    clock = iter([None, None, 2])
    monkeypatch.setattr(runtime, "_team_plan_generation", lambda _sid: next(clock))
    lookup = AsyncMock(side_effect=(
        team_plan_admission.TeamPlanAdmissionError("Finish Team Smart approvals before entering Plan.")
        if smart else None
    ))
    monkeypatch.setattr(team_plan_admission, "_check_approval_mode", lookup)
    monkeypatch.setattr(team_plan_admission, "get_existing_team_manager", lambda: None)

    async def prepare():
        return await runtime.prepare_team_plan_switch(
            session_id="one-session", target_mode=target, channel_id=session_channel, user_id="user-1",
        )

    if smart:
        with pytest.raises(SessionModeSwitchError, match="Smart approvals"):
            await prepare()
    else:
        proof = await prepare()
        with pytest.raises(SessionModeSwitchError, match="ownership or mode changed"):
            runtime.switch_session_mode(
                session_id="one-session", target_mode=target, expected_mode=original["mode"],
                channel_id=session_channel, user_id="user-1", recheck_team_plan=proof,
            )
    lookup.assert_awaited_once()
    assert lifecycle.raw_metadata("one-session") == original



@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_team_plan_rechecks_at_actual_non_web_execution_before_writes(
    mode_session, monkeypatch, streaming,
):
    from jiuwenswarm.runtime import team_plan_admission

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    request = AgentRequest(
        request_id="plan-work", channel_id="tui", session_id="one-session",
        req_method=ReqMethod.CHAT_SEND, is_stream=streaming,
        params={"mode": "team.code.plan", "query": "Plan the next change"},
    )
    generation = 1
    original_metadata = lifecycle.raw_metadata("one-session")
    monkeypatch.setattr(runtime, "_team_plan_generation", lambda _sid: generation)
    monkeypatch.setattr(team_plan_admission, "get_existing_team_manager", lambda: None)
    get_manager = AsyncMock(side_effect=AssertionError("Team Plan reached execution"))
    monkeypatch.setattr(runtime, "_get_request_manager", get_manager)

    async def change_generation(*_):
        nonlocal generation
        generation += 1

    monkeypatch.setattr(team_plan_admission, "_check_approval_mode", change_generation)
    if streaming:
        events = [event async for event in runtime._stream_started(
            request, trigger_hook=False, on_control_event=None, background=False,
            on_agent_ready=None, agent_execution=None,
        )]
    else:
        events = await runtime._invoke_started(
            request, trigger_hook=False, on_control_event=None, agent_execution=None,
        )
    assert len(events) == 1 and events[0].event_type == "runtime.error"
    assert "ownership or mode changed" in str(events[0].payload)
    assert generation == 2
    assert lifecycle.raw_metadata("one-session") == original_metadata
    get_manager.assert_not_called()


def test_permission_selection_survives_generic_metadata_writes(mode_session, session_channel):
    sid = "one-session"
    metadata = session_metadata.get_session_metadata(sid, cache_bust=True)
    original = session_metadata.commit_session_permission_selection(sid, "default", None, metadata)
    assert session_metadata.get_session_metadata(sid)["permission_selection"] == original
    switched = session_metadata.commit_session_permission_selection(sid, "full_access", original, metadata)
    session_metadata.patch_session_metadata(sid, {"title": "Later", "permission_selection": original})
    assert session_metadata.get_session_metadata(sid)["permission_selection"] == switched
    with pytest.raises(RuntimeError, match="permission_selection_conflict"):
        session_metadata.commit_session_permission_selection(sid, "default", original, metadata)


@pytest.mark.parametrize("value", [None, {}, {"profile": "unknown", "revision": 0},
    {"profile": "default", "revision": True}, {"profile": "default", "revision": -1},
    {"profile": "default", "revision": 1, "bound_team_name": ""}])
def test_permission_selection_rejects_corruption(value):
    from jiuwenswarm.common.permission_mode import read_permission_selection

    assert read_permission_selection({}) is None
    with pytest.raises((TypeError, ValueError), match="invalid_permission_selection"):
        read_permission_selection({"permission_selection": value})


@pytest.mark.parametrize("change", [{"mode": "team.work.normal"}, {"mode": "agent.work.normal"},
    {"mode": "invalid-route"}, {"mode_revision": 17},
    {"team_name": "other-team"}, {"user_id": "other-owner"}, {"project_id": "other-project"},
    {"project_dir": "other-directory"}, {"work_mode": "work"}])
def test_permission_binding_cas_is_all_or_nothing(mode_session, change):
    sid = "one-session"
    original = lifecycle.raw_metadata(sid)
    selected = session_metadata.commit_session_permission_selection(sid, "automatic", None, original)
    stale = lifecycle.raw_metadata(sid)
    session_metadata._METADATA_QUEUE.join()
    path = session_metadata.get_agent_sessions_dir() / sid / "metadata.json"
    lifecycle.atomic_json(path, {**stale, **change})
    before = lifecycle.raw_metadata(sid)
    with pytest.raises(RuntimeError, match="permission_selection_(route_changed|conflict)"):
        session_metadata.commit_session_permission_selection(
            sid, "default", selected, stale, bound_team_name="original-team",
        )
    assert lifecycle.raw_metadata(sid) == before


@pytest.mark.parametrize("legacy", ["team_name", "mode", "project_id", "mode_race"])
def test_permission_cas_preserves_legacy_raw_fields(mode_session, legacy, monkeypatch):
    sid = "one-session"
    path = session_metadata.get_agent_sessions_dir() / sid / "metadata.json"
    raw = lifecycle.raw_metadata(sid)
    if legacy.startswith("mode"):
        raw["mode"] = "agent"
    else:
        raw.pop(legacy, None)
    raw["project_dir"] = "/legacy-project"
    if legacy != "project_id":
        raw["project_id"] = "legacy-project"
    monkeypatch.setattr(lifecycle, "build_project_lookup", lambda: (
        {"/legacy-project": [("legacy-project", "code")]}, {"legacy-project": "code"},
    ))
    lock, held = lifecycle.resource_lock, []
    def record_lock(kind, identity, **kwargs):
        held.append((kind, identity))
        return lock(kind, identity, **kwargs)
    monkeypatch.setattr(lifecycle, "resource_lock", record_lock)
    path.write_text(json.dumps(raw), encoding="utf-8")
    snapshot = lifecycle.raw_metadata(sid)
    if legacy == "mode_race":
        raw["mode"] = "agent.work.normal"
        path.write_text(json.dumps(raw), encoding="utf-8")
    selection = session_metadata.commit_session_permission_selection(sid, "automatic", None, snapshot)
    assert ("project", lifecycle.project_id_for(raw)) in held
    assert lifecycle.raw_metadata(sid) == {**raw, "permission_selection": selection}


@pytest.mark.parametrize("owner,selected", [("web", False), ("web", True), ("acp", False), ("acp", True)])
def test_exact_grant_reads_host_selection_after_prewarm(mode_session, monkeypatch, owner, selected):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_persist

    rail = build_permission_rail({"permissions": {"enabled": True, "mode": "auto"}},
                                 session_id="one-session", channel_id="web", enable_auto_permission=True)
    raw = lifecycle.raw_metadata("one-session")
    raw["channel_id"] = owner
    if selected:
        raw["permission_selection"] = {"profile": "automatic", "revision": 1}
    lifecycle.atomic_json(session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json", raw)
    persist = Mock(return_value=False)
    monkeypatch.setattr(permissions_persist, "persist_exact_permission_allow_rule", persist)
    rail.base_rail._exact_persist_callback("bash", {"command": "git status"}, ())
    kwargs = persist.call_args.kwargs
    assert ("session_profile" in kwargs) == (owner == "web" and selected)
    if "session_profile" in kwargs:
        assert kwargs["session_profile"] == "automatic"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_profile", ["automatic", "full_access"])
@pytest.mark.parametrize("mode", ["agent.code.normal", "team.code.normal"])
async def test_permission_control_cas_busy_and_scope(mode_session, session_channel, monkeypatch, legacy_profile, mode):
    from types import SimpleNamespace

    from jiuwenswarm import enterprise

    if session_channel != "web":
        pytest.skip("permission controls currently belong to the personal Web channel")
    monkeypatch.setattr(enterprise, "is_enterprise", lambda: False)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    installed = {"profile": legacy_profile, "busy": False, "isolated": False}
    session_metadata.patch_session_metadata("one-session", {"mode": mode})
    manager = SimpleNamespace(get_session_permission_status=lambda *_: installed)
    monkeypatch.setattr(runtime, "_get_request_manager", AsyncMock(return_value=manager))
    request = AgentRequest(
        request_id="selection", session_id="one-session", channel_id="web", user_id="user-1",
        req_method=ReqMethod.SESSION_PERMISSION_GET, params={"session_id": "one-session"},
    )
    initial = await runtime.control_session_permission(request, commit=False)
    assert initial["permission_selection"]["profile"] == legacy_profile
    request.params.update(profile="full_access", revision=initial["permission_selection"]["revision"])
    changed = await runtime.control_session_permission(request, commit=True)
    assert changed["permission_selection"]["profile"] == "full_access"
    assert changed["ready"] and not changed["read_only"]
    with pytest.raises(SessionModeSwitchError) as conflict:
        await runtime.control_session_permission(request, commit=True)
    assert conflict.value.code == "PERMISSION_CONFLICT"
    request.params["revision"] = changed["permission_selection"]["revision"]
    installed["busy"] = True
    with pytest.raises(SessionModeSwitchError) as busy:
        await runtime.control_session_permission(request, commit=True)
    assert busy.value.code == "SESSION_BUSY"
    assert lifecycle.raw_metadata("one-session")["permission_selection"] == changed["permission_selection"]
    if mode == "team.code.normal":
        installed["busy"] = False
        session_metadata.patch_session_metadata("one-session", {"message_count": 1})
        with pytest.raises(SessionModeSwitchError, match="read-only"):
            await runtime.control_session_permission(request, commit=True)
    request.user_id = "someone-else"
    with pytest.raises(SessionModeSwitchError) as foreign:
        await runtime.control_session_permission(request, commit=False)
    assert foreign.value.code == "NOT_FOUND"


@pytest.mark.parametrize("method", [ReqMethod.SESSION_PERMISSION_GET, ReqMethod.SESSION_PERMISSION_SET])
def test_permission_control_front_wire_decode(method):
    from jiuwenswarm.server.front.protocol import (
        payload_to_request,
        unsupported_method_wire,
    )

    assert unsupported_method_wire(method.value, request_id="control", channel_id="web") is None
    request = payload_to_request({
        "request_id": "control", "channel_id": "web", "session_id": "one-session",
        "req_method": method.value, "params": {"session_id": "one-session"},
    })
    assert request.req_method is method


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [False, True])
async def test_permission_control_worker_dispatch_uses_runtime(monkeypatch, commit):
    from types import SimpleNamespace

    from jiuwenswarm.server import agent_ws_server

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._mode_request_locks = WeakValueDictionary()
    runtime = SimpleNamespace(start=AsyncMock(), control_session_permission=AsyncMock(return_value={
        "permission_selection": {"profile": "default", "revision": 2}, "ready": True,
    }))
    monkeypatch.setattr(server, "_execution_runtime", lambda: runtime)
    monkeypatch.setattr(agent_ws_server, "send_wire_payload", AsyncMock())
    method = ReqMethod.SESSION_PERMISSION_SET if commit else ReqMethod.SESSION_PERMISSION_GET
    request = AgentRequest(
        request_id="permission-control", channel_id="web", session_id="one-session", user_id="user-1",
        req_method=method, params={"session_id": "one-session", "profile": "default", "revision": 1},
    )
    await server._handle_session_permission(None, request, asyncio.Lock())
    runtime.control_session_permission.assert_awaited_once_with(request, commit=commit)


@pytest.mark.asyncio
async def test_unbound_team_permission_get_reports_assembly_pending(mode_session, session_channel, monkeypatch):
    from jiuwenswarm import enterprise

    if session_channel != "web":
        pytest.skip("personal Web permission control")
    monkeypatch.setattr(enterprise, "is_enterprise", lambda: False)
    session_metadata.patch_session_metadata("one-session", {"mode": "team.work.normal", "message_count": 1})
    metadata = session_metadata.get_session_metadata("one-session", cache_bust=True, enable_writeback=False)
    selected = session_metadata.commit_session_permission_selection("one-session", "automatic", None, metadata)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    result = await runtime.control_session_permission(AgentRequest(
        request_id="pending", channel_id="web", session_id="one-session", user_id="user-1",
        req_method=ReqMethod.SESSION_PERMISSION_GET, params={"session_id": "one-session"},
    ), commit=False)
    assert result["permission_selection"] == selected
    assert not result["ready"] and result["reason"] == "team_not_bound"


# --- prompt.route: packages keep, switch or deny a Web prompt's route -----------------


def _prompt(mode, *, request_id="prompt-1", channel_id="web", **params):
    """A Web chat.send for the fixture Session."""
    return AgentRequest(
        request_id=request_id, channel_id=channel_id, session_id="one-session", user_id="user-1",
        req_method=ReqMethod.CHAT_SEND,
        params={"session_id": "one-session", "content": "hi", "mode": mode, **params},
    )


def _record_mode_changes(monkeypatch):
    changes = []
    monkeypatch.setattr(session_history, "append_session_mode_changed", lambda **item: changes.append(item))
    return changes


def _isolate_history(monkeypatch):
    """Point history reads at the fixture's sessions folder and return it."""
    sessions = session_metadata.get_agent_sessions_dir()
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: sessions)
    return sessions


def _store_metadata(fields):
    path = session_metadata.get_agent_sessions_dir() / "one-session" / "metadata.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.update(fields)
    path.write_text(json.dumps(stored), encoding="utf-8")


def _route_facts(request, runtime=None, *, expert_chat=False):
    from jiuwenswarm.server.runtime.session import prompt_route

    runtime = runtime or AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    return prompt_route.build_prompt_route_input(request, runtime, expert_chat=expert_chat)


@pytest.mark.parametrize("changes, applicable", [
    ({}, True),
    ({"params": {"query": "from the gateway", "content": ""}}, True),
    ({"channel_id": "tui"}, False),
    ({"req_method": ReqMethod.CHAT_RESUME}, False),
    ({"session_id": ""}, False),
    ({"params": {"is_supplement": True}}, False),
    ({"params": {"attach_only": True}}, False),
    ({"params": {"type": "group_chat"}}, False),
    ({"params": {"group_id": "group-1"}}, False),
    ({"params": {"input_mode": "steer"}}, False),
    ({"params": {"input_mode": "follow_up"}}, False),
    ({"params": {"input_mode": "steer", "runtime_mode": "follow_up"}}, False),
    ({"params": {"mode": "auto_harness"}}, False),
    ({"params": {"source": "proactive_recommendation"}}, False),
    ({"params": {"log_as_user": False}}, False),
    ({"params": {"attach_goal": True}}, False),
    ({"params": {"content": ""}}, False),  # media only
    ({"params": {"content": "   "}}, False),
    ({"params": {"content": {"type": "a2ui_event"}}}, False),
    # A scheduled task's run carries the scheduler's marker; nobody typed it.
    ({"params": {"cron": {"job_id": "daily", "run_id": "run-1"}}}, False),
    ({"metadata": {"cron": {"job_id": "daily", "run_id": "run-1"}}}, False),
    ({"params": {"cron_id": "daily"}}, True),  # a user's own prompt in that conversation
    ({"params": {"automation": {"kind": "heartbeat"}}}, False),
    ({"metadata": {SESSION_MESSAGE_INTERNAL_KEY: {"message_id": "m-1"}}}, False),
])
def test_prompt_route_fires_only_for_web_user_prompts(changes, applicable):
    from jiuwenswarm.server.runtime.session.prompt_route import is_prompt_route_applicable

    request = _prompt("agent.code.normal")
    request.params.update(changes.get("params", {}))
    request = replace(request, **{key: value for key, value in changes.items() if key != "params"})

    assert is_prompt_route_applicable(request) is applicable


def test_prompt_route_facts_mark_the_first_prompt(mode_session, session_channel, monkeypatch):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteInput

    sessions = _isolate_history(monkeypatch)
    prompt = _prompt("agent.work.plan", channel_id=session_channel, query="Plan the release")

    assert _route_facts(prompt) == PromptRouteInput(
        query="Plan the release", requested_mode="agent.work.plan", stored_mode="agent.code.normal",
        blocker="", first_prompt=True,
    )
    (sessions / "one-session" / "history.jsonl").write_text('{"role": "user"}\n', encoding="utf-8")
    assert _route_facts(prompt).first_prompt is False


@pytest.mark.parametrize("stored_fields, params, expert_chat, blocker", [
    ({"agent_group_name": "research-experts"}, {}, False, "agent_group"),
    ({"team_group_identity": {"name": "research-experts"}}, {}, False, "agent_group"),
    ({"session_runtime_binding": {"agent": "claude"}}, {}, False, "external_agent"),
    ({"cron_id": "daily-report"}, {}, False, "scheduled_task"),
    ({"execution_profile": "app_role", "role_instructions": "You are the village chief."}, {}, False, "app_role"),
    ({}, {"agent_group_name": "research-experts"}, False, "agent_group"),
    ({}, {"agent_template_name": "reviewer"}, False, "agent_template"),
    ({}, {"agent_template_name": " "}, False, ""),
    ({}, {}, True, "expert_chat"),
])
def test_prompt_route_names_what_keeps_a_prompt_from_switching(
    mode_session, session_channel, stored_fields, params, expert_chat, blocker,
):
    _store_metadata(stored_fields)
    prompt = _prompt("agent.code.normal", channel_id=session_channel, **params)

    assert _route_facts(prompt, expert_chat=expert_chat).blocker == blocker


@pytest.mark.parametrize("stored, requested, content, blocker", [
    ("agent.code.normal", "team.code.normal", "@coder fix the failing test", "expert_chat"),
    ("team.code.normal", "agent.code.normal", "$coder fix the failing test", "expert_chat"),
    ("team.code.normal", "team.code.normal", "@all report your status", "expert_chat"),
    ("team.code.normal", "team.code.normal", "fix the failing test", ""),
    ("agent.code.normal", "agent.code.normal", "@coder fix the failing test", ""),
])
def test_a_team_prompt_that_names_members_keeps_its_mode(
    mode_session, session_channel, monkeypatch, stored, requested, content, blocker,
):
    """Team delivers @member, $member and @all text to those members, not to the Team as a whole."""
    _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    if stored != "agent.code.normal":
        _switch(runtime, session_channel, stored, "agent.code.normal")
    prompt = _prompt(requested, channel_id=session_channel, content=content)

    assert _route_facts(prompt, runtime).blocker == blocker


def test_prompt_route_counts_other_work_but_not_the_prompt(mode_session, session_channel, monkeypatch):
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    runtime.begin_chat_request("one-session", prompt.request_id)
    assert _route_facts(prompt, runtime).blocker == ""

    runtime.begin_chat_request("one-session", "earlier-request")
    assert _route_facts(prompt, runtime).blocker == "busy"

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert _route_facts(prompt, runtime).blocker == "enterprise"


@pytest.mark.parametrize("mode, stored_mode, user_id", [
    ("ptc.code.normal", None, "user-1"),
    ("minimal", None, "user-1"),
    ("team.design", None, "user-1"),
    ("agent.code.normal", "ptc.code.normal", "user-1"),
    ("agent.code.normal", "unknown", "user-1"),
    ("agent.code.normal", None, "user-2"),
])
def test_prompt_route_skips_modes_and_sessions_it_cannot_route(
    mode_session, session_channel, mode, stored_mode, user_id,
):
    if stored_mode is not None:
        _store_metadata({"mode": stored_mode})
    prompt = replace(_prompt(mode, channel_id=session_channel), user_id=user_id)

    assert _route_facts(prompt) is None


@pytest.mark.parametrize("route, requested, stored, target", [
    ("team", "agent.code.normal", "agent.code.normal", "team.code.normal"),
    ("team", "agent.work.plan", "agent.code.normal", "team.code.plan"),
    ("agent", "team.code.normal", "team.work.normal", "agent.work.normal"),
    ("agent", "agent.code.plan", "agent.code.normal", None),
])
def test_prompt_route_target_keeps_the_environment_and_takes_plan_state(route, requested, stored, target):
    from jiuwenswarm.server.runtime.session.prompt_route import prompt_route_target

    assert prompt_route_target(route, requested, stored) == target


async def _route_worker(monkeypatch, runtime, decide, *, wire=False):
    """A worker whose prompt.route bus holds one USER handler; returns (server, seen facts, responses).

    With ``wire`` the real response encoding and socket sending stay in place.
    """
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel

    from jiuwenswarm.extensions_v2.event_types.prompt_route import PROMPT_ROUTE_EVENT, register_prompt_route_events
    from jiuwenswarm.server import agent_ws_server
    from jiuwenswarm.server.runtime.session import prompt_route

    bus = ExtensionEventBus()
    register_prompt_route_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    seen = []

    async def handler(event, ops, next_handler):
        seen.append((event.event_input, dict(ops.session_context.metadata)))
        return await decide(event, next_handler)

    bus.register_event_handler(PROMPT_ROUTE_EVENT, handler, {}, HandlerLevel.USER)
    monkeypatch.setattr(prompt_route, "_get_extension_bus", lambda: bus)
    responses = []

    async def send_wire(_ws, payload):
        responses.append(payload)

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._mode_request_locks = WeakValueDictionary()
    server._session_stream_tasks = {}
    server.send_push = AsyncMock(return_value=True)
    monkeypatch.setattr(server, "_execution_runtime", lambda: runtime)
    if not wire:
        monkeypatch.setattr(agent_ws_server, "send_wire_payload", send_wire)
        monkeypatch.setattr(
            agent_ws_server, "encode_agent_response_for_wire", lambda response, response_id=None: response,
        )
    return server, seen, responses


def _decide(result):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteResult

    async def decide(_event, _next_handler):
        return PromptRouteResult(**result)

    return decide


async def _route(server, runtime, prompt):
    runtime.begin_chat_request("one-session", prompt.request_id)
    try:
        return await server._route_chat_prompt(None, prompt, asyncio.Lock())
    finally:
        runtime.end_chat_request("one-session", prompt.request_id)


@pytest.mark.asyncio
async def test_a_switch_commits_before_the_prompt_runs_and_tells_the_page(mode_session, session_channel, monkeypatch):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteInput

    _isolate_history(monkeypatch)
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "team"}),
    )
    prompt = _prompt("agent.code.normal", channel_id=session_channel, ui_language="en")
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    assert seen == [(
        PromptRouteInput(query="hi", requested_mode="agent.code.normal", stored_mode="agent.code.normal",
                         blocker="", first_prompt=True),
        {"request_id": "prompt-1", "channel_id": session_channel, "ui_language": "en"},
    )]
    assert prompt.params["mode"] == "team.code.normal"
    assert _persisted_mode() == ("team.code.normal", 1)
    assert [(item["previous_mode"], item["mode"]) for item in changes] == [("agent.code.normal", "team.code.normal")]
    server.send_push.assert_awaited_once_with({
        "channel_id": session_channel,
        "session_id": "one-session",
        "payload": {"event_type": "session.updated", "session_id": "one-session", "mode": "team.code.normal"},
    })
    assert responses == []


@pytest.mark.asyncio
async def test_a_deny_answers_the_prompt_and_changes_nothing(mode_session, session_channel, monkeypatch):
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, _seen, responses = await _route_worker(monkeypatch, runtime, _decide({
        "decision": "deny", "code": "MODE_ROUTER_ERROR", "message": "The router failed.",
    }))
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is True
    finally:
        await runtime.close()

    assert len(responses) == 1
    assert (responses[0].ok, responses[0].request_id) == (False, "prompt-1")
    assert responses[0].payload == {"code": "MODE_ROUTER_ERROR", "error": "The router failed."}
    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode() == ("agent.code.normal", None) and changes == []
    server.send_push.assert_not_awaited()


async def _keep_by_next(event, next_handler):
    return await next_handler(event)


async def _raise(_event, _next_handler):
    raise RuntimeError("router down")


def _invalid(_event, _next_handler):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteResult

    async def invalid():
        return PromptRouteResult(decision="keep", route="team")

    return invalid()


async def _too_slow(_event, _next_handler):
    await asyncio.sleep(10)


async def _ignores_the_deadline(_event, _next_handler):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteResult

    try:
        await asyncio.sleep(10)
    except asyncio.CancelledError:
        await asyncio.sleep(0.05)  # keeps going after the host stopped waiting
    return PromptRouteResult(decision="switch", route="team")


@pytest.mark.asyncio
@pytest.mark.parametrize("decide", [
    _keep_by_next, _decide({"decision": "keep"}), _raise, _invalid, _too_slow, _ignores_the_deadline,
])
async def test_keep_timeouts_and_broken_handlers_leave_the_prompt_alone(
    mode_session, session_channel, monkeypatch, decide,
):
    from jiuwenswarm.server.runtime.session import prompt_route

    monkeypatch.setattr(prompt_route, "PROMPT_ROUTE_TIMEOUT_SECONDS", 0.05)
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, responses = await _route_worker(monkeypatch, runtime, decide)
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
        await asyncio.sleep(0.2)  # a late result must not commit anything either
    finally:
        await runtime.close()

    assert len(seen) == 1
    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode() == ("agent.code.normal", None) and changes == []
    assert responses == []
    server.send_push.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_bus_or_unreadable_facts_keep_the_prompt(mode_session, session_channel, monkeypatch):
    from jiuwenswarm.server.runtime.session import prompt_route

    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "team"}),
    )
    prompt = _prompt("agent.code.normal", channel_id=session_channel)

    def unreadable(*_args, **_kwargs):
        raise OSError("metadata unreadable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(prompt_route, "get_session_metadata", unreadable)
            assert await _route(server, runtime, prompt) is False
        monkeypatch.setattr(prompt_route, "_get_extension_bus", lambda: None)
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    assert seen == [] and changes == []
    assert _persisted_mode() == ("agent.code.normal", None)


@pytest.mark.asyncio
async def test_a_switch_is_ignored_while_other_work_runs(mode_session, session_channel, monkeypatch):
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "team"}),
    )
    runtime.begin_chat_request("one-session", "earlier-request")
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    assert seen[0][0].blocker == "busy"
    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode() == ("agent.code.normal", None) and changes == []
    server.send_push.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [False, True])
async def test_a_switch_into_team_plan_gets_its_proof_with_the_prompt_pending(
    mode_session, session_channel, monkeypatch, smart,
):
    """The Team Plan proof ignores the prompt's own entry; a refused proof keeps the prompt's mode."""
    from jiuwenswarm.runtime import team_plan_admission

    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    monkeypatch.setattr(runtime, "_team_plan_generation", lambda _sid: 1)
    lookup = AsyncMock(side_effect=(
        team_plan_admission.TeamPlanAdmissionError("Finish Team Smart approvals before entering Plan.")
        if smart else None
    ))
    monkeypatch.setattr(team_plan_admission, "_check_approval_mode", lookup)
    monkeypatch.setattr(team_plan_admission, "get_existing_team_manager", lambda: None)
    server, _seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "team"}),
    )
    prompt = _prompt("agent.code.plan", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    lookup.assert_awaited_once()
    if smart:
        assert prompt.params["mode"] == "agent.code.plan"
        assert _persisted_mode() == ("agent.code.normal", None) and changes == []
        server.send_push.assert_not_awaited()
    else:
        assert prompt.params["mode"] == "team.code.plan"
        assert _persisted_mode() == ("team.code.plan", 1)
        assert [(item["previous_mode"], item["mode"]) for item in changes] == [("agent.code.normal", "team.code.plan")]
        server.send_push.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_switch_passes_a_parked_team_stream(mode_session, session_channel, monkeypatch):
    """A Team request parked on a released round plus the prompt itself is not busy."""
    from jiuwenswarm.agents.harness.team import team_manager

    _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    manager = team_manager.TeamManager()
    monkeypatch.setattr(team_manager, "_team_manager", manager)
    stream = asyncio.get_running_loop().create_future()
    manager._stream_tasks["one-session"] = stream
    runtime.begin_chat_request("one-session", "turn")
    manager.begin_round("one-session", "turn")
    assert await manager.release_round("one-session", "turn")
    server, seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "agent"}),
    )
    prompt = _prompt("team.work.normal", channel_id=session_channel)
    runtime.begin_chat_request("one-session", prompt.request_id)
    try:
        # mode.set from the page would count the prompt as a mixed, unparked request.
        with pytest.raises(SessionModeSwitchError) as busy:
            _switch(runtime, session_channel, "agent.work.normal", "team.work.normal")
        assert busy.value.code == "SESSION_BUSY"
        assert await server._route_chat_prompt(None, prompt, asyncio.Lock()) is False
    finally:
        stream.cancel()
        await runtime.close()

    assert seen[0][0].blocker == ""
    assert prompt.params["mode"] == "agent.work.normal"
    assert _persisted_mode()[0] == "agent.work.normal"
    # The Gateway took the prompt as a Team chat.send; its run owes the Team round end.
    assert server._prompt_route_round_end_ids() == {prompt.request_id}


_TO_AGENT = {"decision": "switch", "route": "agent"}
_TO_TEAM = {"decision": "switch", "route": "team"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "requested", "result", "busy", "mode"),
    [
        # Only this prompt ends in a single-agent mode after the Gateway took it as a Team chat.send.
        ("team.work.normal", "team.work.normal", _TO_AGENT, False, "agent.work.normal"),
        ("team.work.normal", "team.work.normal", _TO_AGENT, True, "team.work.normal"),
        ("team.work.normal", "team.work.normal", _TO_TEAM, False, "team.work.normal"),
        ("team.work.normal", "team.work.normal", {"decision": "keep"}, False, "team.work.normal"),
        ("team.work.normal", "team.work.normal",
         {"decision": "deny", "code": "MODE_ROUTER_ERROR", "message": "The router failed."}, False,
         "team.work.normal"),
        ("agent.code.normal", "agent.code.normal", _TO_TEAM, False, "team.code.normal"),
        # A page that still shows Team on an Agent Session: the switch lands in Team again.
        ("agent.code.normal", "team.work.normal", _TO_TEAM, False, "team.code.normal"),
    ],
)
async def test_only_a_team_prompt_moved_out_of_team_owes_the_round_end(
    mode_session, session_channel, monkeypatch, stored, requested, result, busy, mode,
):
    _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    if stored != "agent.code.normal":
        _switch(runtime, session_channel, stored, "agent.code.normal")
    server, _seen, _responses = await _route_worker(monkeypatch, runtime, _decide(result))
    if busy:
        runtime.begin_chat_request("one-session", "earlier-request")
    prompt = _prompt(requested, channel_id=session_channel)
    try:
        await _route(server, runtime, prompt)
    finally:
        await runtime.close()

    assert prompt.params["mode"] == mode
    owed = {prompt.request_id} if mode == "agent.work.normal" else set()
    assert server._prompt_route_round_end_ids() == owed


def _event(request_id="prompt-1", **fields):
    from jiuwenswarm.runtime.events import RuntimeEvent

    return RuntimeEvent(request_id=request_id, channel_id="web", session_id="one-session", **fields)


_TEAM_ROUND_END = {
    "event_type": "chat.processing_status", "session_id": "one-session", "is_processing": False, "is_complete": True,
}


async def _events(*events, closed=None):
    try:
        for event in events:
            yield event
    finally:
        if closed is not None:
            closed.append(True)


@pytest.mark.asyncio
async def test_a_switched_stream_ends_the_team_round_once_before_it_completes():
    from jiuwenswarm.server.worker.execution_requests import _end_prompt_route_round

    prompt = _prompt("agent.work.normal")
    delta = _event(payload={"event_type": "chat.delta", "content": "a"})
    final = _event(payload={"event_type": "chat.final", "content": "answer"})
    marker = _event(payload={"is_complete": True}, is_complete=True)

    async def payloads(*events):
        return [
            (event.payload, event.is_complete)
            async for event in _end_prompt_route_round(_events(*events), prompt)
        ]

    assert await payloads(delta, final, marker) == [
        (delta.payload, False), (final.payload, False), (_TEAM_ROUND_END, False), (marker.payload, True),
    ]
    # A failure that completes the stream gets the round end before it, too.
    failure = _event(payload={"event_type": "chat.error", "error": "boom"}, is_complete=True, ok=False)
    assert [payload for payload, _ in await payloads(delta, failure)] == [
        delta.payload, _TEAM_ROUND_END, failure.payload,
    ]
    # A stream that ends the round itself gets no second end.
    own_end = _event(payload=dict(_TEAM_ROUND_END))
    assert await payloads(final, own_end, marker) == [
        (final.payload, False), (_TEAM_ROUND_END, False), (marker.payload, True),
    ]
    # A stream that stops without completing still ends the round.
    assert [payload for payload, _ in await payloads(delta)] == [delta.payload, _TEAM_ROUND_END]


@pytest.mark.asyncio
async def test_closing_a_switched_stream_closes_the_runtime_stream():
    from jiuwenswarm.server.worker.execution_requests import _end_prompt_route_round

    closed = []
    stream = _end_prompt_route_round(
        _events(_event(payload={"event_type": "chat.delta"}), _event(payload={"event_type": "chat.final"}),
                closed=closed),
        _prompt("agent.work.normal"),
    )
    assert (await anext(stream)).payload == {"event_type": "chat.delta"}
    await stream.aclose()
    assert closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("owed", [True, False])
async def test_the_stream_sends_the_owed_round_end_before_its_end_marker(monkeypatch, owed):
    from jiuwenswarm.server import agent_ws_server
    from jiuwenswarm.server.worker import execution_requests

    prompt = replace(_prompt("agent.work.normal"), is_stream=True)
    final = _event(payload={"event_type": "chat.final", "content": "answer"})
    marker = _event(payload={"is_complete": True}, is_complete=True)

    class _Runtime:
        def stream(self, request, **_kwargs):
            return _events(final, marker)

    sent = []

    async def send(_ws, event, _lock, *, streaming, sequence):
        sent.append((sequence, event.payload, event.is_complete))
        return True

    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._session_message_service = None
    server._session_stream_tasks = {}
    server._execution_runtime = lambda: _Runtime()
    server._send_runtime_event = send
    monkeypatch.setattr(execution_requests, "enqueue_history_request_completion", lambda *a, **k: None)
    if owed:
        server._prompt_route_round_end_ids().add(prompt.request_id)

    await server._handle_stream_impl(object(), prompt, asyncio.Lock())

    expected = [(0, final.payload, False), (1, _TEAM_ROUND_END, False), (2, marker.payload, True)]
    if not owed:
        expected = [(0, final.payload, False), (1, marker.payload, True)]
    assert sent == expected


@pytest.mark.asyncio
async def test_dispatch_forgets_the_owed_round_end_when_the_prompt_ends(
    mode_session, session_channel, monkeypatch,
):
    """Through the full dispatch: the stream sees the mark, and nothing is left after the request."""
    _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    _switch(runtime, session_channel, "team.work.normal", "agent.code.normal")
    server, _seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "agent"}), wire=True,
    )
    server._session_message_service = None
    server._session_stream_tasks = {}
    server._trigger_before_chat_request_hook = AsyncMock()
    server._ensure_auto_team_binding_for_chat = AsyncMock()
    marks = []

    async def handle_stream(_ws, request, _lock):
        marks.append((request.params["mode"], set(server._prompt_route_round_end_ids())))

    server._handle_stream = handle_stream
    prompt = replace(
        _prompt("team.work.normal", channel_id=session_channel), metadata={"ws_id": "ws-1"}, is_stream=True,
    )
    try:
        await server.dispatch_parsed_request(_Socket(), prompt, asyncio.Lock())
    finally:
        await runtime.close()

    assert marks == [("agent.work.normal", {prompt.request_id})]
    assert server._prompt_route_round_end_ids() == set()


def _result(**fields):
    from jiuwenswarm.extensions_v2.event_types.prompt_route import PromptRouteResult

    return PromptRouteResult(**fields)


@pytest.mark.asyncio
async def test_a_switch_is_refused_when_work_starts_during_the_event(mode_session, session_channel, monkeypatch):
    """The commit checks the Session again; only the prompt's own pending entry is ignored."""
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    async def decide(_event, _next_handler):
        runtime.begin_chat_request("one-session", "other-request")
        return _result(decision="switch", route="team")

    server, seen, _responses = await _route_worker(monkeypatch, runtime, decide)
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    assert seen[0][0].blocker == ""
    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode() == ("agent.code.normal", None) and changes == []
    server.send_push.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_switch_is_refused_when_the_mode_changes_during_the_event(mode_session, session_channel, monkeypatch):
    """Another writer that does not see the prompt changes the mode first: the switch must not overwrite it."""
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    other = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())

    async def decide(_event, _next_handler):
        _switch(other, session_channel, "agent.work.normal", "agent.code.normal")
        return _result(decision="switch", route="team")

    server, _seen, _responses = await _route_worker(monkeypatch, runtime, decide)
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()
        await other.close()

    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode()[0] == "agent.work.normal"
    assert [(item["previous_mode"], item["mode"]) for item in changes] == [("agent.code.normal", "agent.work.normal")]
    server.send_push.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("params, expert_chat", [
    ({"agent_template_name": "reviewer"}, False),
    ({"agent_group_name": "research-experts"}, False),
    ({}, True),
])
async def test_a_switch_is_ignored_for_a_prompt_that_binds_its_own_agents(
    mode_session, session_channel, monkeypatch, params, expert_chat,
):
    changes = _record_mode_changes(monkeypatch)
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, _responses = await _route_worker(
        monkeypatch, runtime, _decide({"decision": "switch", "route": "team"}),
    )
    monkeypatch.setattr(server, "_is_targeted_expert_chat", lambda _request: expert_chat)
    prompt = _prompt("agent.code.normal", channel_id=session_channel, **params)
    try:
        assert await _route(server, runtime, prompt) is False
    finally:
        await runtime.close()

    assert seen[0][0].blocker in {"agent_template", "agent_group", "expert_chat"}
    assert prompt.params["mode"] == "agent.code.normal"
    assert _persisted_mode() == ("agent.code.normal", None) and changes == []
    server.send_push.assert_not_awaited()


def _cancellable(entered, cancelled):
    async def decide(_event, _next_handler):
        entered.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    return decide


@pytest.mark.asyncio
async def test_the_host_cancels_a_handler_it_stopped_waiting_for(mode_session, session_channel, monkeypatch):
    from jiuwenswarm.server.runtime.session import prompt_route

    monkeypatch.setattr(prompt_route, "PROMPT_ROUTE_TIMEOUT_SECONDS", 0.05)
    entered, cancelled = asyncio.Event(), asyncio.Event()
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, _seen, _responses = await _route_worker(monkeypatch, runtime, _cancellable(entered, cancelled))
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    try:
        assert await _route(server, runtime, prompt) is False
        await asyncio.wait_for(cancelled.wait(), 1)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_a_cancelled_prompt_cancels_its_handler(mode_session, session_channel, monkeypatch):
    entered, cancelled = asyncio.Event(), asyncio.Event()
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, _seen, _responses = await _route_worker(monkeypatch, runtime, _cancellable(entered, cancelled))
    prompt = _prompt("agent.code.normal", channel_id=session_channel)
    routing = asyncio.create_task(_route(server, runtime, prompt))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        routing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await routing
        await asyncio.wait_for(cancelled.wait(), 1)
    finally:
        await runtime.close()

    assert server._session_stream_tasks == {} and server._routing_prompts() == {}


def _dispatching_worker(server):
    """Let full dispatches reach the stream handler; returns the request ids that ran."""
    server._session_message_service = None
    server._trigger_before_chat_request_hook = AsyncMock()
    server._ensure_auto_team_binding_for_chat = AsyncMock()
    server._handle_cancel = AsyncMock(return_value=None)
    ran = []

    async def handle_stream(_ws, request, _lock):
        ran.append(request.request_id)

    server._handle_stream = handle_stream
    return ran


def _web(request, **params):
    request.params.update(params)
    return replace(request, metadata={"ws_id": "ws-1"}, is_stream=True)


@pytest.mark.asyncio
async def test_stop_during_the_prompt_route_wait_ends_the_prompt(mode_session, session_channel, monkeypatch):
    """The page's Stop is a Session-wide cancel; the prompt has no execution yet and must not run later."""
    entered, cancelled = asyncio.Event(), asyncio.Event()
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, _seen, _responses = await _route_worker(
        monkeypatch, runtime, _cancellable(entered, cancelled), wire=True,
    )
    ran = _dispatching_worker(server)
    prompt = _web(_prompt("agent.code.normal", channel_id=session_channel))
    stop = AgentRequest(
        request_id="stop-1", channel_id=session_channel, session_id="one-session", user_id="user-1",
        req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel", "session_id": "one-session"},
        metadata={"ws_id": "ws-1"},
    )
    routing = asyncio.create_task(server.dispatch_parsed_request(_Socket(), prompt, asyncio.Lock()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await server.dispatch_parsed_request(_Socket(), stop, asyncio.Lock())
        # The Stop itself ends the prompt; asyncio.wait does not cancel it on timeout.
        done, _pending = await asyncio.wait({routing}, timeout=1)
        assert routing in done and cancelled.is_set()
    finally:
        routing.cancel()
        await runtime.close()

    assert ran == []
    assert server._session_stream_tasks == {} and server._routing_prompts() == {}
    assert "one-session" not in runtime._pending_chat_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("targeted", [False, True])
async def test_untargeted_steer_waits_for_the_prompt_route_decision(
    mode_session, session_channel, monkeypatch, targeted,
):
    """Steer input sent before the routed prompt runs joins it instead of starting a turn of its own."""
    _record_mode_changes(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()

    async def decide(_event, _next_handler):
        entered.set()
        await release.wait()
        return _result(decision="switch", route="team")

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, _seen, _responses = await _route_worker(monkeypatch, runtime, decide, wire=True)
    ran = _dispatching_worker(server)
    prompt = _web(_prompt("agent.code.normal", channel_id=session_channel))
    steer = _web(
        _prompt("agent.code.normal", request_id="steer-1", channel_id=session_channel, content="also this"),
        input_mode="steer", **({"expected_execution_id": "exec-1"} if targeted else {}),
    )
    routing = asyncio.create_task(server.dispatch_parsed_request(_Socket(), prompt, asyncio.Lock()))
    steering = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        steering = asyncio.create_task(server.dispatch_parsed_request(_Socket(), steer, asyncio.Lock()))
        await asyncio.sleep(0.05)
        assert ran == (["steer-1"] if targeted else [])
        release.set()
        await asyncio.wait_for(asyncio.gather(routing, steering), 2)
    finally:
        release.set()
        for task in (routing, steering):
            if task is not None:
                task.cancel()
        await runtime.close()

    assert ran == (["steer-1", "prompt-1"] if targeted else ["prompt-1", "steer-1"])
    if not targeted:
        # A held steer is not pending work yet, so the routed switch was not refused as busy.
        assert prompt.params["mode"] == "team.code.normal"


@pytest.mark.asyncio
@pytest.mark.parametrize("attach_first", [False, True])
async def test_first_prompt_can_route_while_the_page_attaches(mode_session, session_channel, monkeypatch, attach_first):
    _isolate_history(monkeypatch)
    _store_metadata({"mode": "team.code.normal"})
    changes = _record_mode_changes(monkeypatch)
    attached, release_attach = asyncio.Event(), asyncio.Event()
    routing, release_route = asyncio.Event(), asyncio.Event()
    if attach_first:
        release_route.set()

    async def decide(event, _next_handler):
        routing.set()
        await release_route.wait()
        assert event.event_input.first_prompt
        return _result(decision="switch", route="agent")

    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, _responses = await _route_worker(monkeypatch, runtime, decide, wire=True)
    _dispatching_worker(server)
    modes = []

    async def handle_stream(_ws, request, _lock):
        if request.request_id == "page-attach":
            attached.set()
            await release_attach.wait()
        else:
            modes.append(request.params["mode"])

    server._handle_stream = handle_stream
    attach = _web(_prompt(
        "team.code.normal", request_id="page-attach", channel_id=session_channel, content="", attach_only=True,
    ))
    prompt = _web(_prompt("team.code.normal", channel_id=session_channel, content="1+1"))
    socket, lock = _Socket(), asyncio.Lock()
    tasks = []
    try:
        if not attach_first:
            tasks.append(asyncio.create_task(server.dispatch_parsed_request(socket, prompt, lock)))
            await asyncio.wait_for(routing.wait(), 2)
        tasks.append(asyncio.create_task(server.dispatch_parsed_request(socket, attach, lock)))
        await asyncio.wait_for(attached.wait(), 2)
        if attach_first:
            tasks.append(asyncio.create_task(server.dispatch_parsed_request(socket, prompt, lock)))
        release_route.set()
        await asyncio.wait_for(tasks[-1 if attach_first else 0], 2)
        assert modes == ["agent.code.normal"]
        assert seen[0][0].blocker == ""
        assert len(seen) == len(changes) == 1
        assert server.send_push.await_args.args[0]["payload"]["mode"] == "agent.code.normal"
    finally:
        release_attach.set()
        release_route.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runtime.close()


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, data) -> None:
        self.sent.append(json.loads(data))


@pytest.mark.asyncio
async def test_a_denied_prompt_ends_its_request_without_running(mode_session, session_channel, monkeypatch):
    """Through the full dispatch: one refusal frame, and the prompt's pending entry is released."""
    runtime = AgentRuntime(agent_manager=AsyncMock(), initializer=AsyncMock())
    server, seen, _responses = await _route_worker(monkeypatch, runtime, _decide({
        "decision": "deny", "code": "MODE_ROUTER_ERROR", "message": "The router failed.",
    }), wire=True)
    server._session_message_service = None
    server._session_stream_tasks = {}
    server._trigger_before_chat_request_hook = AsyncMock()
    server._handle_stream = AsyncMock()  # how a prompt runs
    server._handle_unary = AsyncMock()
    socket = _Socket()
    prompt = replace(_prompt("agent.code.normal", channel_id=session_channel), metadata={"ws_id": "ws-1"})
    try:
        await server.dispatch_parsed_request(socket, prompt, asyncio.Lock())
    finally:
        await runtime.close()

    assert len(seen) == 1 and len(socket.sent) == 1
    refusal = socket.sent[0]
    assert (refusal["status"], refusal["body"]["details"]["code"]) == ("failed", "MODE_ROUTER_ERROR")
    assert refusal["body"]["message"] == "The router failed."
    assert "one-session" not in runtime._pending_chat_requests
    server._handle_stream.assert_not_awaited()  # the prompt never ran
    server._handle_unary.assert_not_awaited()
