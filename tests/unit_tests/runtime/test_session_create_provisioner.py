# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Direct Runtime tests for transport-neutral ``session.create`` provisioning."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
import pytest_asyncio

from jiuwenswarm.common import paths
from jiuwenswarm.runtime import AgentRuntime, RuntimeStateError
from jiuwenswarm.runtime.session_provisioner import (
    RuntimeSessionProvisioner,
    SessionCreateInput,
    SessionProvisionCommitContext,
    SessionProvisionCommitTiming,
    SessionProvisionError,
    SessionProvisionState,
)


@dataclass
class _State:
    events: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)


class _Manager:
    def __init__(self, state: _State) -> None:
        self.state = state
        self._created = 0

    async def create_session(self, channel_id: str = "", session_id: str | None = None) -> str:
        self._created += 1
        self.state.events.append(f"create_session:{self._created}")
        return f"member-session-{self._created}"

    async def claim_prewarmed_session(self, **kwargs: Any) -> Any:
        self.state.events.append("claim")
        return SimpleNamespace(
            session_id="created-session",
            prewarm_hit=True,
            prewarm_status="ready",
        )

    def activate_session_prewarm(self, session_id: str) -> None:
        self.state.events.append(f"activate:{session_id}")

    async def release_session_prewarm_claim(self, session_id: str) -> None:
        self.state.events.append(f"release:{session_id}")
        self.state.released.append(session_id)

    async def cancel_all_inflight_work(self, _reason: str) -> None:
        self.state.events.append("runtime.cancel")

    async def cleanup(self) -> None:
        self.state.events.append("runtime.cleanup")


class _PlanController:
    def reset_session(self, _session_id: str) -> None:
        return None


def _provisioner(state: _State) -> RuntimeSessionProvisioner:
    return RuntimeSessionProvisioner(
        agent_manager=cast(Any, _Manager(state)),
        plan_controller=cast(Any, _PlanController()),
    )


def _runtime(state: _State) -> AgentRuntime:
    async def initialize() -> None:
        state.events.append("runtime.start")

    return AgentRuntime(
        agent_manager=cast(Any, _Manager(state)),
        initializer=initialize,
        plan_controller=cast(Any, _PlanController()),
    )


def _input(**overrides: Any) -> SessionCreateInput:
    values = {
        "channel_id": "web",
        "create_token": "token",
        "mode": "agent",
        "work_mode": "work",
        "work_mode_explicit": False,
    }
    values.update(overrides)
    return SessionCreateInput(**values)


@pytest.fixture(autouse=True)
def _reset_created_session_metadata_cache() -> Iterator[None]:
    from jiuwenswarm.server.runtime.session import session_metadata

    session_metadata.remove_session_metadata_cache("created-session")
    yield
    session_metadata.remove_session_metadata_cache("created-session")


def _install_product_hooks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    state: _State,
    *,
    target_is_team: bool = False,
    dispatch_error: BaseException | None = None,
) -> None:
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(
        session_metadata,
        "get_agent_sessions_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        RuntimeSessionProvisioner,
        "_is_prewarm_model_eligible",
        staticmethod(lambda _model, _selection, _config: True),
    )


@pytest_asyncio.fixture
async def creation_policy(monkeypatch, tmp_path):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event

    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.extensions_v2.event_types.session_create import register_session_create_event
    from jiuwenswarm.extensions_v2.event_types.session_tags import register_session_tag_events
    from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops
    from jiuwenswarm.extensions_v2.session_tags.dispatch import SessionTagService
    from jiuwenswarm.server.runtime.session import lifecycle, session_history

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    for module in (lifecycle, session_history):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: tmp_path)
    bus = assembly._AgentServerEventBus()
    register_session_create_event(bus)
    register_session_tag_events(bus)
    tags = SessionTagService(bus, invocation_guard=lambda ops: True)
    register_session_ops(bus, invocation_guard=lambda ops: True, tag_service=tags)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    return bus, _provisioner(state), tmp_path / "created-session" / "metadata.json"


@pytest.mark.asyncio
async def test_create_hook_runs_before_persistence_on_prewarm_hit(creation_policy):
    bus, provisioner, path = creation_policy
    calls = []

    async def observe(event, ops, next_handler):
        await ops.session.update_metadata({"title": {"label": "Review"}, "stage": "pending"})
        decision = await next_handler(event)
        await ops.session.update_metadata({"stage": "ready"})
        calls.append((ops.session_context.session_id, path.exists(), decision))
        return decision

    bus.register_event_handler("session.create", observe, {"work_mode": "work"})
    prepared = await provisioner.prepare_session_create(_input(title="Original"))
    assert prepared.result.prewarm_hit
    assert calls == [("created-session", False, True)]
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["title"] == "Original" and "stage" not in stored
    assert stored["extension_data"] == {"title": {"label": "Review"}, "stage": "ready"}
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_create_tags_share_the_first_save_with_extension_data(creation_policy, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata

    bus, provisioner, path = creation_policy
    writes = []
    write = session_metadata._atomic_write_metadata

    def capture(target, metadata):
        if target == path:
            writes.append((metadata.get("tags"), metadata.get("extension_data")))
        return write(target, metadata)

    async def mark(event, ops, next_handler):
        assert await ops.session.tags() == []
        await ops.session.update_metadata({"tags": ["custom"]})
        added = await ops.session.tag(" review ")
        assert added == {"tags": ["review"], "changed": True}
        added["tags"].clear()
        assert await ops.session.tag("review") == {"tags": ["review"], "changed": False}
        await ops.session.tag("keep")
        decision = await next_handler(event)
        renamed = await ops.session.tag("review", action="rename", new_tag="ready")
        assert renamed == {"tags": ["ready", "keep"], "changed": True}
        view = await ops.session.tags()
        view.clear()
        assert await ops.session.tag("keep", action="remove") == {"tags": ["ready"], "changed": True}
        assert not path.exists()
        return decision

    monkeypatch.setattr(session_metadata, "_atomic_write_metadata", capture)
    bus.register_event_handler("session.create", mark, {})
    prepared = await provisioner.prepare_session_create(_input(user_id="alice", mode="agent.work.normal"))
    assert writes == [(["ready"], {"tags": ["custom"]})]
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["tags"] == ["ready"] and stored["extension_data"] == {"tags": ["custom"]}
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_create_tags_respect_nested_event_policies_and_identity(creation_policy):
    from openjiuwen.core.events import Event, SessionContext

    from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagDenied, SessionTagError

    bus, provisioner, path = creation_policy

    async def policy(event, ops, next_handler):
        if event.event_input["tag"] == "reserved":
            return {"deny": "reserved"}
        return await next_handler(Event("session.tag", {**event.event_input, "tag": "canonical"}))

    async def mark(event, ops, next_handler):
        with pytest.raises(SessionTagDenied):
            await ops.session.tag("reserved")
        await ops.session.tag("alias")
        assert await ops.session.tags() == ["canonical"]
        foreign = SessionContext("created-session", metadata={"channel_id": "web", "user_id": "other"})
        with pytest.raises(SessionTagError, match="TAG_ACCESS_DENIED"):
            await bus.trigger(Event("session.tags", {}), foreign)
        return await next_handler(event)

    bus.register_event_handler("session.tag", policy, {})
    bus.register_event_handler("session.create", mark, {})
    prepared = await provisioner.prepare_session_create(_input(user_id="alice"))
    assert json.loads(path.read_text(encoding="utf-8"))["tags"] == ["canonical"]
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rewritten, expected",
    [
        ({"action": "add", "tag": "  cafe\u0301  "}, ["original", "café"]),
        ({"action": "add", "tag": " original "}, ["original"]),
        ({"action": "rename", "tag": " original ", "new_tag": " cafe\u0301 "}, ["café"]),
        ({"action": "remove", "tag": " original "}, []),
        # Core rejects an incomplete rewrite and continues with the original input.
        ({"action": "rename", "tag": "original"}, ["original", "alias"]),
    ],
)
async def test_create_normalizes_rewritten_tags_before_staging(creation_policy, rewritten, expected):
    from openjiuwen.core.events import Event, SessionContext

    from jiuwenswarm.server.runtime.session.session_tags import read_session_tags

    bus, provisioner, path = creation_policy
    results = []

    async def policy(event, ops, next_handler):
        if event.event_input["tag"] == "alias":
            return await next_handler(Event("session.tag", rewritten))
        return await next_handler(event)

    async def mark(event, ops, next_handler):
        await ops.session.tag("original")
        results.append(await ops.session.tag("alias"))
        results.append(await ops.session.tags())
        return await next_handler(event)

    bus.register_event_handler("session.tag", policy, {})
    bus.register_event_handler("session.create", mark, {})
    prepared = await provisioner.prepare_session_create(_input(user_id="alice"))
    try:
        assert results == [{"tags": expected, "changed": expected != ["original"]}, expected]
        assert json.loads(path.read_text(encoding="utf-8")).get("tags", []) == expected
        context = SessionContext(prepared.result.session_id, metadata={"channel_id": "web", "user_id": "alice"})
        assert read_session_tags(context) == expected
    finally:
        await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_cancelled_create_discards_tags_even_in_an_inherited_context(creation_policy):
    from contextvars import copy_context

    from openjiuwen.core.events import Event

    from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError

    bus, provisioner, path = creation_policy
    captured = []

    async def cancel(event, ops, next_handler):
        await ops.session.tag("temporary")
        captured.append((copy_context(), ops.session_context))
        raise asyncio.CancelledError

    bus.register_event_handler("session.create", cancel, {})
    with pytest.raises(asyncio.CancelledError):
        await provisioner.prepare_session_create(_input())
    assert not path.exists()
    context, session = captured[0]
    with pytest.raises(SessionTagError, match="TAG_SESSION_NOT_FOUND"):
        await asyncio.create_task(bus.trigger(Event("session.tags", {}), session), context=context)


