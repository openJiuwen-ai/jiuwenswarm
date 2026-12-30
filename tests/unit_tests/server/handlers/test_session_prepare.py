# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for session.prepare: admission, background builds, and the first chat taking over."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.runtime.request import prepare_chat_turn
from jiuwenswarm.server.agent_http_routes import build_http_app
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.context import AgentServerServices, RequestContext
from jiuwenswarm.server.handlers.session_prepare import handle_session_prepare
from jiuwenswarm.server.runtime import session_preparation
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_manager import AgentManager
from jiuwenswarm.server.runtime.session import lifecycle, session_metadata
from jiuwenswarm.server.runtime.session_preparation import SessionPreparations, SessionPreparePending


@pytest.fixture(autouse=True)
def sessions(tmp_path, monkeypatch):
    """Saved sessions of this test, keyed by id. Empty means every session is new."""
    saved: dict[str, dict] = {}
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda sid, *a, **kw: dict(saved.get(sid, {})))
    monkeypatch.setattr(session_metadata, "update_session_metadata", lambda *a, **kw: None)
    monkeypatch.setattr(interface_deep, "get_runtime_state_path", lambda sid: tmp_path / f"{sid}.yaml")
    return saved


def make_request(session_id="sess_1", channel_id="officeclaw", *, method=ReqMethod.SESSION_PREPARE, **params):
    return AgentRequest(
        request_id="req-1", channel_id=channel_id, session_id=session_id, req_method=method,
        params={"mode": "agent.plan", **params},
    )


async def install_policy(monkeypatch, policy):
    from openjiuwen.core.events import Event, HandlerLevel

    from jiuwenswarm.extensions_v2.event_types.request_method import (
        REQUEST_METHOD_EVENT,
        register_request_method_event,
    )

    bus = assembly._AgentServerEventBus()
    register_request_method_event(bus)
    if policy is not None:
        bus.register_event_handler(
            REQUEST_METHOD_EVENT, policy, {"method": "session.prepare"}, HandlerLevel.USER,
        )
    await bus.trigger(Event("ops.build", None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: SimpleNamespace(initialized=True))


async def officeclaw_only(event, ops, next_handler):
    if event.event_input.args["channel_id"] != "officeclaw":
        return await next_handler(event)
    return {"value": {"allow_prepare": True}}


async def prepare(manager, request):
    app = AppServices()
    app.agent_manager = manager
    sink = SimpleNamespace(send_response=AsyncMock())
    await handle_session_prepare(RequestContext(
        request=request, sink=sink, connection_id="ws-1", services=AgentServerServices(app),
    ))
    return sink.send_response.await_args.args[0]


def recording_manager(status="scheduled"):
    return SimpleNamespace(prepare_session_in_background=MagicMock(return_value=status))


@pytest.mark.parametrize("mode,expected", [
    ("agent", ("agent", None)), ("Agent.Plan", ("agent", "plan")), ("flash", ("flash", None)),
    ("team", None), ("agent.code.normal", None), ("auto_harness", None),
])
async def test_only_single_agent_work_modes_are_prepared(monkeypatch, mode, expected):
    await install_policy(monkeypatch, officeclaw_only)
    manager = recording_manager()
    response = await prepare(manager, make_request(mode=mode))
    assert response.ok
    if expected is None:
        assert response.payload == {"session_id": "sess_1", "accepted": False, "status": "mode_not_supported"}
        manager.prepare_session_in_background.assert_not_called()
        return
    assert response.payload == {"session_id": "sess_1", "accepted": True, "status": "scheduled"}
    call = manager.prepare_session_in_background.call_args.kwargs
    assert (call["mode"], call["sub_mode"]) == expected


async def test_invalid_or_started_sessions_are_rejected(monkeypatch, sessions):
    await install_policy(monkeypatch, officeclaw_only)
    manager = recording_manager()
    sessions["started"] = {"session_id": "started"}
    for request, code in (
        (make_request(session_id=""), "INVALID_PARAMS"),
        (make_request(session_id="../escape"), "INVALID_PARAMS"),
        (make_request(mode=" "), "INVALID_PARAMS"),
        (make_request(mode=None), "INVALID_PARAMS"),
        (make_request(session_id="started"), "SESSION_EXISTS"),
    ):
        response = await prepare(manager, request)
        assert not response.ok and response.payload["code"] == code, request
    manager.prepare_session_in_background.assert_not_called()


async def no_answer(event, ops, next_handler):
    await asyncio.Event().wait()


async def refusal(event, ops, next_handler):
    return {"value": {"allow_prepare": "yes"}}


async def rejection(event, ops, next_handler):
    return {"error": {"code": "INVALID_PARAMS", "message": "no"}}


@pytest.mark.parametrize("policy", [None, officeclaw_only, no_answer, refusal, rejection])
async def test_nothing_is_built_without_a_grant(monkeypatch, policy):
    from jiuwenswarm.server.handlers import session_prepare as handler

    monkeypatch.setattr(handler, "_POLICY_WAIT_SECONDS", 0.05)
    await install_policy(monkeypatch, policy)
    manager = recording_manager()
    response = await prepare(manager, make_request(channel_id="web"))
    assert response.ok and response.payload["status"] == "disabled"
    manager.prepare_session_in_background.assert_not_called()


@pytest.mark.parametrize("activates", [True, False])
async def test_request_during_startup_waits_briefly_for_the_policy(monkeypatch, activates):
    from jiuwenswarm.server.handlers import session_prepare as handler

    await install_policy(monkeypatch, officeclaw_only)
    extensions = SimpleNamespace(initialized=False)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: extensions)
    monkeypatch.setattr(assembly, "assembly_starting", lambda: True)
    monkeypatch.setattr(handler, "_ASSEMBLY_WAIT_SECONDS", 0.3)
    if activates:
        asyncio.get_running_loop().call_later(0.05, setattr, extensions, "initialized", True)
    response = await prepare(recording_manager(), make_request())
    assert response.payload["status"] == ("scheduled" if activates else "disabled")


