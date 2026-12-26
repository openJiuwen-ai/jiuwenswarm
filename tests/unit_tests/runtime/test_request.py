# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""sync_chat_request_metadata 的 attach-only 订阅守护测试.

attach-only ``chat.send`` 是被动事件订阅（Web 端进入 Team 会话时挂接
persistent waiter），不是真实用户输入：它不得刷新会话 metadata 的
``last_message_at``（侧边栏排序时间）与 ``last_user_message_at``，
否则仅仅打开或刷新页面就会把旧会话置顶。
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.request import sync_chat_request_metadata


@pytest.mark.parametrize("project_id, expected_dir", [("default_code", None), ("proj_bound", "/bound")])
@pytest.mark.parametrize("sync_metadata", [False, True])
async def test_prepare_chat_turn_discards_conflicting_project_context(
    monkeypatch, project_id, expected_dir, sync_metadata,
):
    from jiuwenswarm.runtime.request import prepare_chat_turn
    from jiuwenswarm.server.runtime.session import project_store

    binding = {
        "project_id": project_id,
        "project_dir": "/stale",
        "work_mode": "code",
        "mode": "agent.code.normal",
    }
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: binding.copy(),
    )
    project = project_store.Project(project_id="proj_bound", name="Bound", project_dir="/bound")
    monkeypatch.setattr(
        project_store, "get_project_by_id", lambda pid, cache_bust=False: project if pid == "proj_bound" else None,
    )
    request = _chat_request("conflict", "bound", {"project_id": "proj_other", "project_dir": "/unrelated"})
    request.metadata = {"project_id": "proj_other", "project_dir": "/unrelated"}
    agent = object()

    async def get_agent_for_request(request, **kwargs):
        assert kwargs["admit_request"]() == expected_dir
        return agent

    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(), get_agent_for_request=get_agent_for_request)
    result = await prepare_chat_turn(
        manager, request, "web", sync_metadata=sync_metadata,
        metadata_sync=lambda *args, **kwargs: "/unrelated",
    )
    assert result[2] is agent
    assert request.params["project_id"] == project_id
    assert request.metadata["project_id"] == project_id
    assert request.params.get("project_dir") == expected_dir
    assert request.metadata.get("project_dir") == expected_dir


@pytest.fixture()
def sessions_dir(tmp_path, monkeypatch):
    d = tmp_path / "sessions"
    d.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_agent_sessions_dir",
        lambda: d,
    )
    from jiuwenswarm.server.runtime.session.session_metadata import (
        _METADATA_CACHE,
        _METADATA_QUEUE,
        _SESSION_REBIND_GEN,
    )

    _METADATA_QUEUE.join()
    _METADATA_CACHE.clear()
    _SESSION_REBIND_GEN.clear()
    return d


async def test_prepare_chat_turn_keeps_legacy_agentos_workspace(sessions_dir, monkeypatch):
    from jiuwenswarm.runtime.request import prepare_chat_turn
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    session_metadata.init_session_metadata(
        session_id="cloud", channel_id="web", project_id="default_code",
        work_mode="code", mode="agent.code.normal",
    )
    path = sessions_dir / "cloud" / "metadata.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["project_dir"] = "/home/agentos/workspace"
    path.write_text(json.dumps(stored), encoding="utf-8")
    request = _chat_request("legacy-cloud", "cloud", {"project_id": "default_code"})
    agent = object()

    async def get_agent_for_request(request, **kwargs):
        assert kwargs["admit_request"]() == "/home/agentos/workspace"
        return agent

    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(), get_agent_for_request=get_agent_for_request)
    result = await prepare_chat_turn(manager, request, "web")
    assert result[2] is agent
    assert request.params["project_dir"] == "/home/agentos/workspace"
    assert request.metadata["project_dir"] == "/home/agentos/workspace"
    session_metadata._METADATA_QUEUE.join()
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["project_id"] == "default_code"
    assert persisted["project_dir"] == ""


def _init_session(session_id: str, *, project_dir: str = "") -> None:
    from jiuwenswarm.server.runtime.session.session_metadata import (
        init_session_metadata,
    )

    init_session_metadata(
        session_id=session_id,
        channel_id="web",
        user_id="u1",
        title="team session",
        mode="team.work.normal",
        project_dir=project_dir,
    )