@pytest.mark.asyncio
async def test_create_tags_keep_validation_and_capacity_rules(creation_policy):
    from jiuwenswarm.extensions_v2.event_types.session_tags import MAX_SESSION_TAGS, SessionTagError

    bus, provisioner, path = creation_policy
    labels = [str(n) for n in range(MAX_SESSION_TAGS)]

    async def mark(event, ops, next_handler):
        with pytest.raises(SessionTagError, match="INVALID_TAG"):
            await ops.session.tag("  ")
        for label in labels:
            await ops.session.tag(label)
        with pytest.raises(SessionTagError, match="TAG_LIMIT_EXCEEDED"):
            await ops.session.tag("overflow")
        with pytest.raises(SessionTagError, match="TAG_ALREADY_EXISTS"):
            await ops.session.tag("0", action="rename", new_tag="1")
        await ops.session.tag("0", action="rename", new_tag="first")
        return await next_handler(event)

    bus.register_event_handler("session.create", mark, {})
    prepared = await provisioner.prepare_session_create(_input())
    assert json.loads(path.read_text(encoding="utf-8"))["tags"] == ["first", *labels[1:]]
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,work_mode", [
    ("team.work.normal", "work"), ("team", "code"), ("team.code.plan", "code"),
])
async def test_team_create_hook_precedes_metadata_and_team_prepare(creation_policy, monkeypatch, mode, work_mode):
    from jiuwenswarm.agents.harness import team as team_package

    bus, provisioner, path = creation_policy
    calls = []

    async def mark(event, ops, next_handler):
        calls.append((event.event_input.mode, path.exists()))
        await ops.session.update_metadata({"review_stage": "pending"})
        await ops.session.tag("review")
        return await next_handler(event)

    class TeamManager:
        async def prepare_session_switch(self, *_args, **_kwargs):
            saved = json.loads(path.read_text(encoding="utf-8"))
            calls.append((saved["extension_data"]["review_stage"], saved["tags"]))

    monkeypatch.setattr(team_package, "get_team_manager", lambda _channel: TeamManager())
    expected_mode = "team.code.normal" if mode == "team" else mode
    bus.register_event_handler("session.create", mark, {"mode": expected_mode})
    prepared = await provisioner.prepare_session_create(_input(mode=mode, work_mode=work_mode))
    assert calls == [(expected_mode, False), ("pending", ["review"])]
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agent.plan", "code.plan", "agent.code.plan"])
async def test_create_hook_matches_code_plan_aliases(creation_policy, mode):
    bus, provisioner, _ = creation_policy
    calls = []

    async def observe(event, ops, next_handler):
        calls.append(event.event_input.mode)
        return await next_handler(event)

    bus.register_event_handler("session.create", observe, {"mode": "agent.code.plan"})
    prepared = await provisioner.prepare_session_create(_input(mode=mode, work_mode="code"))
    assert calls == ["agent.code.plan"]
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agent", "agent.work.plan", "normal"])
async def test_create_hook_runs_once_on_concurrent_retry(creation_policy, mode):
    bus, provisioner, path = creation_policy
    calls = []

    async def observe(event, ops, next_handler):
        calls.append((ops.session_context.session_id, event.event_input.work_mode))
        await asyncio.sleep(0)
        return await next_handler(event)

    bus.register_event_handler("session.create", observe, {})
    request = _input(mode=mode)
    first, retry = await asyncio.gather(
        provisioner.prepare_session_create(request), provisioner.prepare_session_create(request),
    )
    assert calls == [("created-session", "work")]
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert "extension_data" not in stored and "tags" not in stored
    await provisioner.abort_session_provision(retry)
    await provisioner.abort_session_provision(first)