def test_http_route_reaches_the_handler(monkeypatch):
    asyncio.run(install_policy(monkeypatch, officeclaw_only))
    app = AppServices()
    app.agent_manager = recording_manager()
    with TestClient(build_http_app(app)) as client:
        body = client.post(
            "/api/v1/sessions/demo/actions/prepare", headers={"x-channel-id": "officeclaw"},
            json={"mode": "agent"},
        ).json()
    assert body["data"] == {"session_id": "demo", "accepted": True, "status": "scheduled"}


async def test_websocket_frame_reaches_the_handler(monkeypatch):
    from jiuwenswarm.server.front.protocol import parse_raw_message
    from jiuwenswarm.server.worker.execution_requests import ExecutionRequests

    await install_policy(monkeypatch, officeclaw_only)
    manager = recording_manager()
    worker = ExecutionRequests()
    worker._agent_manager = manager
    worker._runtime = SimpleNamespace(agent_manager=manager)
    request = parse_raw_message(json.dumps({
        "request_id": "r", "session_id": "sid", "channel_id": "officeclaw", "agent_id": "office",
        "chat_id": "c", "req_method": "session.prepare", "is_stream": False, "timestamp": 1,
        "params": {"mode": "agent.plan"}, "metadata": {"user_id": "u"},
    }))
    await worker.dispatch_parsed_request(AsyncMock(), request, asyncio.Lock())
    assert manager.prepare_session_in_background.call_args.args[0].session_id == "sid"


TARGET = ("web", "root")


class Build:
    """A build that runs until it is released. ``stubborn`` ignores cancellation until then."""

    def __init__(self, stubborn=False):
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.stubborn, self.cancels, self.finished = stubborn, 0, False

    async def __call__(self):
        self.entered.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancels += 1
                if not self.stubborn:
                    raise
        self.finished = True