def _read_metadata(session_id: str) -> dict:
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata,
    )

    return get_session_metadata(session_id, cache_bust=True, enable_writeback=False)


def _drain_writes() -> None:
    from jiuwenswarm.server.runtime.session.session_metadata import _METADATA_QUEUE

    _METADATA_QUEUE.join()


def _chat_request(request_id: str, session_id: str, params: dict) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params=params,
        is_stream=True,
    )


@pytest.mark.parametrize("sync_metadata", [False, True])
@pytest.mark.parametrize(
    "stored_mode, requested_mode, expected_mode, manager_mode, sub_mode",
    [
        ("agent.work.normal", "team.work.normal", "agent.work.normal", "agent", None),
        ("team.work.normal", "agent.work.normal", "team.work.normal", "team", None),
        ("agent.code.normal", "team.code.normal", "agent.code.normal", "code", "normal"),
        ("team.code.normal", "agent.code.normal", "team.code.normal", "code", "team"),
        ("agent.work.plan", "team.work.normal", "agent.work.plan", "agent", "plan"),
        ("team.code.plan", "agent.code.normal", "team.code.plan", "code", "team"),
        ("agent", "team", "agent.work.normal", "agent", None),
        ("code.team", "code.plan", "team.code.normal", "code", "team"),
        ("agent.work.normal", "agent.work.plan", "agent.work.plan", "agent", "plan"),
        ("agent.code.plan", "agent.code.normal", "agent.code.normal", "code", "normal"),
        ("team.work.normal", "team.work.plan", "team.work.plan", "team", "plan"),
        ("team.code.plan", "team.code.normal", "team.code.normal", "code", "team"),
        ("unknown", "team.work.normal", "team.work.normal", "team", None),
        (None, "agent.work.normal", "agent.work.normal", "agent", None),
        (None, "team.work.normal", "team.work.normal", "team", None),
        ("team.work.normal", None, "team.work.normal", "team", None),
    ],
)
async def test_runtime_preserves_session_mode_type_before_prepare(
    sessions_dir, monkeypatch, sync_metadata,
    stored_mode, requested_mode, expected_mode, manager_mode, sub_mode,
):
    from jiuwenswarm.runtime.request import prepare_chat_turn
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr("jiuwenswarm.common.paths.get_agent_sessions_dir", lambda: sessions_dir)
    work_mode = "code" if manager_mode == "code" else "work"
    if stored_mode is not None:
        session_metadata.init_session_metadata(
            session_id="mode-type", channel_id="web", mode=stored_mode, work_mode=work_mode,
        )
    params = {"work_mode": work_mode}
    if requested_mode is not None:
        params["mode"] = requested_mode
    request = _chat_request("mode-type-request", "mode-type", params)
    request = AgentRuntime.normalize_request(request)
    agent = object()

    async def get_agent_for_request(request, **kwargs):
        assert kwargs["mode"] == manager_mode
        assert kwargs["sub_mode"] == sub_mode
        assert request.params["mode"] == expected_mode
        kwargs["admit_request"]()
        return agent

    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(), get_agent_for_request=get_agent_for_request)
    result = await prepare_chat_turn(manager, request, "web", sync_metadata=sync_metadata)

    assert result == (manager_mode, sub_mode, agent)
    _drain_writes()
    if sync_metadata:
        persisted = json.loads((sessions_dir / "mode-type" / "metadata.json").read_text(encoding="utf-8"))
        assert persisted["mode"] == expected_mode


def test_attach_only_subscription_does_not_touch_session_metadata(sessions_dir) -> None:
    _init_session("s-attach")
    _drain_writes()
    before = _read_metadata("s-attach")
    time.sleep(0.05)

    request = _chat_request(
        "r-attach",
        "s-attach",
        {"attach_only": True, "session_id": "s-attach", "mode": "team.work.normal"},
    )
    result = sync_chat_request_metadata(request, None, "team.work.normal")

    _drain_writes()
    after = _read_metadata("s-attach")
    assert result is None  # no locked project_dir: the caller candidate passes through
    assert after["last_message_at"] == before["last_message_at"]
    assert after["last_user_message_at"] == before["last_user_message_at"]