@pytest.mark.asyncio
async def test_create_denial_releases_claim_without_writing(creation_policy):
    from jiuwenswarm.extensions_v2.event_types.session_create import SessionCreateDenied

    bus, provisioner, path = creation_policy

    async def deny(event, ops, next_handler):
        await ops.session.update_metadata({"stage": "pending"})
        await ops.session.tag("denied")
        assert await next_handler(event) is True
        return SessionCreateDenied("not allowed")

    handler = bus.register_event_handler("session.create", deny, {})
    with pytest.raises(SessionProvisionError, match="not allowed"):
        await provisioner.prepare_session_create(_input())
    assert not path.exists()
    assert provisioner._agent_manager.state.released == ["created-session"]
    bus.unregister_event_handler(handler)

    async def retry(event, ops, next_handler):
        assert await ops.session.tags() == []
        await ops.session.tag("temporary")
        await ops.session.tag("temporary", action="remove")
        return await next_handler(event)

    bus.register_event_handler("session.create", retry, {})
    prepared = await provisioner.prepare_session_create(_input())
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert "tags" not in stored and "extension_data" not in stored
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_app_role_create_persists_configuration_and_disables_prewarm(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    original = provisioner._agent_manager.claim_prewarmed_session
    captured = {}

    async def claim(**kwargs):
        captured.update(kwargs)
        return await original(**kwargs)

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)
    prepared = await provisioner.prepare_session_create(_input(execution_profile="app_role", role_instructions="Fisherman"))
    metadata = get_session_metadata(prepared.result.session_id)
    assert metadata["execution_profile"] == "app_role"
    assert metadata["role_instructions"] == "Fisherman"
    assert metadata["npc_session"] is True
    assert prepared.result.npc_session is True
    assert captured["prewarm_eligible"] is False
    assert prepared.result.moa_enabled is False
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_explicit_npc_marker_is_independent_of_execution_profile(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_info import to_session_info
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata, patch_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input(npc_session=True))
    session_id = prepared.result.session_id
    metadata = get_session_metadata(session_id)
    assert prepared.result.execution_profile == "default"
    assert prepared.result.npc_session is True
    assert to_session_info(metadata)["npc_session"] is True
    assert patch_session_metadata(session_id, {"npc_session": False})["npc_session"] is True
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"execution_profile": "unknown"},
    {"execution_profile": "app_role"},
    {"execution_profile": "app_role", "role_instructions": "rules", "persist_session": True},
    {"execution_profile": "app_role", "role_instructions": "rules", "role_mcp": ["*"]},
    {"execution_profile": "app_role", "role_instructions": "rules", "role_mcp": "server"},
    {"execution_profile": "app_role", "role_instructions": "rules", "mode": "team"},
    {"role_instructions": "rules", "npc_team": {"members": [{"name": "a", "role_instructions": "r"}]}},
    {"role_instructions": "rules", "role_tools": ["web_search"]},
])
async def test_invalid_role_configuration_is_rejected_before_session_claim(monkeypatch, tmp_path, overrides):
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    with pytest.raises(SessionProvisionError):
        await provisioner.prepare_session_create(_input(**overrides))
    assert "claim" not in state.events


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["weather", "app:legacy"])
async def test_app_role_fixes_selection_at_creation(monkeypatch, tmp_path, server):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata, patch_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input(
        execution_profile="app_role", role_instructions="rules",
        role_tools=["web_search", "web_search"], role_mcp=[server],
    ))
    sid = prepared.result.session_id
    patch_session_metadata(sid, {"role_selection": {"tools": ["other"]}})
    assert get_session_metadata(sid)["role_selection"] == {"tools": ["web_search"], "mcp": [server]}
    with pytest.raises(SessionProvisionError, match="conflicts"):
        await provisioner.prepare_session_create(_input(
            execution_profile="app_role", role_instructions="rules", role_mcp=["other"],
        ))