async def test_queue_is_bounded_and_deduplicated():
    jobs = SessionPreparations(max_running=1, max_pending=1)
    first, second = Build(), Build()
    assert jobs.submit("a", TARGET, first) == "scheduled"
    assert jobs.submit("a", TARGET, Build()) == "already_running"
    assert jobs.submit("b", TARGET, second) == "scheduled"
    assert jobs.submit("c", TARGET, Build()) == "queue_full"
    await first.entered.wait()
    assert not second.entered.is_set()
    first.release.set()
    await asyncio.wait_for(second.entered.wait(), 3)
    assert jobs.submit("a", TARGET, Build()) == "scheduled"
    await jobs.close()
    assert second.cancels == 1 and not jobs._jobs
    assert jobs.submit("d", TARGET, Build()) == "disabled"


async def test_chat_waits_for_a_matching_build_and_its_cancellation_spares_it():
    jobs, build = SessionPreparations(), Build()
    jobs.submit("a", TARGET, build)
    await build.entered.wait()
    abandoned = asyncio.create_task(jobs.join("a", TARGET))
    chat = asyncio.create_task(jobs.join("a", TARGET))
    await asyncio.sleep(0.02)
    assert not chat.done()
    abandoned.cancel()
    await asyncio.sleep(0.02)
    assert build.cancels == 0
    build.release.set()
    await asyncio.wait_for(chat, 3)
    assert build.finished and not jobs._jobs


async def test_chat_drops_builds_it_cannot_use_or_that_have_not_started():
    jobs = SessionPreparations(max_running=1)
    running, queued = Build(), Build()
    jobs.submit("a", TARGET, running)
    jobs.submit("b", TARGET, queued)
    await running.entered.wait()
    assert await jobs.join("b", TARGET) is False
    assert await jobs.join("a", ("web", "another root")) is True
    assert await jobs.join("unknown", TARGET) is False
    await asyncio.sleep(0)
    assert running.cancels == 1 and not queued.entered.is_set() and not jobs._jobs


async def test_chat_can_replace_a_build_that_has_just_finished():
    jobs = SessionPreparations()
    jobs.submit("a", TARGET, AsyncMock())
    task = jobs._jobs["a"].task
    while not task.done():
        await asyncio.sleep(0)
    assert jobs._jobs, "the finished build must still be listed"
    await jobs.join("a", None)
    await asyncio.sleep(0)
    assert not jobs._jobs


@pytest.mark.parametrize("target", [TARGET, None])
async def test_stuck_build_fails_only_the_chat_that_needs_it(target):
    jobs, build = SessionPreparations(build_timeout=0.03, cancel_grace=0.03), Build(stubborn=True)
    jobs.submit("a", TARGET, build)
    await build.entered.wait()
    try:
        if target is None:
            # Releasing its session would wait for the stuck build too.
            assert await asyncio.wait_for(jobs.join("a", target), 3) is False
        else:
            with pytest.raises(SessionPreparePending) as caught:
                await asyncio.wait_for(jobs.join("a", target), 3)
            fields = caught.value.wire_fields()
            assert fields["retryable"] and fields["detail_key"] == "chat.sessionPreparePending"
        assert build.cancels == 1 and "a" in jobs
        assert jobs.submit("a", TARGET, Build()) == "already_running"
    finally:
        build.release.set()
        await jobs.close()


async def test_only_recent_preparations_without_a_chat_are_remembered(monkeypatch):
    monkeypatch.setattr(session_preparation, "MAX_REMEMBERED", 2)
    jobs = SessionPreparations()
    for sid in "abc":
        jobs.submit(sid, TARGET, AsyncMock())
        await asyncio.wait_for(jobs._jobs[sid].task, 3)
    assert [sid in jobs for sid in "abc"] == [False, True, True]


async def test_failed_or_timed_out_build_lets_the_chat_start_cold():
    jobs = SessionPreparations(build_timeout=0.03)
    slow = Build()
    jobs.submit("slow", TARGET, slow)
    jobs.submit("broken", TARGET, AsyncMock(side_effect=RuntimeError("no model")))
    await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(jobs.join("slow", TARGET), jobs.join("broken", TARGET)), 3)
    assert slow.cancels == 1 and not jobs._jobs


@pytest.fixture
async def manager():
    manager = AgentManager()
    try:
        yield manager
    finally:
        await manager.cleanup()