def test_attach_only_subscription_returns_locked_project_dir(sessions_dir) -> None:
    _init_session("s-lock", project_dir="/proj/locked")
    _drain_writes()

    # Web attach sends no project_dir candidate at all.
    request = _chat_request(
        "r-lock-1",
        "s-lock",
        {"attach_only": True, "session_id": "s-lock", "mode": "team.work.normal"},
    )
    assert sync_chat_request_metadata(request, None, "team.work.normal") == "/proj/locked"

    # A client-supplied candidate must not bypass the session lock.
    request = _chat_request(
        "r-lock-2",
        "s-lock",
        {
            "attach_only": True,
            "session_id": "s-lock",
            "mode": "team.work.normal",
            "project_dir": "/proj/client",
        },
    )
    assert (
        sync_chat_request_metadata(request, "/proj/client", "team.work.normal")
        == "/proj/locked"
    )


def test_regular_chat_send_refreshes_activity_timestamps(sessions_dir) -> None:
    _init_session("s-chat")
    _drain_writes()
    before = _read_metadata("s-chat")
    time.sleep(0.05)

    request = _chat_request(
        "r-chat",
        "s-chat",
        {"session_id": "s-chat", "mode": "team.work.normal"},
    )
    sync_chat_request_metadata(request, None, "team.work.normal")

    _drain_writes()
    after = _read_metadata("s-chat")
    assert after["last_message_at"] > before["last_message_at"]
    assert after["last_user_message_at"] > before["last_user_message_at"]


def _readonly_request(request_id: str, session_id: str, params: dict | None = None) -> AgentRequest:
    """无会话的只读 RPC：网关用临时 key（``sess_*``/``webhttp_*``）路由它。"""
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.UPDATER_CHECK,
        params=params or {},
        is_stream=False,
    )


def test_readonly_rpc_does_not_create_a_session(sessions_dir) -> None:
    """#8868：只读 RPC 的临时 key 不得被兜底新建成侧边栏里的"未命名对话"。"""
    request = _readonly_request("r-updater", "sess_deadbeef_123456")

    assert sync_chat_request_metadata(request, None, "agent.work.normal") is None

    _drain_writes()
    assert not (sessions_dir / "sess_deadbeef_123456").exists()


def test_readonly_rpc_still_synchronizes_an_existing_session(sessions_dir) -> None:
    _init_session("s-readonly")
    _drain_writes()

    request = _readonly_request("r-readonly", "s-readonly", {"project_id": "proj-1"})
    assert sync_chat_request_metadata(request, "/proj/lock", "agent.work.normal") == "/proj/lock"

    _drain_writes()
    after = _read_metadata("s-readonly")
    assert after["project_dir"] == "/proj/lock"
    assert after["project_id"] == "proj-1"


def test_chat_turn_still_creates_a_session(sessions_dir) -> None:
    """外部渠道与 HTTP 接入仍靠聊天轮次隐式建会话。"""
    request = _chat_request("r-create", "fresh-session", {"mode": "agent.work.normal"})
    sync_chat_request_metadata(request, None, "agent.work.normal")

    _drain_writes()
    assert _read_metadata("fresh-session")["channel_id"] == "web"


def _voice_request(session_id: str, mode: str = "agent.code.normal") -> AgentRequest:
    return AgentRequest(
        request_id="task-1",
        channel_id="video_tool",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode},
        is_stream=True,
    )


def test_voice_task_in_a_saved_chat_runs_on_the_chat_channel(sessions_dir):
    """#5487: a second video_tool agent kept its own copy of the chat's session,
    so a voice turn resumed approval cards the chat had already answered."""
    from jiuwenswarm.runtime.request import resolve_request_owner_channel

    _init_session("chat-1")
    _drain_writes()

    assert resolve_request_owner_channel(_voice_request("chat-1")) == "web"


def test_voice_task_without_a_saved_chat_keeps_its_own_channel(sessions_dir):
    from jiuwenswarm.runtime.request import resolve_request_owner_channel

    assert resolve_request_owner_channel(_voice_request("managed-task-1")) == "video_tool"


def test_design_voice_task_and_other_channels_keep_their_routing(sessions_dir):
    from jiuwenswarm.runtime.request import resolve_request_owner_channel

    _init_session("chat-2")
    _drain_writes()

    # Design tasks are bound by the Team stream on their own channel.
    assert resolve_request_owner_channel(_voice_request("chat-2", "team.design")) == "video_tool"
    assert resolve_request_owner_channel(_chat_request("r2", "chat-2", {"mode": "agent"})) == "web"