@pytest.mark.asyncio
async def test_app_role_rejects_tool_equipment_before_claim(monkeypatch, tmp_path):
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    with pytest.raises(SessionProvisionError, match="unsupported app_role tool"):
        await provisioner.prepare_session_create(_input(
            execution_profile="app_role",
            role_instructions="Chief rules.",
            role_tools=["bash"],
        ))
    assert "claim" not in state.events


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp", [None, [], ["app:news"]])
async def test_app_role_team_creates_native_roster_without_independent_sessions(monkeypatch, tmp_path, mcp):
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec

    from jiuwenswarm.agents.harness import team as team_package
    from jiuwenswarm.agents.swarm.assembly import build_app_role_team_spec
    from jiuwenswarm.runtime.app_role import validate_app_role_request
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state, target_is_team=True)
    monkeypatch.setenv("OPENJIUWEN_HOME", str(tmp_path))

    class TeamManager:
        async def prepare_session_switch(self, *_args, **_kwargs):
            state.events.append("team.prepare")

    monkeypatch.setattr(team_package, "get_team_manager", lambda _channel: TeamManager())
    from jiuwenswarm.extensions.app_market import app_mcp
    from jiuwenswarm.server.runtime.agent_adapter import interface_app_role
    from jiuwenswarm.server.runtime.agent_adapter.app_role_team_tools import attach_role_team_tools

    binding = ["instance", "", "demo"]
    selected = {"app:news"}
    monkeypatch.setattr(app_mcp, "bind_role", lambda owner, context: binding)
    monkeypatch.setattr(app_mcp, "role_defaults", lambda owner, context: {
        "app_instance": binding, "mcp": list(selected), "inherited_mcp": ["demo"],
    })
    monkeypatch.setattr(app_mcp, "allowed_defaults", lambda identity: selected)
    calls = []

    async def service(identity, name, tool=None, arguments=None):
        assert identity == binding and name == "app:news"
        if tool is None:
            return {"tools": [{"name": "latest", "inputSchema": {"type": "object", "properties": {}}}]}
        calls.append(tool)
        return {"headline": "today"}

    async def permission(name, arguments, config, session_id):
        assert session_id == prepared.result.session_id
        if name == "mcp_fetch_webpage":
            raise interface_app_role.RolePermissionError("denied")

    monkeypatch.setattr(app_mcp, "role_service", service)
    monkeypatch.setattr(interface_app_role, "_check_role_permission", permission)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input(
        execution_profile="app_role",
        role_tools=["fetch_web", "read_file", "edit_file"] if mcp != [] else [],
        role_mcp=mcp,
        role_app_instance={"instance_id": "instance", "instance_token": "secret-proof"},
        role_instructions="You are the chief.",
        mode="team",
        work_mode="code",
        npc_team={"members": [{"name": "fisherman", "role_instructions": "You are the fisherman."}]},
    ))
    metadata = get_session_metadata(prepared.result.session_id)
    assert metadata["mode"] == "team.code.normal"
    assert "npc_member_sessions" not in metadata
    validate_app_role_request(metadata, {"mode": "team"})
    with pytest.raises(ValueError, match="mode is fixed"):
        validate_app_role_request(metadata, {"mode": "agent"})

    spec = build_app_role_team_spec(
        TeamAgentSpec(team_name="npc-test", agents={"leader": DeepAgentSpec()}), metadata,
    )
    if mcp == []:
        assert not metadata.get("role_selection")
        assert all(not role.tools for role in spec.agents.values())
    else:
        assert bool(metadata["role_selection"].get("inherited_mcp")) == (mcp is None)
        round_id = "first"
        await attach_role_team_tools(spec, metadata, {}, prepared.result.session_id, lambda: round_id)
        assert "secret-proof" not in spec.model_dump_json()
        note = tmp_path / "notice.txt"
        note.write_text("hello", encoding="utf-8")
        for role in ("leader", "fisherman"):
            provider, = spec.agents[role].tools
            tools = {tool.card.name: tool for tool in provider.build(language="en", context=spec.build_context)}
            assert set(tools) == {"fetch_web", "read_file", "edit_file", "mcp_0_0_latest"}
            edit = {"file_path": str(note), "old_string": "hello", "new_string": "changed"}
            assert "error" in (await tools["edit_file"].invoke(edit)).data
            assert not (await tools["fetch_web"].invoke({"url": "https://example.org"})).success
            response = await tools["read_file"].invoke({"file_path": str(note)})
            assert "hello" in response.data["content"]
            assert (await tools["mcp_0_0_latest"].invoke({})).data == {"headline": "today"}
        round_id = "second"
        assert "error" in (await tools["edit_file"].invoke(edit)).data
        assert note.read_text(encoding="utf-8") == "hello"
        if mcp is None:
            selected.clear()
            assert not (await tools["mcp_0_0_latest"].invoke({})).success
        assert calls == ["latest", "latest"]
    assert (spec.team_mode, spec.bootstrap_mode, spec.dispatch_mode) == ("predefined", "framework", "scheduled")
    assert spec.spawn_mode == "inprocess"
    assert [member.member_name for member in spec.predefined_members] == ["fisherman"]
    assert "You are the fisherman." in spec.predefined_members[0].prompt
    member = spec.agents["fisherman"]
    assert not member.enable_sys_operation
    assert "npc-test" in member.workspace.root_path
    # #8313: an empty skills_dir list makes SkillUseRail raise
    # "skills_dir is empty" on every turn's refresh. Each app-role agent
    # scans its own workspace skills directory instead (it need not exist).
    from openjiuwen.harness.manifest.builtin_elements import SKILL_USE

    for agent_spec in (spec.agents["leader"], member):
        skill_rail = next(rail for rail in agent_spec.rails if rail.type == SKILL_USE)
        assert skill_rail.params["skills_dir"] == [str(Path(agent_spec.workspace.root_path) / "skills")]
    agent = spec.build()
    assert agent.harness.sys_operation is None
    if mcp != []:
        abilities = agent.harness.get_deep_agent().ability_manager
        assert abilities.get("read_file") is not None
        assert abilities.get("mcp_0_0_latest") is not None
        assert abilities.get("bash") is None
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_npc_team_create_cascades_member_sessions(monkeypatch, tmp_path):
    from openjiuwen.harness.tools.web import _common
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    original = provisioner._agent_manager.claim_prewarmed_session
    captured = {}

    async def claim(**kwargs):
        captured.update(kwargs)
        return await original(**kwargs)

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)
    prepared = await provisioner.prepare_session_create(_input(
        execution_profile="app_role",
        role_instructions="You are the village chief.",
        title="Village Office",
        npc_team={
            "members": [
                {"name": "fisherman", "role_instructions": "Old fisherman rules.", "title": "Island · Fisherman"},
                {"name": "merchant", "role_instructions": "Merchant rules."},
            ]
        },
    ))
    leader = get_session_metadata(prepared.result.session_id)
    assert leader["npc_team"]["members"][0]["name"] == "fisherman"
    assert "role_tools" not in leader
    bindings = leader["npc_member_sessions"]
    assert set(bindings) == {"fisherman", "merchant"}
    assert "role_tools" not in captured
    assert captured["npc_team"]["members"][0]["name"] == "fisherman"

    fisherman = get_session_metadata(bindings["fisherman"])
    merchant = get_session_metadata(bindings["merchant"])
    assert fisherman["execution_profile"] == "app_role"
    assert fisherman["role_instructions"] == "Old fisherman rules."
    assert fisherman["npc_member"] == {
        "leader_session_id": prepared.result.session_id, "name": "fisherman",
    }
    assert "role_tools" not in fisherman
    assert fisherman["project_id"] == leader["project_id"]
    assert fisherman["work_mode"] == leader["work_mode"]
    assert fisherman["persist_session"] is False
    assert fisherman["title"] == "Island · Fisherman"
    assert merchant["title"] == "Village Office · merchant"
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_npc_team_token_retry_conflict_is_rejected(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata,
        init_session_metadata,
    )

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    init_session_metadata(
        session_id="created-session",
        channel_id="web",
        title="Existing",
        mode="agent",
        execution_profile="app_role",
        role_instructions="You are the village chief.",
        npc_team={"members": [{"name": "fisherman", "role_instructions": "Old fisherman rules."}]},
    )
    with pytest.raises(SessionProvisionError, match="conflicts with the session execution profile"):
        await provisioner.prepare_session_create(_input(
            execution_profile="app_role",
            role_instructions="You are the village chief.",
            npc_team={"members": [{"name": "merchant", "role_instructions": "Different roster."}]},
        ))
    # The stored roster must be untouched by the rejected retry.
    assert get_session_metadata("created-session")["npc_team"]["members"][0]["name"] == "fisherman"


@pytest.mark.asyncio
async def test_application_create_rejects_role_instructions_before_claim(monkeypatch, tmp_path):
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    with pytest.raises(SessionProvisionError, match="role_instructions requires execution_profile='app_role'") as error:
        await provisioner.prepare_session_create(_input(
            channel_id="ag-ui",
            role_instructions="Help with the counter.",
        ))
    assert error.value.code == "BAD_REQUEST"
    assert state.events == []
    assert not (tmp_path / "created-session" / "metadata.json").exists()