def chat_turn(manager, request, **kwargs):
    params = request.params | kwargs.pop("params", {})
    chat = make_request(request.session_id, request.channel_id, method=ReqMethod.CHAT_SEND, **params)
    return prepare_chat_turn(manager, chat, chat.channel_id, sync_metadata=False, **kwargs)


@pytest.mark.parametrize("mode", ["agent", "agent.plan", "flash"])
@pytest.mark.parametrize("with_project", [True, False])
async def test_first_chat_reuses_the_running_build(monkeypatch, tmp_path, manager, mode, with_project):
    await install_policy(monkeypatch, officeclaw_only)
    build, prepared, create = Build(), [], AsyncMock()

    async def prepare_new_session(self, *args, **kwargs):
        prepared.append(self)
        await build()

    monkeypatch.setattr(JiuWenSwarm, "create_instance", create)
    monkeypatch.setattr(JiuWenSwarm, "cleanup", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "prepare_new_session", prepare_new_session)
    request = make_request(mode=mode, cwd=str(tmp_path), **({"project_dir": str(tmp_path)} if with_project else {}))
    assert (await prepare(manager, request)).payload["status"] == "scheduled"
    await asyncio.wait_for(build.entered.wait(), 3)
    turn = asyncio.create_task(chat_turn(manager, request))
    await asyncio.sleep(0.05)
    assert not turn.done()
    build.release.set()
    _mode, _sub_mode, agent = await asyncio.wait_for(turn, 3)
    assert prepared == [agent]
    create.assert_awaited_once()


async def test_chat_without_a_preparation_does_no_extra_work(monkeypatch, manager):
    monkeypatch.setattr(JiuWenSwarm, "create_instance", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "cleanup", AsyncMock())
    join = AsyncMock()
    monkeypatch.setattr(manager._session_preparations, "join", join)
    await asyncio.wait_for(chat_turn(manager, make_request()), 3)
    join.assert_not_awaited()


@pytest.mark.parametrize("change", ["project", "mode", "definition", "run_permissions"])
async def test_chat_with_another_root_replaces_the_build(monkeypatch, tmp_path, manager, change):
    await install_policy(monkeypatch, officeclaw_only)
    build = Build()
    monkeypatch.setattr(JiuWenSwarm, "create_instance", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "cleanup", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "prepare_new_session", lambda self, *args, **kwargs: build())
    request = make_request(mode="agent", project_dir=str(tmp_path))
    await prepare(manager, request)
    await asyncio.wait_for(build.entered.wait(), 3)
    kwargs = {
        "project": {"params": {"project_dir": str(tmp_path / "other")}},
        "mode": {"params": {"mode": "flash"}},
        "definition": {"agent_definition": {"name": "r"}, "agent_definition_fingerprint": "f" * 64},
        "run_permissions": {"params": {"run_permissions": {"tools": {}}}},
    }[change]
    await asyncio.wait_for(chat_turn(manager, request, **kwargs), 3)
    assert build.cancels == 1


async def test_auto_permission_workspace_selects_the_same_root(monkeypatch, tmp_path, manager):
    await install_policy(monkeypatch, officeclaw_only)
    config = {"permissions": {"enabled": True, "mode": "auto", "permission_mode": "auto"}}
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_manager.get_config", lambda: config)
    prepared = []

    async def prepare_new_session(self, request, *, mode, project_dir):
        prepared.append((self, project_dir))

    monkeypatch.setattr(JiuWenSwarm, "create_instance", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "cleanup", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "prepare_new_session", prepare_new_session)
    monkeypatch.setattr(JiuWenSwarm, "prepare_session", AsyncMock())
    request = make_request(mode="agent", workspace_dir=str(tmp_path))
    await prepare(manager, request)
    _mode, _sub_mode, agent = await asyncio.wait_for(chat_turn(manager, request), 3)
    assert prepared == [(agent, str(tmp_path.resolve()))]