@pytest.mark.parametrize("profile,allowed", [("full_access", True), ("default", False), ("automatic", False)])
@pytest.mark.parametrize("input_mode", [None, "steer"])
@pytest.mark.parametrize("global_enabled", [False, True])
async def test_ptc_turn_uses_saved_web_permission_selection(monkeypatch, profile, allowed, input_mode, global_enabled):
    from jiuwenswarm.agents.harness.ptc import config as ptc
    from jiuwenswarm.runtime.request import prepare_chat_turn

    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {
        "ptc": {"enabled": True}, "permissions": {"enabled": global_enabled, "mode": "manual"},
    })
    monkeypatch.setattr(ptc, "PTC_GATEWAY_SUPPORTED", True)
    monkeypatch.setattr(ptc, "ensure_ptc_runtime_ready", AsyncMock())
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: {"channel_id": "web", "mode": "ptc.work.normal", "work_mode": "work",
                                 "permission_selection": {"profile": profile, "revision": 1}},
    )
    request = AgentRequest(request_id="ptc", session_id="existing", channel_id="web",
                           req_method=ReqMethod.CHAT_SEND,
                           params={"mode": "ptc.work.normal", "query": "continue", "input_mode": input_mode})
    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(), get_agent_for_request=AsyncMock(return_value="agent"))
    if allowed:
        assert (await prepare_chat_turn(manager, request, "web", sync_metadata=False))[2] == "agent"
    else:
        with pytest.raises(ptc.PTCRequestGateError) as error:
            await prepare_chat_turn(manager, request, "web", sync_metadata=False)
        assert error.value.code == ptc.PTC_REQUIRES_FULL_ACCESS
        manager.get_agent_for_request.assert_not_awaited()


@pytest.mark.parametrize("channel,enterprise,expected", [("web", False, False), ("tui", False, True), ("web", True, True)])
def test_ptc_runtime_uses_only_eligible_web_permission_selection(monkeypatch, channel, enterprise, expected):
    from types import MethodType

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: enterprise)
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.lifecycle.raw_metadata", lambda _: {
        "channel_id": channel, "permission_selection": {"profile": "full_access", "revision": 1},
    })
    adapter = SimpleNamespace(_session_instance_mode="ptc", _is_session_scoped_adapter=True,
                              _channel_id=channel, _parent_session_id="session", _allows_session_permission_selection=lambda: False)
    adapter._session_permission_selection = MethodType(JiuWenSwarmDeepAdapter._session_permission_selection, adapter)
    config = {"permissions": {"enabled": True, "other_policy": "preserved"}}
    effective = JiuWenSwarmDeepAdapter._session_permission_config(adapter, config)
    assert effective["permissions"]["enabled"] is expected
    assert effective["permissions"]["other_policy"] == "preserved"
    assert config["permissions"]["enabled"] is True


@pytest.mark.parametrize("channel", ["tui", "web", "feishu"])
async def test_environment_guard_only_applies_to_tui(monkeypatch, channel):
    from jiuwenswarm.runtime.request import prepare_chat_turn
    binding = {"mode": "agent.work.normal", "work_mode": "work", "project_dir": ""}
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata", lambda *args, **kwargs: binding.copy())
    request = AgentRequest(request_id="guard", session_id="existing", channel_id=channel,
                           params={"mode": "agent.code.normal"})
    class Admitted(Exception):
        pass
    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(side_effect=Admitted), get_agent_for_request=AsyncMock())
    with pytest.raises(ValueError if channel == "tui" else Admitted):
        await prepare_chat_turn(manager, request, channel)
    manager.get_agent_for_request.assert_not_awaited()
    assert manager.wait_for_session_prewarm.await_count == int(channel != "tui")