@pytest.mark.asyncio
async def test_create_prepares_metadata_and_commits_kvc_after_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)

    prepared = await provisioner.prepare_session_create(_input())

    assert prepared.commit_timing is SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY
    assert prepared.state is SessionProvisionState.PREPARED
    assert prepared.result.session_id == "created-session"
    assert prepared.result.created is True
    assert (tmp_path / "created-session" / "metadata.json").is_file()
    assert state.events == [
        "claim",
        "activate:created-session",
    ]

    await provisioner.commit_session_provision(
        prepared,
        timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
        context=SessionProvisionCommitContext(foreground_scope_id="opaque-view"),
    )
    await asyncio.sleep(0)

    assert prepared.state is SessionProvisionState.COMMITTED
    await asyncio.sleep(0)
    assert provisioner._participant_registry.target("created-session") is not None
    assert state.released == []


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_opt_out", [False, True])
async def test_new_session_has_no_memory_agent_equipment(monkeypatch, tmp_path, legacy_opt_out):
    from jiuwenswarm.agents.harness.common.memory import plugin
    from jiuwenswarm.common import paths
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_equipment

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.setattr(plugin, "get_config", lambda: {"memory": {"engine": "none"}} if legacy_opt_out else {})
    monkeypatch.setattr(plugin, "is_enterprise", lambda: False)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input())
    try:
        assert not get_session_equipment(prepared.result.session_id).get("plugin_names")
        assert not (prepared.result.session_equipment or {}).get("plugin_names")
    finally:
        await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_moa_create_persists_selection_and_bypasses_normal_warm_pool(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"experimental": {"multi_model_collaboration_enabled": False}})
    monkeypatch.setattr("jiuwenswarm.server.runtime.moa_runtime.resolve_moa_settings", lambda *_: ({}, None, "fingerprint"))
    provisioner = _provisioner(state)
    original_claim = provisioner._agent_manager.claim_prewarmed_session
    claim_kwargs = {}

    async def claim(**kwargs):
        claim_kwargs.update(kwargs)
        result = await original_claim(**kwargs)
        result.session_id = "moa-created-session"
        return result

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)
    prepared = await provisioner.prepare_session_create(_input(model_selection={"type": "model_group", "id": "test-group"}, moa_enabled=False))
    assert claim_kwargs["prewarm_eligible"] is False
    assert claim_kwargs["moa_enabled"] is True
    assert prepared.result.moa_enabled is True
    assert get_session_metadata(prepared.result.session_id)["moa_enabled"] is True
    assert get_session_metadata(prepared.result.session_id)["model_selection"]["id"] == "test-group"
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_single_member_group_can_create_agent_session(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    config = {
        "models": {
            "defaults": [{
                "model_id": "member", "is_default": True,
                "model_client_config": {
                    "model_name": "member-model", "client_provider": "OpenAI",
                    "api_base": "https://example.test/v1", "api_key": "test-credential",
                },
            }],
            "groups": [{
                "model_group_id": "single-group", "enabled": True,
                "routes": [{"route_id": "primary", "model_id": "member"}],
            }],
        },
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(
        _input(model_selection={"type": "model_group", "id": "single-group"}),
    )

    assert prepared.result.created is True
    assert prepared.result.moa_enabled is True
    assert get_session_metadata(prepared.result.session_id)["model_selection"] == {
        "type": "model_group", "id": "single-group", "route_id": None,
    }
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_cron_create_replaces_deleted_model_selection(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    config = {"models": {"defaults": [{
        "model_id": "current", "is_default": True,
        "model_client_config": {"model_name": "current"},
    }]}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr("jiuwenswarm.common.model_catalog.get_config", lambda: config)
    provisioner = _provisioner(state)
    original_claim = provisioner._agent_manager.claim_prewarmed_session

    async def claim(**kwargs):
        result = await original_claim(**kwargs)
        result.session_id = "cron-created-session"
        return result

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)
    prepared = await provisioner.prepare_session_create(_input(
        cron_id="cron-job", model_selection={"type": "model", "id": "deleted"},
    ))
    assert get_session_metadata(prepared.result.session_id)["model_selection"]["id"] == "current"
    await provisioner.abort_session_provision(prepared)


@pytest.mark.parametrize("mode, work_mode", [("agent", "work"), ("code", "code")])
@pytest.mark.asyncio
async def test_moa_creation_without_jev_keeps_the_selected_model_group(monkeypatch, tmp_path, mode, work_mode):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    config = {"models": {
        "defaults": [{
            "model_id": f"member-{index}", "is_default": index == 0,
            "model_client_config": {
                "model_name": f"member-model-{index}", "client_provider": "OpenAI",
                "api_base": "https://example.test/v1", "api_key": "fixture-credential",
            },
        } for index in range(2)],
        "groups": [{
            "model_group_id": "test-group", "enabled": True,
            "routes": [{"route_id": f"route-{index}", "model_id": f"member-{index}"} for index in range(2)],
        }],
    }}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    provisioner = _provisioner(state)
    selection = {"type": "model_group", "id": "test-group"}
    prepared = await provisioner.prepare_session_create(_input(
        mode=mode, work_mode=work_mode, model_selection=selection,
    ))
    try:
        assert prepared.result.created is True
        assert prepared.result.moa_enabled is True
        assert get_session_metadata(prepared.result.session_id)["model_selection"] == {
            **selection, "route_id": None,
        }
    finally:
        await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_team_prepare_finishes_before_create_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.agents.harness import team as team_package

    state = _State()
    _install_product_hooks(
        monkeypatch,
        tmp_path,
        state,
        target_is_team=True,
    )

    class TeamManager:
        async def prepare_session_switch(self, *_args: Any, **_kwargs: Any) -> None:
            state.events.append("team.prepare")

    monkeypatch.setattr(
        team_package, "get_team_manager", lambda _channel: TeamManager()
    )

    prepared = await _provisioner(state).prepare_session_create(
        _input(mode="team", team_hint=True)
    )

    assert state.events[-1:] == ["team.prepare"]
    assert prepared.state is SessionProvisionState.PREPARED


@pytest.mark.asyncio
async def test_create_code_team_keeps_canonical_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """创建链路保留 canonical 元数据，不全局回显请求中的旧 mode。"""
    from jiuwenswarm.agents.harness import team as team_package
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata,
    )

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state, target_is_team=True)

    class TeamManager:
        async def prepare_session_switch(self, *_args: Any, **_kwargs: Any) -> None:
            state.events.append("team.prepare")

    monkeypatch.setattr(
        team_package, "get_team_manager", lambda _channel: TeamManager()
    )

    prepared = await _provisioner(state).prepare_session_create(
        _input(mode="team", work_mode="code")
    )

    assert prepared.state is SessionProvisionState.PREPARED
    meta = get_session_metadata("created-session")
    assert meta["mode"] == "team.code.normal"
    assert "wire_mode" not in meta


@pytest.mark.asyncio
async def test_team_hint_triggers_prepare_when_mode_is_agent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.agents.harness import team as team_package

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)

    class TeamManager:
        async def prepare_session_switch(self, *_args: Any, **_kwargs: Any) -> None:
            state.events.append("team.prepare")

    monkeypatch.setattr(
        team_package, "get_team_manager", lambda _channel: TeamManager()
    )

    prepared = await _provisioner(state).prepare_session_create(
        _input(mode="agent", team_hint=True)
    )

    assert "team.prepare" in state.events
    assert prepared.result.canonical_mode == "agent"


@pytest.mark.asyncio
async def test_successful_context_team_flag_overrides_request_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.agents.harness import team as team_package

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)

    class TeamManager:
        async def prepare_session_switch(self, *_args: Any, **_kwargs: Any) -> None:
            state.events.append("team.prepare")

    monkeypatch.setattr(
        team_package, "get_team_manager", lambda _channel: TeamManager()
    )

    prepared = await _provisioner(state).prepare_session_create(
        _input(mode="agent", team_hint=True)
    )

    assert prepared.state is SessionProvisionState.PREPARED
    assert "team.prepare" in state.events


@pytest.mark.asyncio
async def test_unavailable_context_does_not_infer_previous_team_from_hint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.agents.harness import team as team_package

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(
        team_package,
        "get_team_manager",
        lambda _channel: (_ for _ in ()).throw(
            AssertionError("legacy fallback does not infer previous Team")
        ),
    )

    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input(previous_mode="team"))

    assert prepared.state is SessionProvisionState.PREPARED
    await provisioner.abort_session_provision(prepared)


@pytest.mark.asyncio
async def test_explicit_new_tui_id_always_runs_project_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.server.runtime.session import project_store

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    calls: list[dict[str, Any]] = []

    def find_project(params: dict[str, Any]) -> None:
        calls.append(params.copy())
        return None

    monkeypatch.setattr(
        project_store,
        "find_or_create_code_project_for_tui_params",
        find_project,
    )

    with pytest.raises(SessionProvisionError):
        await _provisioner(state).prepare_session_create(
            _input(
                channel_id="tui",
                requested_session_id="explicit-project",
                create_token="",
                project_id="already-supplied",
                project_dir=str(tmp_path),
                cwd=str(tmp_path),
                work_mode="code",
            )
        )

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_non_explicit_tui_with_project_id_skips_project_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.server.runtime.session import project_store

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(
        project_store,
        "find_or_create_code_project_for_tui_params",
        lambda _params: (_ for _ in ()).throw(
            AssertionError("existing project_id must skip project creation")
        ),
    )
    monkeypatch.setattr(
        project_store,
        "resolve_session_project_binding",
        lambda project_id, project_dir: (project_id, project_dir, None, None),
    )
    monkeypatch.setattr(
        project_store,
        "get_project_by_id",
        # lifecycle.guard 在会话创建准入时读取 hidden（项目归档屏障）。
        lambda _project_id, cache_bust=True: SimpleNamespace(
            work_mode="code", hidden=False, project_dir=str(tmp_path),
        ),
    )

    prepared = await _provisioner(state).prepare_session_create(
        _input(
            channel_id="tui",
            project_id="existing-project",
            project_dir=str(tmp_path),
            cwd=str(tmp_path),
            work_mode="code",
        )
    )

    assert prepared.result.project_id == "existing-project"