@pytest.mark.parametrize("change", ["project", "mode", None])
async def test_finished_build_under_another_root_is_released(monkeypatch, tmp_path, manager, change):
    await install_policy(monkeypatch, officeclaw_only)
    sessions, released = {}, []

    async def prepare_new_session(self, request, **kwargs):
        sessions[id(self)] = request.session_id

    async def cleanup_session_runtime(self, session_id):
        if sessions.pop(id(self), None):
            released.append(session_id)
            if change == "mode":
                raise RuntimeError("release failed")
        return True

    monkeypatch.setattr(JiuWenSwarm, "create_instance", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "cleanup", AsyncMock())
    monkeypatch.setattr(JiuWenSwarm, "prepare_new_session", prepare_new_session)
    monkeypatch.setattr(JiuWenSwarm, "cleanup_session_runtime", cleanup_session_runtime)
    monkeypatch.setattr(JiuWenSwarm, "has_session_runtime", lambda self, sid=None: id(self) in sessions)
    # An Auto session rejects every chat outside the directory of the Agent that owns it.
    monkeypatch.setattr(JiuWenSwarm, "has_auto_permission_session", lambda self, sid: id(self) in sessions)
    request = make_request(mode="agent", project_dir=str(tmp_path))
    await prepare(manager, request)
    await asyncio.wait_for(manager._session_preparations._jobs["sess_1"].task, 3)
    params = {"project": {"project_dir": str(tmp_path / "other")}, "mode": {"mode": "flash"}, None: {}}[change]
    for _ in range(2):
        _mode, _sub_mode, agent = await asyncio.wait_for(chat_turn(manager, request, params=params), 3)
    assert released == ([] if change is None else ["sess_1"])
    assert (id(agent) in sessions) is (change is None)
    assert "sess_1" not in manager._session_preparations