@pytest.mark.parametrize("environment", ["work", "code"])
@pytest.mark.parametrize("role,other", [("agent", "team"), ("team", "agent")])
async def test_tui_role_selection_survives_normalization_and_persistence(
    sessions_dir, monkeypatch, environment, role, other,
):
    from jiuwenswarm.runtime.request import prepare_chat_turn
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr("jiuwenswarm.common.paths.get_agent_sessions_dir", lambda: sessions_dir)
    session_metadata.init_session_metadata(
        session_id="tui-role", channel_id="tui", mode=f"{role}.{environment}.normal",
        work_mode=environment,
    )
    target = f"{other}.{environment}.normal"
    request = AgentRequest(request_id="role", session_id="tui-role", channel_id="tui",
                           req_method=ReqMethod.CHAT_SEND,
                           params={"mode": target, "cwd": "/unrelated/startup", "trusted_dirs": ["/unrelated/startup"]})
    request = AgentRuntime.normalize_request(request)
    assert request.params["mode"] == target

    async def get_agent_for_request(request, **kwargs):
        kwargs["admit_request"]()
        return "agent"

    manager = SimpleNamespace(wait_for_session_prewarm=AsyncMock(), get_agent_for_request=get_agent_for_request)
    await prepare_chat_turn(manager, request, "tui")
    _drain_writes()
    metadata = session_metadata.get_session_metadata("tui-role", cache_bust=True)
    assert metadata["mode"] == target
    assert not metadata.get("project_dir")
    invalid = AgentRequest(request_id="environment", session_id="tui-role", channel_id="tui",
                           req_method=ReqMethod.CHAT_SEND,
                           params={"mode": f"{other}.{'code' if environment == 'work' else 'work'}.normal"})
    with pytest.raises(ValueError, match="new session") as error:
        AgentRuntime.normalize_request(invalid)
    assert error.value.code == "TUI_ENVIRONMENT_MISMATCH"


@pytest.mark.parametrize("environment", ["work", "code"])
@pytest.mark.parametrize("allowed", [False, True])
async def test_tui_ptc_gate_preserves_session_project(monkeypatch, environment, allowed):
    from jiuwenswarm.agents.harness.ptc import config as ptc
    from jiuwenswarm.runtime.request import prepare_chat_turn

    mode = f"ptc.{environment}.normal"
    binding = {"mode": mode, "work_mode": environment, "project_dir": ""}
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: binding.copy(),
    )
    checked = []

    def gate(value):
        checked.append(value)
        return None if allowed else (ptc.PTC_MODE_DISABLED, "PTC is disabled")

    monkeypatch.setattr(ptc, "validate_ptc_request_gate", gate)
    from jiuwenswarm.common import ptc_native

    prepare = AsyncMock()
    monkeypatch.setattr(ptc_native, "prepare_native", prepare)
    request = AgentRequest(
        request_id="ptc", session_id="tui-ptc", channel_id="tui",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode, "cwd": "/unrelated", "trusted_dirs": ["/unrelated"]},
    )
    sync = Mock(return_value=None)

    async def admit(request, **kwargs):
        kwargs["admit_request"]()
        return object()

    manager = SimpleNamespace(
        wait_for_session_prewarm=AsyncMock(), get_agent_for_request=AsyncMock(side_effect=admit),
    )
    if allowed:
        await prepare_chat_turn(manager, request, "tui", metadata_sync=sync)
        assert request.params["cwd"] == ""
        assert not request.params.get("project_dir")
        assert sync.call_args.args[1:3] == (None, mode)
        prepare.assert_awaited_once_with()
    else:
        with pytest.raises(ptc.PTCRequestGateError) as error:
            await prepare_chat_turn(manager, request, "tui", metadata_sync=sync)
        assert error.value.code == ptc.PTC_MODE_DISABLED
        sync.assert_not_called()
        manager.get_agent_for_request.assert_not_awaited()
        prepare.assert_not_awaited()
    assert checked == [mode]


@pytest.mark.parametrize("method", ["chat.interrupt", "heartbeat.job"])
@pytest.mark.parametrize("mode", ["agent.code.normal", "team.work.plan"])
def test_tui_control_requests_follow_saved_route(monkeypatch, method, mode):
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.server.runtime.session import session_metadata

    environment = mode.split(".")[1]
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *args, **kwargs: {
        "mode": mode, "work_mode": environment,
    })
    request = AgentRequest(request_id="control", session_id="existing", channel_id="tui",
                           req_method=method, params={"mode": "team.work.normal" if environment == "code"
                                                     else "agent.code.normal",
                                                     "work_mode": "work" if environment == "code" else "code"})
    normalized = AgentRuntime.normalize_request(request)
    assert normalized.params["mode"] == mode
    assert normalized.params["work_mode"] == environment