def test_projectless_workspace_only_accepts_path_values_as_directories() -> None:
    class StringLike:
        def __str__(self) -> str:
            return "D:/not-a-real-input-type"

    assert RuntimeSessionProvisioner._uses_projectless_workspace(
        {"mode": "agent", "project_dir": StringLike()},
        "tui",
    )
    assert not RuntimeSessionProvisioner._uses_projectless_workspace(
        {"mode": "agent", "project_dir": "D:/workspace"},
        "tui",
    )


@pytest.mark.asyncio
async def test_abort_before_delivery_releases_claim_without_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input())

    await provisioner.abort_session_provision(prepared)
    await provisioner.abort_session_provision(prepared)

    assert prepared.state is SessionProvisionState.ABORTED
    assert state.released == ["created-session"]
    assert "kvc.dispatch" not in state.events


@pytest.mark.asyncio
async def test_after_delivery_commit_does_not_wait_for_slow_kvc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_dispatch(**_kwargs: Any) -> None:
        state.events.append("kvc.dispatch")
        entered.set()
        await release.wait()

    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input())

    await asyncio.wait_for(
        provisioner.commit_session_provision(
            prepared,
            timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
        ),
        timeout=0.2,
    )

    assert prepared.state is SessionProvisionState.COMMITTED
    await asyncio.sleep(0)
    assert provisioner._participant_registry.target("created-session") is not None
    await asyncio.wait_for(provisioner.close_background_tasks(), timeout=0.2)
    assert not provisioner._background_create_kvc_tasks