async def test_cancelled_root_build_releases_the_partial_root(monkeypatch, manager):
    entered, cleanup = asyncio.Event(), AsyncMock()

    async def create_instance(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(JiuWenSwarm, "create_instance", create_instance)
    monkeypatch.setattr(JiuWenSwarm, "cleanup", cleanup)
    manager.prepare_session_in_background(make_request(), mode="agent", sub_mode=None)
    await asyncio.wait_for(entered.wait(), 3)
    await manager._session_preparations.join("sess_1", None)
    cleanup.assert_awaited_once()
    assert not manager.agents.get("officeclaw")


async def test_managers_of_different_tenants_do_not_share_builds():
    first, second, build = AgentManager(), AgentManager(), Build()
    try:
        first._session_preparations.submit("same", TARGET, build)
        await build.entered.wait()
        await asyncio.wait_for(second._session_preparations.join("same", TARGET), 1)
        await second.cleanup()
        assert build.cancels == 0
    finally:
        await first.cleanup()
    assert build.cancels == 1


class Root:
    """A real root adapter whose children skip only the SDK construction."""

    def __init__(self, monkeypatch):
        self.config = {"symphony": {"retrieval": {"enabled": False}}}
        self.configured = AsyncMock()
        root = self

        async def create_instance(child, *args, **kwargs):
            child._config_base_cache = root.config
            await child._prepare_skill_retrieval_toolkit(root.config)
            child._freeze_skill_retrieval_session_enabled(root.config)

        monkeypatch.setattr(JiuWenSwarmDeepAdapter, "create_instance", create_instance)
        monkeypatch.setattr(JiuWenSwarmDeepAdapter, "start_interaction", AsyncMock())
        monkeypatch.setattr(JiuWenSwarmDeepAdapter, "reload_agent_config", AsyncMock())
        monkeypatch.setattr(JiuWenSwarmDeepAdapter, "configure_session_runtime", self.configured)
        monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_skill_scan_dirs", lambda child: [])
        self.adapter = JiuWenSwarmDeepAdapter()
        self.adapter._channel_id = "officeclaw"
        self.assembler = self.adapter._get_session_assembler()
        self.assembler._configuration = lambda: self.config

    def child(self, sid="sess_1"):
        return self.adapter._session_adapters.get(sid)

    def profile(self, sid="sess_1"):
        return self.adapter._load_skill_retrieval_session_profile(sid)

    async def prepare(self, sid="sess_1"):
        await self.adapter.prepare_new_session(make_request(sid), mode="agent", project_dir=None)

    async def chat(self, sid="sess_1", names=()):
        return await self.assembler.ensure(
            sid, execution_request=make_request(sid, method=ReqMethod.CHAT_SEND), pending_mcp_scan_names=set(names),
        )


@pytest.fixture
async def root(monkeypatch):
    root = Root(monkeypatch)
    try:
        yield root
    finally:
        await root.adapter.cleanup()


async def test_child_is_published_only_after_it_is_configured(root):
    build = Build()

    async def configure(**kwargs):
        await build()

    root.configured.side_effect = configure
    preparing = asyncio.create_task(root.prepare())
    await asyncio.wait_for(build.entered.wait(), 3)
    assert root.child() is None
    chat = asyncio.create_task(root.chat())
    await asyncio.sleep(0.02)
    assert not chat.done()
    build.release.set()
    await asyncio.wait_for(preparing, 3)
    assert await asyncio.wait_for(chat, 3) is root.child()
    root.configured.assert_awaited_once()


@pytest.mark.parametrize("failure", ["error", "cancel", "started"])
async def test_unfinished_child_is_released_and_never_published(monkeypatch, root, sessions, failure):
    cleanup = AsyncMock()
    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_cleanup_adapter_resources", cleanup)
    build = Build()

    async def configure(**kwargs):
        if failure == "error":
            raise RuntimeError("configure failed")
        if failure == "started":
            sessions["sess_1"] = {"session_id": "sess_1"}
            return
        await build()

    root.configured.side_effect = configure
    preparing = asyncio.create_task(root.prepare())
    if failure == "cancel":
        await asyncio.wait_for(build.entered.wait(), 3)
        preparing.cancel()
    with pytest.raises((RuntimeError, asyncio.CancelledError)):
        await preparing
    assert root.child() is None and root.profile() is None
    cleanup.assert_awaited_once()
    assert not (await root.chat()).prepared_unused


async def test_prepare_leaves_an_installed_child_alone(root):
    child = await root.chat()
    await root.prepare()
    assert root.child() is child and not child.prepared_unused
    root.configured.assert_not_awaited()


@pytest.mark.parametrize("enabled,names,switched,reused", [
    (False, ["first"], False, True), (True, [], False, True), (True, ["first"], False, False),
    (False, [], True, False), (True, [], True, False),
])
async def test_first_chat_decides_the_skill_profile(root, enabled, names, switched, reused):
    root.config = {"symphony": {"retrieval": {"enabled": enabled}}}
    await root.prepare()
    prepared = root.child()
    # Status reads before the first chat neither consume the child nor save a profile.
    await root.assembler.ensure("sess_1", reuse_without_reload=True)
    await root.assembler.ensure("sess_1")
    assert prepared.prepared_unused and root.profile() is None
    if switched:
        enabled = not enabled
        root.config = {"symphony": {"retrieval": {"enabled": enabled}}}
        root.adapter._mark_session_adapters_stale_for_reload(root.config, None)
    child = await root.chat(names=names)
    assert (child is prepared) is reused and not child.prepared_unused
    profile = root.profile()
    assert (profile["enabled"], profile["initial_mcp_names"]) == (enabled, names)
    assert await root.chat(names=["later"]) is child
    assert root.profile() == profile


async def test_role_assigned_after_prepare_gets_its_own_adapter(monkeypatch, root, sessions):
    from jiuwenswarm.server.runtime.agent_adapter.interface_app_role import AppRoleAdapter

    await root.prepare()
    monkeypatch.setattr(AppRoleAdapter, "create_instance", AsyncMock())
    sessions["sess_1"] = {"execution_profile": "app_role", "role_instructions": "test", "channel_id": "web"}
    assert isinstance(await root.chat(), AppRoleAdapter)


async def test_only_unused_prepared_children_expire_early(root):
    await root.prepare("unused")
    await root.prepare("used")
    await root.chat("used")
    for sid in ("unused", "used"):
        root.adapter._session_adapter_last_used[sid] = time.time() - root.adapter.PREPARED_SESSION_IDLE_TTL_SEC - 1
    assert await root.adapter.evict_idle_session_adapters() == 1
    assert root.child("unused") is None and root.child("used") is not None
    assert root.profile("unused") is None
