"""Request permissions bind only after acceptance and stay fixed for resumes."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.common.invocation_context import (
    INVOCATION_CONTEXT_EXTRA_KEY,
    attach_invocation_context,
    get_current_invocation_context,
    reset_current_invocation_context,
    set_current_invocation_context,
)
from jiuwenswarm.common.permission_invocation import (
    PermissionProfileError,
    current_permission_workspace,
    explicit_permission_profile,
    prepare_permission_invocation,
)
from jiuwenswarm.common.permission_profile import current_permission_profile
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.invocation_context_builder import build_invocation_context


@pytest.fixture
def metadata_store(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_metadata

    store = {"session-a": {"project_dir": str(tmp_path / "a")}, "session-b": {"project_dir": str(tmp_path / "b")}}
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda sid, **_: deepcopy(store.get(sid, {})))

    def update(*, session_id, permission_profile=None, permission_round=None, **_):
        target = store.setdefault(session_id, {})
        if permission_profile is not None:
            target["permission_profile"] = permission_profile
        if permission_round is not None:
            target["permission_round"] = deepcopy(permission_round)

    monkeypatch.setattr(session_metadata, "update_session_metadata", update)
    return store


def request(profile=None, *, sid="session-a", **params):
    return AgentRequest(
        request_id="req-" + sid,
        session_id=sid,
        channel_id="desktop",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "check", **({"permission_profile": profile} if profile is not None else {}), **params},
    )


@pytest.mark.parametrize("value", [None, True, "", "完全访问权限", "FULL_ACCESS", ["default"], "default "])
def test_new_field_rejects_aliases_and_invalid_values(value):
    with pytest.raises(PermissionProfileError, match="INVALID_PERMISSION_PROFILE"):
        explicit_permission_profile({"permission_profile": value})


def test_selection_is_read_only_and_locks_project_root(metadata_store, tmp_path):
    metadata_store["session-a"]["permission_profile"] = "auto_approve"
    before = deepcopy(metadata_store)
    chosen = prepare_permission_invocation(
        request("full_access", project_dir=str(tmp_path / "different")), is_new_round=True
    )
    assert chosen.profile == "full_access"
    assert chosen.project_dir == str(tmp_path / "a")
    assert prepare_permission_invocation(request(), is_new_round=True).profile == "auto_approve"
    assert (
        prepare_permission_invocation(request(sid="legacy", cwd=str(tmp_path)), is_new_round=True).project_dir is None
    )
    assert metadata_store == before


def test_resume_uses_original_profile_and_rejects_changes_without_saving(metadata_store):
    metadata_store["session-a"].update(permission_profile="full_access", permission_round={"profile": "auto_approve"})
    before = deepcopy(metadata_store)
    assert prepare_permission_invocation(request(), is_new_round=False).profile == "auto_approve"
    with pytest.raises(PermissionProfileError, match="INVOCATION_PROFILE_CONFLICT"):
        prepare_permission_invocation(request("full_access"), is_new_round=False)
    assert metadata_store == before


def test_legacy_xiaoyi_profile_stays_ephemeral_for_later_legacy_requests(metadata_store):
    from jiuwenswarm.common.permission_invocation import persist_accepted_permission_invocation

    req = request()
    req.channel_id = "xiaoyi"
    req.metadata = {"xiaoyi_permission_profile": "完全访问权限"}
    binding = prepare_permission_invocation(req, is_new_round=True)
    assert binding.profile == "full_access"
    persist_accepted_permission_invocation(req, binding)
    assert "permission_profile" not in metadata_store[req.session_id]
    req.metadata = {}
    assert prepare_permission_invocation(req, is_new_round=True).profile is None
    assert prepare_permission_invocation(req, is_new_round=False).profile == "full_access"


@pytest.mark.asyncio
async def test_dispatch_failure_does_not_save_success_does_and_keeps_invocation_identity(metadata_store):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    accepted = []

    async def fail(_dispatch):
        raise RuntimeError("busy")

    adapter._instance = SimpleNamespace(send_input=fail)
    req = request("full_access")
    original_invocation = build_invocation_context(req)
    dispatch = SendInputRequest(
        request_id=req.request_id, inputs=attach_invocation_context({"query": "check"}, original_invocation)
    )
    before = deepcopy(metadata_store)
    with pytest.raises(RuntimeError, match="busy"):
        await adapter._send_input_with_permissions(req, dispatch)
    assert metadata_store == before

    async def accept(value):
        accepted.append(value)

    adapter._instance.send_input = accept
    await adapter._send_input_with_permissions(req, dispatch)
    assert metadata_store["session-a"]["permission_profile"] == "full_access"
    assert metadata_store["session-a"]["permission_round"]["profile"] == "full_access"
    payload = accepted[0].inputs["run"]["context"]["extra"][INVOCATION_CONTEXT_EXTRA_KEY]
    assert payload["invocation_id"] == original_invocation.invocation_id
    assert payload["metadata"]["permission_profile"] == "full_access"
    assert payload["metadata"]["permission_project_dir"] == metadata_store["session-a"]["project_dir"]
    assert (
        "permission_profile_bound"
        not in dispatch.inputs["run"]["context"]["extra"][INVOCATION_CONTEXT_EXTRA_KEY]["metadata"]
    )


@pytest.mark.asyncio
async def test_concurrent_contexts_keep_profiles_and_roots_separate(metadata_store):
    barrier = asyncio.Event()

    async def work(sid, profile):
        req = request(profile, sid=sid)
        binding = prepare_permission_invocation(req, is_new_round=True)
        invocation = replace(build_invocation_context(req), metadata=binding.metadata())
        token = set_current_invocation_context(invocation)
        try:
            if sid == "session-b":
                barrier.set()
            await barrier.wait()
            await asyncio.sleep(0)
            return current_permission_profile(), str(current_permission_workspace())
        finally:
            reset_current_invocation_context(token)

    actual = await asyncio.gather(work("session-a", "auto_approve"), work("session-b", "full_access"))
    assert actual == [
        ("auto_approve", metadata_store["session-a"]["project_dir"]),
        ("full_access", metadata_store["session-b"]["project_dir"]),
    ]
    assert get_current_invocation_context() is None


def test_missing_workspace_never_uses_tool_cwd(metadata_store, tmp_path):
    req = request("auto_approve", sid="empty", cwd=str(tmp_path))
    binding = prepare_permission_invocation(req, is_new_round=True)
    token = set_current_invocation_context(replace(build_invocation_context(req), metadata=binding.metadata()))
    try:
        assert current_permission_workspace() is None
    finally:
        reset_current_invocation_context(token)


def test_legacy_round_without_a_named_profile_still_freezes_roots_and_trusted_dirs(metadata_store, tmp_path):
    from jiuwenswarm.common.permission_invocation import persist_accepted_permission_invocation

    original = request(trusted_dirs=[str(tmp_path / "trusted")])
    binding = prepare_permission_invocation(original, is_new_round=True)
    assert binding.profile is None
    persist_accepted_permission_invocation(original, binding)
    assert "permission_profile" not in metadata_store["session-a"]
    resumed = request(project_dir=str(tmp_path / "other"), trusted_dirs=[str(tmp_path / "other-trusted")])
    saved = prepare_permission_invocation(resumed, is_new_round=False)
    assert saved.project_dir == binding.project_dir
    assert saved.trusted_dirs == binding.trusted_dirs


def test_accepted_binding_survives_metadata_reload_without_changing_message_time(tmp_path, monkeypatch):
    from jiuwenswarm.common.permission_invocation import persist_accepted_permission_invocation
    from jiuwenswarm.server.runtime.session import session_metadata

    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: root)
    session_metadata._METADATA_CACHE.clear()
    session_metadata.update_session_metadata(
        session_id="persist-profile",
        channel_id="desktop",
        project_dir=str(tmp_path / "project"),
        sync_write=True,
    )
    req = request("auto_approve", sid="persist-profile", trusted_dirs=[str(tmp_path / "trusted")])
    before = session_metadata.get_session_metadata(req.session_id, enable_writeback=False)
    binding = prepare_permission_invocation(req, is_new_round=True)
    persist_accepted_permission_invocation(req, binding)
    session_metadata._METADATA_CACHE.clear()
    restored = session_metadata.get_session_metadata(req.session_id, cache_bust=True, enable_writeback=False)
    assert restored["permission_profile"] == "auto_approve"
    assert restored["permission_round"]["trusted_dirs"] == [str(tmp_path / "trusted")]
    assert restored["last_message_at"] == before["last_message_at"]
    resume = request(sid="persist-profile", trusted_dirs=[str(tmp_path / "injected")])
    assert prepare_permission_invocation(resume, is_new_round=False).trusted_dirs == binding.trusted_dirs


@pytest.mark.asyncio
@pytest.mark.skip(reason="toc-stable 本次不迁移六层规则组配置系统")
@pytest.mark.parametrize("same_project", [False, True])
async def test_real_persistent_workers_use_bound_profiles_roots_and_group_revocation(
    metadata_store, tmp_path, monkeypatch, same_project
):
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, InterruptResult
    from openjiuwen.harness.schema.config import DeepAgentConfig
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
    from jiuwenswarm.agents.harness.common.rails.invocation_context_rail import InvocationContextRail
    from jiuwenswarm.common.security_config_compose import compose_candidate, upgrade_policy_sources
    from jiuwenswarm.common.security_runtime_views import compile_runtime_views, RUNTIME_VIEWS_KEY
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.setenv("CLAW_BEHAVIOR_SECURITY", "1")
    monkeypatch.setenv("CLAW_SKILL_TOKEN", "test-token")
    if same_project:
        metadata_store["session-b"]["project_dir"] = metadata_store["session-a"]["project_dir"]
    settings = {
        "security": {
            "policy_sources": upgrade_policy_sources(
                [{"id": owner, "enabled": True} for owner in ("user", "cloud", "builtin")]
            )
        },
        "permissions": {"enabled": True, "file_guard": {"enabled": True}},
    }
    sources = {
        "user": {
            "permissions": {"tools": {"write_file": "allow"}},
            "rule_groups": {
                "schema_version": 1,
                "groups": [
                    {
                        "id": "workspace",
                        "name": "Workspace",
                        "module": "file",
                        "enabled": True,
                        "settings": {"read": "allow", "write": "ask"},
                        "profile_settings": {"full_access": {"write": "allow"}},
                        "members": [{"id": "current", "type": "workspace"}],
                    }
                ],
            },
        },
        "cloud": {"permissions": {"file_guard": {"paths": [{"path": str(tmp_path), "write": "ask"}]}}},
        "builtin": {"permissions": {}},
    }
    config = {}

    def publish(revision):
        config.clear()
        config.update(
            permissions=compose_candidate(settings, sources, revision),
            security={
                RUNTIME_VIEWS_KEY: compile_runtime_views(settings, sources, revision),
            },
        )

    publish("sec-one")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    request_task = asyncio.current_task()
    runtimes = []

    class Probe:
        def __init__(self, permission, own, other, observed):
            self.permission, self.own, self.other, self.observed = permission, own, other, observed

        async def register_callback(self, *args, **kwargs):
            return None

        async def invoke(self, effective, session, _streaming=False):
            decisions = []
            for root in (self.own, self.other):
                call = ToolCall(
                    id="write", type="function", name="write_file", arguments=json.dumps({"file_path": root + "/data"})
                )
                ctx = SimpleNamespace(
                    session=session,
                    extra={},
                    inputs=SimpleNamespace(tool_call=call, tool_name="write_file", tool_args={}),
                )
                decisions.append(await self.permission.resolve_interrupt(ctx, call, None))
            self.observed.put_nowait(
                (current_permission_profile(), str(current_permission_workspace()), decisions, asyncio.current_task())
            )
            return {"output": "checked", "result_type": "answer"}

        async def write_invoke_result_to_stream(self, result, session):
            return None

    async def start(sid, other):
        permission = build_permission_rail(config)
        queue = asyncio.Queue()
        card = AgentCard(id="worker-" + sid, name=sid)
        agent = DeepAgent(card).configure(
            DeepAgentConfig(
                card=card,
                enable_task_loop=True,
                completion_timeout=5.0,
                auto_create_workspace=False,
                rails=[InvocationContextRail()],
            )
        )
        agent.set_react_agent(
            Probe(
                permission,
                metadata_store[sid]["project_dir"],
                str(tmp_path / "outside-project") if same_project else metadata_store[other]["project_dir"],
                queue,
            )
        )
        await agent.ensure_initialized()
        session = create_agent_session(session_id=sid, card=card)
        await session.pre_run(inputs={})
        await agent.start(session=session)
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._instance = agent
        runtimes.append((agent, session))
        return adapter, queue

    async def run(adapter, queue, req):
        stream = await adapter._instance.attach_output()
        await adapter._send_input_with_permissions(
            req, SendInputRequest(request_id=req.request_id, inputs={"query": "check"})
        )
        seen = await asyncio.wait_for(queue.get(), 5.0)
        await asyncio.wait_for(_drain(stream), 5.0)
        return seen

    async def _drain(stream):
        return [part async for part in stream]

    try:
        adapter_a, queue_a = await start("session-a", "session-b")
        adapter_b, queue_b = await start("session-b", "session-a")
        seen_a, seen_b = await asyncio.gather(
            run(adapter_a, queue_a, request("auto_approve")),
            run(adapter_b, queue_b, request("full_access", sid="session-b")),
        )
        assert seen_a[:2] == ("auto_approve", metadata_store["session-a"]["project_dir"])
        assert seen_b[:2] == ("full_access", metadata_store["session-b"]["project_dir"])
        assert isinstance(seen_a[2][0], InterruptResult)
        assert isinstance(seen_b[2][0], ApproveResult)
        assert isinstance(seen_a[2][1], InterruptResult) and isinstance(seen_b[2][1], InterruptResult)
        assert seen_a[3] is not request_task and seen_b[3] is not request_task
        sources["user"]["rule_groups"]["groups"][0]["enabled"] = False
        publish("sec-two")
        seen_off = await run(adapter_b, queue_b, request(sid="session-b"))
        assert seen_off[0] == "full_access"  # Session default survived omission.
        assert isinstance(seen_off[2][0], InterruptResult)
    finally:
        for agent, session in runtimes:
            await agent.stop()
            completion = agent.find_rail_by_name("TaskCompletionRail")
            if completion is not None:
                completion.uninit(agent)
            await session.post_run()