@pytest.mark.asyncio
async def test_after_delivery_kvc_failure_is_logged_and_drained(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    import jiuwenswarm.runtime.session_provisioner as provisioner_module

    state = _State()
    failure = RuntimeError("kvc failed")
    warnings: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(
        provisioner_module.logger,
        "warning",
        lambda *args, **kwargs: warnings.append((args, kwargs)),
    )
    _install_product_hooks(
        monkeypatch,
        tmp_path,
        state,
        dispatch_error=failure,
    )
    provisioner = _provisioner(state)
    prepared = await provisioner.prepare_session_create(_input())

    await provisioner.commit_session_provision(
        prepared,
        timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
    )
    for _ in range(3):
        await asyncio.sleep(0)

    assert prepared.state is SessionProvisionState.COMMITTED
    assert not provisioner._background_create_kvc_tasks
    assert warnings == []
    assert provisioner._participant_registry.target("created-session") is not None
    await provisioner.close_background_tasks()


@pytest.mark.asyncio
async def test_token_retry_uses_one_snapshot_for_permission_and_equipment(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    first = await provisioner.prepare_session_create(_input())
    await provisioner.abort_session_provision(first)
    reads = []
    original = session_metadata.get_session_metadata

    def read(session_id, *, cache_bust=False):
        reads.append(session_id)
        return original(session_id, cache_bust=cache_bust)

    monkeypatch.setattr(session_metadata, "get_session_metadata", read)
    retry = await provisioner.prepare_session_create(_input())
    try:
        assert not retry.result.created
        assert retry.result.permission_selection == first.result.permission_selection
        assert retry.result.session_equipment == first.result.session_equipment
        assert reads == ["created-session"]
    finally:
        await provisioner.abort_session_provision(retry)


@pytest.mark.asyncio
async def test_prepare_failure_compensates_claim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)

    def fail_metadata(**_kwargs: Any) -> None:
        raise RuntimeError("metadata failed")

    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(session_metadata, "init_session_metadata", fail_metadata)

    with pytest.raises(RuntimeError, match="metadata failed"):
        await _provisioner(state).prepare_session_create(_input())

    assert state.released == ["created-session"]


@pytest.mark.asyncio
async def test_prepare_cancellation_preserves_same_object_and_releases_claim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    cancellation = asyncio.CancelledError("create cancelled")

    from jiuwenswarm.server.runtime.session import session_metadata

    def cancel_metadata(**_kwargs: Any) -> None:
        raise cancellation

    monkeypatch.setattr(session_metadata, "init_session_metadata", cancel_metadata)

    with pytest.raises(asyncio.CancelledError) as captured:
        await _provisioner(state).prepare_session_create(_input())

    assert captured.value is cancellation
    assert state.released == ["created-session"]


@pytest.mark.asyncio
async def test_compensation_error_does_not_mask_prepare_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    primary = RuntimeError("metadata failed")

    from jiuwenswarm.server.runtime.session import session_metadata

    def fail_metadata(**_kwargs: Any) -> None:
        raise primary

    async def fail_release(_session_id: str) -> None:
        raise RuntimeError("claim cleanup failed")

    manager = _Manager(state)
    monkeypatch.setattr(session_metadata, "init_session_metadata", fail_metadata)
    monkeypatch.setattr(manager, "release_session_prewarm_claim", fail_release)
    provisioner = RuntimeSessionProvisioner(
        agent_manager=cast(Any, manager),
        plan_controller=cast(Any, _PlanController()),
    )

    with pytest.raises(RuntimeError) as captured:
        await provisioner.prepare_session_create(_input())

    assert captured.value is primary


@pytest.mark.asyncio
async def test_explicit_id_prepare_failure_preserves_error_and_releases_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    primary = RuntimeError("owner prepare failed")
    provisioner = _provisioner(state)

    async def fail_owner(**_kwargs: Any) -> Any:
        raise primary

    monkeypatch.setattr(provisioner, "_prepare_create_owner", fail_owner)

    with pytest.raises(RuntimeError) as captured:
        await provisioner.prepare_session_create(
            _input(
                channel_id="tui",
                requested_session_id="explicit-failure",
                create_token="",
                work_mode="code",
            )
        )

    assert captured.value is primary
    lock = provisioner._external_create_locks.get("explicit-failure")
    assert lock is None or not lock.locked()


@pytest.mark.asyncio
async def test_tui_explicit_id_bypasses_claim_and_lock_releases_on_abort(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    explicit = _input(
        channel_id="tui",
        requested_session_id="explicit-session",
        create_token="",
        work_mode="code",
    )

    prepared = await provisioner.prepare_session_create(explicit)
    lock = provisioner._external_create_locks["explicit-session"]
    assert lock.locked()
    assert prepared.result.explicit_id_compatibility is True
    assert prepared.result.prewarm_status == "bypassed"
    assert "claim" not in state.events

    await provisioner.abort_session_provision(prepared)
    assert not lock.locked()


@pytest.mark.asyncio
async def test_explicit_tui_id_is_serialized_across_runtime_instances(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    first = _provisioner(state)
    second = _provisioner(state)
    explicit = _input(
        channel_id="tui",
        requested_session_id="shared-explicit-session",
        create_token="",
        work_mode="code",
        model_mode="manual",
        model_selection={"type": "model", "id": "original"},
    )

    first_prepared = await first.prepare_session_create(explicit)
    updated = replace(explicit, model_mode="auto", model_selection={"type": "model", "id": "updated"})
    second_prepare = asyncio.create_task(second.prepare_session_create(updated))
    await asyncio.sleep(0)
    assert not second_prepare.done()

    await first.abort_session_provision(first_prepared)
    second_prepared = await asyncio.wait_for(second_prepare, timeout=0.2)
    assert second_prepared.result.created is False
    metadata = get_session_metadata("shared-explicit-session", cache_bust=True)
    assert metadata["model_mode"] == "auto"
    assert metadata["model_selection"]["id"] == "updated"
    await second.abort_session_provision(second_prepared)


@pytest.mark.asyncio
async def test_runtime_create_barrier_and_pending_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    runtime = _runtime(state)

    with pytest.raises(RuntimeStateError, match="runtime is not started"):
        await runtime.prepare_session_create(_input())

    await runtime.start()
    prepared = await runtime.prepare_session_create(_input())
    with pytest.raises(
        RuntimeStateError,
        match="runtime has unfinished session provisions",
    ):
        await runtime.close()

    await runtime.abort_session_provision(prepared)
    await runtime.close()
    assert runtime.closed is True


@pytest.mark.asyncio
async def test_non_tui_explicit_id_and_missing_token_keep_legacy_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)

    with pytest.raises(SessionProvisionError) as explicit_error:
        await provisioner.prepare_session_create(
            _input(requested_session_id="not-allowed")
        )
    assert explicit_error.value.code is None

    with pytest.raises(
        SessionProvisionError, match="create_token is required"
    ) as token:
        await provisioner.prepare_session_create(_input(create_token=""))
    assert token.value.code is None


@pytest.mark.asyncio
async def test_project_work_mode_mismatch_keeps_exact_legacy_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from jiuwenswarm.server.runtime.session import project_store

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(
        project_store,
        "resolve_session_project_binding",
        lambda _project_id, _project_dir: (
            "project-1",
            str(tmp_path),
            None,
            None,
        ),
    )
    monkeypatch.setattr(
        project_store,
        "get_project_by_id",
        lambda _project_id, *, cache_bust: project_store.Project(
            project_id="project-1", name="code", project_dir=str(tmp_path), work_mode="code",
        ),
    )

    with pytest.raises(SessionProvisionError) as captured:
        await _provisioner(state).prepare_session_create(
            _input(
                project_id="project-1",
                project_dir=str(tmp_path),
                work_mode="work",
                work_mode_explicit=True,
            )
        )

    assert captured.value.code == "BAD_REQUEST"
    assert str(captured.value) == (
        f"work_mode mismatch: project is 'code'{' ' * 37}but request specified 'work'"
    )


@pytest.mark.asyncio
async def test_application_create_rejects_team_before_creation(monkeypatch, tmp_path):
    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    with pytest.raises(SessionProvisionError, match="ordinary Work"):
        await provisioner.prepare_session_create(_input(channel_id="ag-ui", is_swarm=True))


@pytest.mark.asyncio
@pytest.mark.parametrize("model_mode", ["auto", "manual"])
async def test_create_persists_model_mode_with_selection(monkeypatch, tmp_path, model_mode):
    from jiuwenswarm.server.runtime.session import session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    provisioner = _provisioner(state)
    published = []
    original_replace = session_metadata._atomic_replace

    def replace(source, destination, **kwargs):
        if destination.name == "metadata.json":
            published.append(json.loads(source.read_text(encoding="utf-8")))
        return original_replace(source, destination, **kwargs)

    monkeypatch.setattr(session_metadata, "_atomic_replace", replace)
    prepared = await provisioner.prepare_session_create(_input(
        model_mode=model_mode, model_selection={"type": "model", "id": "chosen-model"},
    ))
    assert published[0]["model_mode"] == model_mode
    assert published[0]["model_selection"]["id"] == "chosen-model"
    metadata = session_metadata.get_session_metadata(prepared.result.session_id, cache_bust=True)
    assert metadata["model_mode"] == model_mode
    assert metadata["model_selection"]["id"] == "chosen-model"
    await provisioner.abort_session_provision(prepared)


@pytest.mark.parametrize("params", [
    {"model_mode": "default", "model_selection": {"type": "model", "id": "chosen"}},
    {"model_mode": "auto"},
    {"model_mode": "auto", "model_selection": {"type": "model_group", "id": "group"}},
])
def test_create_rejects_invalid_model_policy(params):
    with pytest.raises(SessionProvisionError, match="model_mode"):
        _input(**params)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["automatic", "full_access"])
async def test_instruction_project_binds_staging_and_is_hidden_after_run(monkeypatch, tmp_path, profile):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions.app_market.instructions import InstructionError, run_instructions
    from jiuwenswarm.server.runtime.gateway_adapter.project_adapter import _create_project, _remove_project
    from jiuwenswarm.server.runtime.session import project_store, session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(project_store, "get_agent_root_dir", lambda: tmp_path)
    project_store.invalidate_cache()
    provisioner = _provisioner(state)
    stage = tmp_path / "stage"
    stage.mkdir()
    projects = []

    async def request(method, params):
        if method == ReqMethod.PROJECT_CREATE:
            created, error, _ = _create_project(params, "web")
            assert not error
            projects.append(created["project_id"])
            return True, created
        if method == ReqMethod.PROJECT_REMOVE:
            hidden, error, _ = _remove_project(params)
            assert not error
            return True, hidden
        if method == ReqMethod.SESSION_CREATE:
            prepared = await provisioner.prepare_session_create(_input(**params))
            await provisioner.commit_session_provision(
                prepared, timing=prepared.commit_timing,
                context=SessionProvisionCommitContext(foreground_scope_id="stage-test"),
            )
            result = prepared.result
            assert result.permission_selection["profile"] == "full_access"
            return True, {
                "session_id": result.session_id, "projectId": result.project_id, "projectDir": result.project_dir,
                "permission_selection": {"profile": profile},
            }
        if method == ReqMethod.CHAT_CANCEL:
            return True, {}
        assert profile == "full_access"
        assert method == ReqMethod.CHAT_SEND
        metadata = session_metadata.get_session_metadata(params["session_id"], cache_bust=True)
        assert metadata["project_id"] == projects[0]
        assert Path(metadata["project_dir"]) == stage
        return True, {"content": "APP_OPERATION_OK"}

    try:
        if profile == "full_access":
            await run_instructions(request, stage, stage, "Install")
        else:
            with pytest.raises(InstructionError, match="instruction_approval_required"):
                await run_instructions(request, stage, stage, "Install")
        assert project_store.get_project_by_id(projects[0], cache_bust=True).hidden
    finally:
        project_store.invalidate_cache()


@pytest.mark.asyncio
async def test_web_project_roots_survive_promotion_and_cold_restore(monkeypatch, tmp_path):
    from pathlib import Path
    from xml.etree import ElementTree

    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
    from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager

    from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import RuntimePromptRail
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.gateway_adapter.project_adapter import _create_project, _rename_project
    from jiuwenswarm.server.runtime.session import project_store, session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    monkeypatch.setattr(project_store, "get_agent_root_dir", lambda: tmp_path)
    project_store.invalidate_cache()
    monkeypatch.setattr(interface, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface, "get_memory_mode", lambda _config: "disabled")
    a, b = (str(tmp_path / name) for name in ("orders&api", "orders-web"))
    for path in (a, b):
        folder = Path(path)
        folder.mkdir()
        (folder / "AGENTS.md").write_text(folder.name, encoding="utf-8")

    created, error, _ = _create_project({"name": "orders", "project_dir": a, "additional_dirs": [a, b, b]}, "web")
    assert not error
    pid = created["project_id"]
    provisioner = _provisioner(state)
    ids = iter(("workspace-before", "workspace-after"))

    async def claim(**_kwargs):
        return SimpleNamespace(session_id=next(ids), prewarm_hit=False, prewarm_status="new")

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)

    async def new_chat():
        prepared = await provisioner.prepare_session_create(_input(project_id=pid))
        await provisioner.commit_session_provision(
            prepared, timing=prepared.commit_timing,
            context=SessionProvisionCommitContext(foreground_scope_id="project-test"),
        )
        return prepared.result.session_id

    before = await new_chat()
    project = project_store.get_project_by_id(pid)
    revision = project.edit_revision
    project_store.update_project_git(project)
    project_store.set_project_pinned(pid, True)
    edit = {"project_id": pid, "name": "orders", "expected_revision": revision,
            "project_dir": b, "additional_dirs": [a]}
    assert _rename_project(edit)[1] is None
    assert _rename_project(edit)[2] == "PROJECT_REVISION_CONFLICT"
    after = await new_chat()

    for sid, primary, other in ((before, a, b), (after, b, a)):
        session_metadata.remove_session_metadata_cache(sid)
        metadata = session_metadata.get_session_metadata(sid, cache_bust=True)
        assert metadata["workspace_snapshot"] == {"cwd": primary, "workspace_roots": [primary, other]}
        request = AgentRequest(
            request_id=sid, session_id=sid, channel_id="web",
            params={"query": "hello", "project_dir": other, "cwd": other, "trusted_dirs": [other]},
        )
        inputs, _, turn = interface.JiuWenSwarm().build_inputs(request)
        assert inputs["project_dir"] == inputs["cwd"] == primary
        assert inputs["trusted_dirs"] == [other]
        assert "trusted_dirs" not in turn.render()
        rail = RuntimePromptRail(channel="web")
        attachments = PromptAttachmentManager()
        agent = SimpleNamespace(config=SimpleNamespace(model_name="test"), prompt_attachment_manager=attachments)
        rail.init(agent)
        rail.set_runtime_paths(cwd=inputs["cwd"], project_dir=inputs["project_dir"])
        rail.set_trusted_dirs(inputs["trusted_dirs"])
        ctx = AgentCallbackContext(agent=agent, session=SimpleNamespace(get_session_id=lambda: sid))
        await rail.before_model_call(ctx)
        rendered = attachments.render(await attachments.collect_for_session(sid))
        start = rendered.index("<environment_context>")
        end = rendered.index("</environment_context>", start) + len("</environment_context>")
        env = ElementTree.fromstring(rendered[start:end])
        assert env.findtext("cwd") == primary
        assert [root.text for root in env.findall("filesystem/workspace_roots/root")] == [primary, other]
        assert f"# Project instructions (AGENTS.md)\n\n{Path(primary).name}" in rendered


@pytest.mark.asyncio
async def test_failover_create_persists_intent_and_bypasses_warm_pool(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    config = {"models": {
        "defaults": [{
            "model_id": f"member-{index}", "is_default": index == 0,
            "model_client_config": {
                "model_name": f"member-model-{index}", "client_provider": "OpenAI",
                "api_base": "https://example.test/v1", "api_key": "fixture-credential",
            },
        } for index in range(2)],
        "groups": [{
            "model_group_id": "failover-group", "enabled": True,
            "routes": [{"route_id": f"route-{index}", "model_id": f"member-{index}"}
                       for index in range(2)],
        }],
    }}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    provisioner = _provisioner(state)
    original_claim = provisioner._agent_manager.claim_prewarmed_session
    claim_kwargs = {}

    async def claim(**kwargs):
        claim_kwargs.update(kwargs)
        return await original_claim(**kwargs)

    monkeypatch.setattr(provisioner._agent_manager, "claim_prewarmed_session", claim)
    prepared = await provisioner.prepare_session_create(_input(
        model_selection={"type": "model_group", "id": "failover-group"},
        moa_model_enabled=False,
    ))
    try:
        assert claim_kwargs["prewarm_eligible"] is False
        assert prepared.result.moa_enabled is False
        assert prepared.result.moa_model_enabled is False
        metadata = get_session_metadata(prepared.result.session_id)
        assert metadata["moa_enabled"] is False
        assert metadata["moa_model_enabled"] is False
        assert metadata["model_selection"]["id"] == "failover-group"
    finally:
        await provisioner.abort_session_provision(prepared)


@pytest.mark.parametrize("value", ["false", 0, None])
def test_session_create_input_validates_moa_model_enabled(value):
    if value is None:
        assert SessionCreateInput(channel_id="web").moa_model_enabled is None
    else:
        with pytest.raises(TypeError, match="moa_model_enabled"):
            SessionCreateInput(channel_id="web", moa_model_enabled=value)


@pytest.mark.asyncio
async def test_app_role_market_binding_validates_instance_without_persisting_token(monkeypatch, tmp_path):
    import hashlib
    import os

    from jiuwenswarm.extensions.app_market import app_mcp
    from jiuwenswarm.extensions.app_market.app_market.models import AppInstance, AppManifest
    from jiuwenswarm.extensions.app_market.app_market.storage import MarketStorage
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    state = _State()
    _install_product_hooks(monkeypatch, tmp_path, state)
    storage = MarketStorage(str(tmp_path / "market"))
    monkeypatch.setattr(app_mcp, "_storage", lambda: storage)
    storage.save_manifest("report", AppManifest("report", "Report", "1", "managed", work_dir=str(tmp_path)))
    storage.save_instance(AppInstance(
        "current", "report", state="running", pid=os.getpid(), work_dir=str(tmp_path),
        instance_token_digest=hashlib.sha256(b"secret-proof").hexdigest(),
    ))
    provisioner = _provisioner(state)

    def role_input(token):
        return _input(
            execution_profile="app_role", role_instructions="rules", role_mcp=["app:ledger"],
            role_app_instance={"instance_id": "current", "instance_token": token},
        )

    with pytest.raises(SessionProvisionError):
        await provisioner.prepare_session_create(role_input("bad"))
    prepared = await provisioner.prepare_session_create(role_input("secret-proof"))
    metadata = get_session_metadata(prepared.result.session_id)
    assert metadata["role_selection"] == {"mcp": ["app:ledger"], "app_instance": ["current", "", "report"]}
    assert "secret-proof" not in str(metadata)
