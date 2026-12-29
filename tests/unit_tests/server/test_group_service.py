"""Group API semantics with real package compilation and controlled runtimes."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.agent_teams.schema.blueprint import LeaderSpec, TeamAgentSpec
from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec, RailSpec
from openjiuwen.agent_teams.schema.team import MemberOpResult
from openjiuwen.agent_teams.schema.status import MemberMode
from openjiuwen.agent_teams.paths import (
    set_task_openjiuwen_home,
    reset_task_openjiuwen_home,
)
from openjiuwen.agent_teams.group_chat.conversation import GroupConversationLog
from openjiuwen.agent_teams.schema.conversation import ConversationMessage
from jiuwenswarm.agents.swarm.group_chat import (
    assemble_group_members,
    GROUP_MEMBER_TEMPLATE,
    GroupMemberTemplateRail,
)
from jiuwenswarm.runtime.session_provisioner import SessionProvisionState
from jiuwenswarm.server.runtime import group_service as gs
from tests.agents.swarm.agent_group_fixtures import _minimal_group


@pytest.fixture
def service(tmp_path, monkeypatch):
    from jiuwenswarm.agents.swarm import group_chat

    monkeypatch.setattr(
        group_chat, "enabled_group_cli_kinds", lambda: {"claude", "codex"}
    )
    from jiuwenswarm.server.runtime import extension_package_manager as packages

    monkeypatch.setattr(gs, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(gs, "update_session_metadata", Mock())
    monkeypatch.setattr(gs.lifecycle, "guard", Mock())
    monkeypatch.setattr(
        packages, "resolve_agent_group_dir", lambda _: _minimal_group(tmp_path)
    )
    monkeypatch.setattr(
        packages,
        "resolve_agent_template_dir",
        lambda _: _minimal_group(tmp_path) / "agents" / "leader",
    )
    home = set_task_openjiuwen_home(tmp_path / "core")
    locks = {}

    async def compile_spec(session_id, *, request_metadata, **kwargs):
        spec = TeamAgentSpec(
            agents={"leader": DeepAgentSpec(), "teammate": DeepAgentSpec()},
            team_name=f"team-{session_id}",
            leader=LeaderSpec(member_name="host"),
        )
        assemble_group_members(spec, request_metadata["group_members"])
        spec.agents["teammate"].rails = [
            RailSpec(type=GROUP_MEMBER_TEMPLATE, params={"initial_names": []})
        ]
        return spec

    manager = SimpleNamespace(
        get_swarm_enriched_team_spec=AsyncMock(side_effect=compile_spec),
        get_startup_lock=lambda sid: locks.setdefault(sid, asyncio.Lock()),
        stop_session_runtime=AsyncMock(),
    )

    async def prepare(input):
        return SimpleNamespace(
            state=SessionProvisionState.PREPARED,
            result=SimpleNamespace(
                session_id=f"group-{input.create_token}",
                canonical_mode="team",
                project_dir="",
            ),
        )

    runtime = SimpleNamespace(
        start=AsyncMock(),
        prepare_session_create=AsyncMock(side_effect=prepare),
        abort_session_provision=AsyncMock(),
        commit_session_provision=AsyncMock(),
        delete_session=AsyncMock(return_value=SimpleNamespace(ok=True)),
    )
    resolver = AsyncMock(return_value=None)
    result = gs.GroupService(
        runtime, manager_factory=lambda _: manager, backend_resolver=resolver
    )
    result.test_manager = manager
    try:
        yield result
    finally:
        reset_task_openjiuwen_home(home)


async def create(service, token="one", **params):
    info, _, _ = await service.prepare_create(
        {"name": "Research", "create_token": token, **params},
        user_id="owner",
        channel_id="web",
        request_id="request",
    )
    return info


@pytest.mark.asyncio
async def test_colleague_create_and_add_retries_keep_the_original_request(
    service, monkeypatch
):
    from jiuwenswarm.server.jiuwenmate.service import PersistentAgentService

    colleague = SimpleNamespace(
        name="Authoritative name",
        description="Profile",
        enabled=True,
        avatar_url="",
        category="custom",
        is_default=False,
    )
    monkeypatch.setattr(
        PersistentAgentService,
        "create_default",
        lambda: SimpleNamespace(get_colleague=lambda *_: colleague),
    )
    first = {"kind": "colleague", "id": "one", "member_name": "assistant"}
    group = await create(service, members=[dict(first)])
    assert group["members"][0]["display_name"] == colleague.name
    assert await create(service, members=[dict(first)]) == group
    with pytest.raises(gs.GroupError, match="different group"):
        await create(service, members=[{**first, "id": "different"}])

    second = {
        "kind": "colleague",
        "id": "two",
        "member_name": "reviewer",
        "display_name": "Old",
    }
    args = {"user_id": "owner", "channel_id": "web", "request_id": "add"}
    response = await service.add_member(
        group["group_id"], {"member": dict(second)}, **args
    )
    assert response["member"]["display_name"] == colleague.name
    assert (
        await service.add_member(group["group_id"], {"member": dict(second)}, **args)
        == response
    )
    persisted = gs.read_group(group["group_id"])
    assert persisted["receipts"]["add"] == second
    with pytest.raises(gs.GroupError, match="different member"):
        await service.add_member(
            group["group_id"], {"member": {**second, "id": "different"}}, **args
        )


@pytest.mark.asyncio
async def test_create_list_update_and_owner_isolation(service):
    group = await create(service)
    assert not {"compiled", "user_id", "receipts"} & group.keys()
    assert group["members"] == []
    assert service.list({}, user_id="owner", channel_id="web")["total"] == 1
    assert service.list({}, user_id="other", channel_id="web")["total"] == 0
    for user, channel in [("other", "web"), ("owner", "tui")]:
        with pytest.raises(gs.GroupError, match="not found"):
            service.get(group["group_id"], user_id=user, channel_id=channel)
    changed = await service.update(
        group["group_id"],
        {"name": "Updated", "description": "New"},
        user_id="owner",
        channel_id="web",
    )
    assert changed["name"] == "Updated"
    assert changed["description"] == "New"
    with pytest.raises(gs.GroupError, match="only accepts"):
        await service.update(
            group["group_id"], {"members": []}, user_id="owner", channel_id="web"
        )


async def test_swarmchat_discovers_group_after_slow_creation_without_parent_mtime_change(
    service,
    tmp_path,
    monkeypatch,
):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    sessions = gs.get_agent_sessions_dir()
    group_id = "group-slow"
    (sessions / group_id).mkdir(parents=True)
    parent_mtime = sessions.stat().st_mtime_ns
    monkeypatch.setattr(module, "get_agent_sessions_dir", gs.get_agent_sessions_dir)
    read = Mock(wraps=gs.read_group)
    monkeypatch.setattr(module, "read_group", read)
    manager = SimpleNamespace(
        db_path=tmp_path / "agents.sqlite3", reconcile_swarmchat_requests=AsyncMock()
    )
    bridge = module.ColleagueGroupBridge(manager)
    try:
        for _ in range(5):
            await bridge.catch_up()
        read.assert_not_called()

        assert (await create(service, token="slow"))["group_id"] == group_id
        assert sessions.stat().st_mtime_ns == parent_mtime
        await bridge.catch_up()
        read.assert_called_once_with(group_id)
    finally:
        await bridge.aclose()


@pytest.mark.asyncio
async def test_create_retry_conflict_and_invalid_definition(service):
    first = await create(service)
    assert await create(service) == first
    with pytest.raises(gs.GroupError, match="different group"):
        await create(service, name="Other")
    with pytest.raises(ValueError):
        await create(
            service, token="bad", members=[{"kind": "bad", "member_name": "one"}]
        )
    service.runtime.abort_session_provision.assert_awaited()
    assert gs.read_group("group-bad") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["agent_template", "agent_group"])
async def test_add_offline_and_restore_compiled_capabilities(service, kind):
    group = await create(service)
    member = {"kind": kind, "id": "group", "member_name": "research"}
    args = {"user_id": "owner", "channel_id": "web", "request_id": "add-1"}
    result = await service.add_member(group["group_id"], {"member": member}, **args)
    assert result["event_type"] == "group.member.added"
    assert (
        await service.add_member(group["group_id"], {"member": member}, **args)
        == result
    )
    state = gs.read_group(group["group_id"])
    assert state["members"] == [member]
    compiled = state["compiled"]["research"]
    assert "Leader rules" in compiled["member"]["prompt"]
    assert bool(
        [
            t
            for t in compiled["template"]["tools"]
            if t["type"] == "swarm.group_run_team"
        ]
    ) == (kind == "agent_group")
    rail = GroupMemberTemplateRail(
        SimpleNamespace(session_id=group["group_id"], member_name="research"), set()
    )
    agent = SimpleNamespace(load_agent_template_spec=AsyncMock())
    await rail.before_invoke(SimpleNamespace(agent=agent))
    await rail.before_invoke(SimpleNamespace(agent=agent))
    agent.load_agent_template_spec.assert_awaited_once()


def live_backend():
    registered = set()

    async def register(**params):
        registered.add(params["member_name"])
        return MemberOpResult.success()

    async def get(name, team):
        return object() if name in registered else None

    return SimpleNamespace(
        conversation_mode="group_chat",
        team_name="team-group-one",
        leader_member_name="host",
        allocate_model=Mock(return_value=None),
        teammate_mode=MemberMode.BUILD_MODE,
        db=SimpleNamespace(
            initialize=AsyncMock(),
            team=SimpleNamespace(get_team=AsyncMock(return_value=object())),
            member=SimpleNamespace(get_member=AsyncMock(side_effect=get)),
        ),
        spawn_member=AsyncMock(side_effect=register),
        message_manager=SimpleNamespace(send_message=AsyncMock()),
        group_chat_spec=SimpleNamespace(
            agents={
                "teammate": SimpleNamespace(
                    rails=[
                        RailSpec(
                            type=GROUP_MEMBER_TEMPLATE, params={"initial_names": []}
                        )
                    ]
                )
            }
        ),
    )


@pytest.mark.asyncio
async def test_live_add_registers_and_notifies_once_without_mutating_spec(service):
    group = await create(service)
    backend = live_backend()
    service.backend_resolver.return_value = backend
    member = {"kind": "agent_group", "id": "group", "member_name": "research"}
    original = backend.group_chat_spec
    for _ in range(2):
        await service.add_member(
            group["group_id"],
            {"member": member},
            user_id="owner",
            channel_id="web",
            request_id="stable",
        )
    backend.spawn_member.assert_awaited_once()
    backend.message_manager.send_message.assert_awaited_once()
    assert backend.group_chat_spec is original
    service.test_manager.stop_session_runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_proxy_template_binds_real_run_team_tool_before_first_model_call(service):
    from openjiuwen.harness import DeepAgent
    from openjiuwen.harness.schema.config import DeepAgentConfig
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.agent_teams.rails.team_context import inject_team_handles
    from jiuwenswarm.agents.swarm.context import SwarmBuildContext
    from jiuwenswarm.agents.swarm.registry import register_swarm_providers

    group = await create(service)
    backend = live_backend()
    service.backend_resolver.return_value = backend
    await service.add_member(
        group["group_id"],
        {"member": {"kind": "agent_group", "id": "group", "member_name": "research"}},
        user_id="owner",
        channel_id="web",
        request_id="one",
    )
    register_swarm_providers()
    context = SwarmBuildContext(session_id=group["group_id"], member_name="research")
    inject_team_handles(context.extras, team_backend=backend)
    agent = DeepAgent(AgentCard(id="group-proxy-binding-test", name="Proxy")).configure(
        DeepAgentConfig()
    )
    from jiuwenswarm.agents.swarm.group_execution import GroupTaskTool

    task_tool = GroupTaskTool(backend, context)
    agent.ability_manager.add_ability(task_tool.card, task_tool)
    rail = GroupMemberTemplateRail(context, set())
    await rail.before_invoke(SimpleNamespace(agent=agent))
    assert "run_team" in [tool.name for tool in agent.deep_config.tools]
    assert agent.ability_manager.get("start_group_task") is task_tool.card
    assert rail.loaded


@pytest.mark.asyncio
async def test_failed_live_registration_can_be_repaired_with_same_request(service):
    group = await create(service)
    backend = live_backend()
    backend.spawn_member.side_effect = [
        MemberOpResult.fail("transient"),
        MemberOpResult.success(),
    ]
    service.backend_resolver.return_value = backend
    params = {
        "member": {"kind": "agent_template", "id": "one", "member_name": "research"}
    }
    with pytest.raises(gs.GroupError, match="transient"):
        await service.add_member(
            group["group_id"],
            params,
            user_id="owner",
            channel_id="web",
            request_id="stable",
        )
    assert (
        await service.add_member(
            group["group_id"],
            params,
            user_id="owner",
            channel_id="web",
            request_id="stable",
        )
    )["status"] == "registered"
    assert len(gs.read_group(group["group_id"])["members"]) == 1


@pytest.mark.asyncio
async def test_parallel_additions_do_not_lose_roster_entries(service):
    group = await create(service)

    async def add(name):
        return await service.add_member(
            group["group_id"],
            {"member": {"kind": "agent_template", "id": "one", "member_name": name}},
            user_id="owner",
            channel_id="web",
            request_id=name,
        )

    await asyncio.gather(add("first"), add("second"))
    assert {m["member_name"] for m in gs.read_group(group["group_id"])["members"]} == {
        "first",
        "second",
    }


def _codex_expert(tmp_path, monkeypatch, config):
    from jiuwenswarm.server.runtime import extension_package_manager as packages

    package = _minimal_group(tmp_path)
    manifest_path = package / "agents" / "member1" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["runtime"] = {
        "provider_name": "codex",
        "provider_version": "0.1.0",
        "config": config,
    }
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(
        packages, "resolve_agent_template_dir", lambda _: manifest_path.parent
    )
    return {"kind": "agent_template", "id": "cli-expert", "member_name": "coding"}


def _cli_backend(kind_config):
    backend = live_backend()
    backend.external_cli_config = Mock(return_value=kind_config)
    backend.group_chat_spec.predefined_members = []
    backend.spawn_external_cli_agent = AsyncMock(return_value=MemberOpResult.success())
    return backend


@pytest.mark.asyncio
async def test_cli_expert_keeps_runtime_config_and_rejects_unsafe_live_upgrade(
    service, tmp_path, monkeypatch
):
    member = _codex_expert(tmp_path, monkeypatch, {"skill_conflict": "replace"})
    group = await create(service)
    service.backend_resolver.return_value = _cli_backend(None)
    with pytest.raises(gs.GroupError, match="CLI kind 'codex' is not declared"):
        await service.add_member(
            group["group_id"],
            {"member": member},
            user_id="owner",
            channel_id="web",
            request_id="cli",
        )
    assert gs.read_group(group["group_id"])["members"] == []
    service.backend_resolver.return_value = None
    await service.add_member(
        group["group_id"],
        {"member": member},
        user_id="owner",
        channel_id="web",
        request_id="cli",
    )
    raw = gs.read_group(group["group_id"])["compiled"]["coding"]["member"]
    assert raw["role_type"] == "external_cli"
    assert raw["external_cli"]["skill_conflict"] == "replace"


@pytest.mark.asyncio
async def test_live_cli_expert_joins_declared_kind_despite_member_only_fields(
    service, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.schema.team import ExternalCliAgentSpec

    member = _codex_expert(tmp_path, monkeypatch, {"skill_conflict": "replace"})
    group = await create(service)
    backend = _cli_backend(
        ExternalCliAgentSpec(cli_agent="codex", skill_conflict="append")
    )
    service.backend_resolver.return_value = backend
    result = await service.add_member(
        group["group_id"],
        {"member": member},
        user_id="owner",
        channel_id="web",
        request_id="cli",
    )
    assert result["status"] == "registered"
    backend.spawn_external_cli_agent.assert_awaited_once()
    assert backend.spawn_external_cli_agent.await_args.kwargs["cli_agent"] == "codex"
    assert [m["member_name"] for m in gs.read_group(group["group_id"])["members"]] == [
        "coding"
    ]


@pytest.mark.asyncio
async def test_live_cli_expert_with_different_launch_config_requires_recovery(
    service, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.schema.team import ExternalCliAgentSpec

    member = _codex_expert(tmp_path, monkeypatch, {"codex_turn_idle_timeout_s": 30})
    group = await create(service)
    backend = _cli_backend(
        ExternalCliAgentSpec(cli_agent="codex", skill_conflict="append")
    )
    service.backend_resolver.return_value = backend
    with pytest.raises(
        gs.GroupError, match="cannot replace a running CLI configuration"
    ):
        await service.add_member(
            group["group_id"],
            {"member": member},
            user_id="owner",
            channel_id="web",
            request_id="cli",
        )
    backend.spawn_external_cli_agent.assert_not_awaited()
    assert gs.read_group(group["group_id"])["members"] == []


def test_group_assembly_declares_installed_cli_kinds_without_overriding_host(
    monkeypatch,
):
    from openjiuwen.agent_teams.external.cli_agent import backends
    from openjiuwen.agent_teams.schema.team import ExternalCliAgentSpec
    from jiuwenswarm.agents.swarm.group_chat import declare_group_cli_kinds

    from jiuwenswarm.agents.swarm import group_chat

    enabled = {"claude", "codex"}
    monkeypatch.setattr(group_chat, "enabled_group_cli_kinds", lambda: enabled)
    missing = {"codex": object()}
    monkeypatch.setattr(
        backends, "missing_sdk_requirement", lambda kind: missing.get(kind)
    )
    host = ExternalCliAgentSpec(cli_agent="claude", cwd="/host/workspace")
    spec = TeamAgentSpec(
        agents={"leader": DeepAgentSpec(), "teammate": DeepAgentSpec()},
        team_name="team-cli",
        leader=LeaderSpec(member_name="host"),
        external_cli_agents=[host],
    )
    declare_group_cli_kinds(spec)
    assert spec.external_cli_agents == [host]
    missing.clear()
    enabled.remove("codex")
    declare_group_cli_kinds(spec)
    assert spec.external_cli_agents == [host]
    enabled.add("codex")
    declare_group_cli_kinds(spec)
    declare_group_cli_kinds(spec)
    assert [config.cli_agent for config in spec.external_cli_agents] == [
        "claude",
        "codex",
    ]
    assert spec.external_cli_agents[1].skill_conflict == "append"


@pytest.mark.asyncio
async def test_added_proxy_can_be_mentioned_in_real_group_database(service):
    from openjiuwen.agent_teams.tools.database import DatabaseConfig, TeamDatabase
    from openjiuwen.agent_teams.tools.team import TeamBackend
    from openjiuwen.agent_teams.group_chat.handler import deliver_group_message
    from openjiuwen.agent_teams.interaction.payload import GroupChatMessage
    from openjiuwen.agent_teams.context import set_session_id, reset_session_id

    group = await create(service)
    db = TeamDatabase(DatabaseConfig(connection_string=":memory:"))
    token = set_session_id(group["group_id"])
    try:
        await db.initialize()
        await db.team.create_team(group["team_name"], "Group", "host")
        await db.member.create_member(
            "host", group["team_name"], "Host", "{}", "ready", role="leader"
        )
        backend = TeamBackend(group["team_name"], "host", True, db, AsyncMock())
        backend.conversation_mode = "group_chat"
        backend.bind_group_session(group["group_id"])
        backend.group_chat_spec = (
            await service.test_manager.get_swarm_enriched_team_spec(
                group["group_id"], request_metadata={"group_members": []}
            )
        )
        service.backend_resolver.return_value = backend
        await service.add_member(
            group["group_id"],
            {
                "member": {
                    "kind": "agent_group",
                    "id": "group",
                    "member_name": "research",
                }
            },
            user_id="owner",
            channel_id="web",
            request_id="add",
        )
        row = await db.member.get_member("research", group["team_name"])
        assert row.status == "unstarted"
        result = await deliver_group_message(
            backend, GroupChatMessage("Please research", "msg-1", mentions=["research"])
        )
        assert result.ok and result.data["notified_members"] == ["research"]
        assert "research" not in backend.group_chat_spec.agents
    finally:
        await db.close()
        reset_session_id(token)


@pytest.mark.asyncio
async def test_history_restores_public_messages_without_starting_runtime(service):
    group = await create(service)
    log = GroupConversationLog(group["team_name"], group["group_id"])
    messages = [
        ConversationMessage(
            message_id=str(n),
            team_name=group["team_name"],
            session_id=group["group_id"],
            client_message_id=f"m{n}",
            sender="user",
            sender_name="User",
            content=f"message {n}",
            timestamp=n,
            mentions=[],
            attachments=[],
        )
        for n in range(3)
    ]
    log.sync(messages)
    result = await service.history(
        group["group_id"], {"limit": 2}, user_id="owner", channel_id="web"
    )
    assert result["total"] == 3 and result["next_offset"] == 2
    assert [m["content"] for m in result["messages"]] == ["message 0", "message 1"]
    service.test_manager.get_swarm_enriched_team_spec.assert_awaited_once()
    assert (
        await service.history(
            group["group_id"], {"offset": 2}, user_id="owner", channel_id="web"
        )
    )["next_offset"] is None


@pytest.mark.asyncio
async def test_history_waits_for_live_backend_database_initialization(
    service, monkeypatch
):
    group = await create(service)
    calls = []
    backend = SimpleNamespace(
        db=SimpleNamespace(
            initialize=AsyncMock(side_effect=lambda: calls.append("initialize"))
        ),
        group_conversation=AsyncMock(return_value=object()),
        message_manager=object(),
    )

    async def sync_history(conversation, message_manager):
        calls.append("sync")
        return []

    monkeypatch.setattr(gs, "sync_history", sync_history)
    service.backend_resolver.return_value = backend

    result = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )

    assert result == {
        "group_id": group["group_id"],
        "auto_replies": {},
        "messages": [],
        "total": 0,
        "limit": 50,
        "offset": 0,
        "next_offset": None,
    }
    assert calls == ["initialize", "sync"]
    backend.group_conversation.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_delete_cleans_private_runs_and_preserves_group_after_failure(
    service, monkeypatch
):
    group = await create(service)
    log = GroupConversationLog(group["team_name"], group["group_id"])
    runs = log.history_path.parent / "team-runs"
    runs.mkdir(parents=True)
    (runs / "one.json").write_text(
        json.dumps({"team_name": "group-expert-one", "session_id": "group-run-one"})
    )
    remove = AsyncMock(return_value=True)
    monkeypatch.setattr(gs.Runner, "delete_agent_team", remove)
    service.runtime.delete_session.return_value = SimpleNamespace(
        ok=False, error_code="FAILED", error_message="retry"
    )
    with pytest.raises(gs.GroupError, match="retry"):
        await service.delete(group["group_id"], user_id="owner", channel_id="web")
    assert gs.read_group(group["group_id"])["status"] == "ready"
    service.runtime.delete_session.return_value = SimpleNamespace(ok=True)
    assert (await service.delete(group["group_id"], user_id="owner", channel_id="web"))[
        "deleted"
    ]
    assert gs.read_group(group["group_id"]) is None
    remove.assert_awaited()


@pytest.mark.asyncio
async def test_delete_can_resume_after_process_left_deleting_marker(service):
    group = await create(service)
    state = gs.read_group(group["group_id"])
    state["status"] = "deleting"
    gs._save(state)
    assert (await service.delete(group["group_id"], user_id="owner", channel_id="web"))[
        "deleted"
    ]


@pytest.mark.asyncio
async def test_late_group_writer_cannot_recreate_deleted_session(service):
    group = await create(service)
    state = gs.read_group(group["group_id"])
    path = gs.group_path(group["group_id"])
    path.unlink()
    path.parent.rmdir()
    gs.lifecycle.guard.side_effect = gs.lifecycle.LifecycleError("NOT_FOUND", "deleted")
    with pytest.raises(gs.lifecycle.LifecycleError):
        gs._save(state)
    assert not path.parent.exists()


@pytest.mark.asyncio
async def test_corrupt_group_does_not_break_group_list(service):
    group = await create(service)
    gs.group_path(group["group_id"]).write_text("broken json")
    assert service.list({}, user_id="owner", channel_id="web")["total"] == 0
    with pytest.raises(gs.GroupError, match="invalid persisted"):
        service.get(group["group_id"], user_id="owner", channel_id="web")


@pytest.mark.asyncio
@pytest.mark.parametrize("group_id", ["../escape", "bad/slash", ""])
async def test_invalid_group_ids_cannot_access_files(service, group_id):
    with pytest.raises(ValueError):
        service.get(group_id, user_id="owner", channel_id="web")


@pytest.mark.asyncio
async def test_group_creation_marks_persistent_session_type(service):
    await create(service)
    assert (
        gs.update_session_metadata.call_args.kwargs["conversation_type"] == "group_chat"
    )


@pytest.mark.asyncio
async def test_create_ignores_model_project_and_reads_legacy_member_id(service):
    member = {"kind": "agent_template", "id": "one", "member_name": "advisor"}
    group = await create(
        service,
        members=[member],
        model_name="ignored-model",
        project_id="ignored-project",
        project_dir="/ignored-project",
    )
    provision_input = service.runtime.prepare_session_create.await_args.args[0]
    assert provision_input.model_name == ""
    assert provision_input.project_id == ""
    assert provision_input.project_dir == ""
    assert group["members"] == [member]

    path = gs.group_path(group["group_id"])
    state = json.loads(path.read_text(encoding="utf-8"))
    legacy_member = {"kind": "expert", "definition_id": "one", "member_name": "advisor"}
    state["members"] = [legacy_member]
    state["receipts"] = {"add-one": legacy_member}
    path.write_text(json.dumps(state), encoding="utf-8")
    restored = gs.read_group(group["group_id"])
    assert restored["members"] == [member]
    assert restored["receipts"]["add-one"] == member
    assert await create(service, members=[member]) == group


@pytest.mark.asyncio
async def test_create_configs_persist_and_participate_in_retry(service):
    configs = {"feature": True, "options": {"labels": ["one"]}}
    group = await create(service, configs=configs)
    assert group["configs"] == configs
    assert await create(service, configs=configs) == group
    assert (
        service.get(group["group_id"], user_id="owner", channel_id="web")["configs"]
        == configs
    )
    page = service.list({}, user_id="owner", channel_id="web")
    assert page["groups"][0]["configs"] == configs
    configs["options"]["labels"].append("two")
    assert gs.read_group(group["group_id"])["configs"]["options"]["labels"] == ["one"]
    with pytest.raises(gs.GroupError, match="different group"):
        await create(service, configs=configs)


@pytest.mark.asyncio
@pytest.mark.parametrize("configs", [None, [], "invalid", 1])
async def test_create_rejects_non_object_configs(service, configs):
    with pytest.raises(gs.GroupError, match="configs must be an object"):
        await create(service, configs=configs)
    service.runtime.prepare_session_create.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_group_defaults_configs_to_empty(service):
    group = await create(service)
    assert group["configs"] == {}
    path = gs.group_path(group["group_id"])
    state = json.loads(path.read_text(encoding="utf-8"))
    del state["configs"]
    del state["avatar"]
    path.write_text(json.dumps(state), encoding="utf-8")
    assert (
        service.get(group["group_id"], user_id="owner", channel_id="web")["configs"]
        == {}
    )
    assert await create(service) == group


@pytest.mark.asyncio
async def test_group_avatar_create_update_clear_and_retry(service):
    avatar = "https://example.com/avatar.png"
    group = await create(service, avatar=avatar)
    assert group["avatar"] == avatar
    assert await create(service, avatar=avatar) == group
    with pytest.raises(gs.GroupError, match="different group"):
        await create(service, avatar="https://example.com/other.png")
    assert (
        service.list({}, user_id="owner", channel_id="web")["groups"][0]["avatar"]
        == avatar
    )
    updated = await service.update(
        group["group_id"],
        {"avatar": "https://example.com/new.png"},
        user_id="owner",
        channel_id="web",
    )
    assert updated["avatar"] == "https://example.com/new.png"
    cleared = await service.update(
        group["group_id"], {"avatar": ""}, user_id="owner", channel_id="web"
    )
    assert cleared["avatar"] == ""
    assert (
        service.get(group["group_id"], user_id="owner", channel_id="web")["avatar"]
        == ""
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("avatar", [None, [], 42, "x" * 4097])
async def test_group_rejects_invalid_avatar(service, avatar):
    with pytest.raises(gs.GroupError, match="invalid avatar"):
        await create(service, avatar=avatar)
    group = await create(service)
    with pytest.raises(gs.GroupError, match="invalid avatar"):
        await service.update(
            group["group_id"], {"avatar": avatar}, user_id="owner", channel_id="web"
        )
    assert (
        service.get(group["group_id"], user_id="owner", channel_id="web")["avatar"]
        == ""
    )


@pytest.mark.asyncio
async def test_create_and_add_members_without_count_limit(service):
    members = [
        {"kind": "agent_template", "id": "group", "member_name": f"expert-{index}"}
        for index in range(101)
    ]
    group = await create(service, members=members)
    assert len(group["members"]) == 101
    await service.add_member(
        group["group_id"],
        {"member": {"kind": "agent_template", "id": "group", "member_name": "another"}},
        user_id="owner",
        channel_id="web",
        request_id="add-over-limit",
    )
    assert (
        len(
            service.get(group["group_id"], user_id="owner", channel_id="web")["members"]
        )
        == 102
    )


def _publish_file(
    group, path, *, name="report.md", message_id="file-message", timestamp=1
):
    log = GroupConversationLog(group["team_name"], group["group_id"])
    log.sync(
        [
            ConversationMessage(
                message_id=message_id,
                team_name=group["team_name"],
                session_id=group["group_id"],
                client_message_id=message_id,
                sender="expert",
                sender_name="Expert",
                content=f"see {path}",
                timestamp=timestamp,
                mentions=[],
                attachments=[{"name": name, "path": str(path)}],
            )
        ]
    )


async def _attachments(service, group):
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    return history["messages"][0]["attachments"]


@pytest.mark.asyncio
async def test_file_rename_moves_file_and_updates_historical_attachments(service):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "outputs" / "report.md"
    path.parent.mkdir(parents=True)
    path.write_text("draft", encoding="utf-8")
    _publish_file(group, path)
    legacy = gs.read_group(group["group_id"])
    legacy["file_overrides"] = {str(path): {"name": "final.md"}}
    gs._save(legacy)
    result = await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": "  final.md "},
        user_id="owner",
        channel_id="web",
    )
    assert result["name"] == "final.md"
    target = path.with_name("final.md")
    assert result["path"] == str(target)
    assert result["old_path"] == str(path)
    assert await _attachments(service, group) == [
        {"name": "final.md", "path": str(target)}
    ]
    assert not path.exists()
    assert target.read_text(encoding="utf-8") == "draft"
    assert (
        gs.read_group(group["group_id"])["file_overrides"][str(path)]["name"]
        == "final.md"
    )


@pytest.mark.asyncio
async def test_repeated_rename_and_delete_follow_historical_aliases(service):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "outputs" / "report.md"
    path.parent.mkdir(parents=True)
    path.write_text("draft", encoding="utf-8")
    _publish_file(group, path)
    current = str(path)
    for name in ["one.md", "two.md", "report.md", "final.md"]:
        renamed = await service.file_rename(
            group["group_id"],
            {"path": current, "name": name},
            user_id="owner",
            channel_id="web",
        )
        current = renamed["path"]
        assert await _attachments(service, group) == [{"name": name, "path": current}]
    deleted = await service.file_delete(
        group["group_id"],
        {"path": current},
        user_id="owner",
        channel_id="web",
    )
    assert deleted["file_removed"]
    assert not Path(current).exists()
    assert await _attachments(service, group) == []


@pytest.mark.asyncio
async def test_reused_path_keeps_both_attachment_generations(service, monkeypatch):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    clock = 1_800_000_000.0
    monkeypatch.setattr(gs.group_files, "time", SimpleNamespace(time=lambda: clock))
    path.write_text("first", encoding="utf-8")
    _publish_file(group, path, timestamp=int((clock - 1) * 1000))
    await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": "first.md"},
        user_id="owner",
        channel_id="web",
    )
    clock += 10
    path.write_text("second", encoding="utf-8")
    _publish_file(
        group, path, message_id="second-file", timestamp=int((clock - 1) * 1000)
    )
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert [m["attachments"][0]["path"] for m in history["messages"]] == [
        str(path.with_name("first.md")),
        str(path),
    ]
    assert gs.group_files.group_attachment_paths(history["messages"], []) == {
        str(path.with_name("first.md")),
        str(path),
    }
    await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": "second.md"},
        user_id="owner",
        channel_id="web",
    )
    clock += 10
    await service.file_rename(
        group["group_id"],
        {"path": str(path.with_name("first.md")), "name": "final.md"},
        user_id="owner",
        channel_id="web",
    )
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    paths = [m["attachments"][0]["path"] for m in history["messages"]]
    assert paths == [str(path.with_name("final.md")), str(path.with_name("second.md"))]
    assert [Path(value).read_text(encoding="utf-8") for value in paths] == [
        "first",
        "second",
    ]


@pytest.mark.asyncio
async def test_deleted_attachment_stays_hidden_when_another_file_takes_its_path(
    service,
):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("deleted", encoding="utf-8")
    _publish_file(group, path)
    await service.file_delete(
        group["group_id"], {"path": str(path)}, user_id="owner", channel_id="web"
    )
    other = path.with_name("other.md")
    other.write_text("survivor", encoding="utf-8")
    _publish_file(group, other, name="other.md", message_id="other-file")
    await service.file_rename(
        group["group_id"],
        {"path": str(other), "name": path.name},
        user_id="owner",
        channel_id="web",
    )
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert history["messages"][0]["attachments"] == []
    assert history["messages"][1]["attachments"] == [
        {"name": path.name, "path": str(path)}
    ]
    await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": "survivor.md"},
        user_id="owner",
        channel_id="web",
    )
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert history["messages"][0]["attachments"] == []
    assert (
        Path(history["messages"][1]["attachments"][0]["path"]).read_text(
            encoding="utf-8"
        )
        == "survivor"
    )


@pytest.mark.asyncio
async def test_rename_to_disk_name_persists_display_name_without_moving(
    service, monkeypatch
):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("keep", encoding="utf-8")
    _publish_file(group, path)
    state = gs.read_group(group["group_id"])
    state["file_overrides"] = {str(path): {"name": "display.md"}}
    gs._save(state)
    move = Mock(side_effect=AssertionError("self rename must not move the file"))
    monkeypatch.setattr(gs.group_files, "move_file", move)
    await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": path.name},
        user_id="owner",
        channel_id="web",
    )
    move.assert_not_called()
    assert await _attachments(service, group) == [
        {"name": path.name, "path": str(path)}
    ]
    assert path.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_execution_attachment_generation_uses_publication_time(
    service, monkeypatch
):
    from jiuwenswarm.server.runtime.group_execution import GroupExecutions

    group = await create(service)
    state = {
        "file_overrides": {
            "/report.md": {
                "name": "final.md",
                "path": "/final.md",
                "applies_before": 1_800_000_000,
            }
        }
    }
    attachment = {"name": "report.md", "path": "/report.md"}
    old_execution = {
        "attachments": [attachment],
        "attachments_published_at": 1_799_999_999,
        "created_at": 1_799_999_990,
        "updated_at": 1_800_000_010,
        "execution_id": "old",
        "execution_kind": "agent",
        "status": "completed",
    }
    new_execution = {
        **old_execution,
        "execution_id": "new",
        "attachments_published_at": 1_800_000_001,
    }
    GroupExecutions(group["group_id"]).path.write_text(
        json.dumps(
            {
                "old": old_execution,
                "new": new_execution,
            }
        ),
        encoding="utf-8",
    )
    group_state = gs.read_group(group["group_id"])
    group_state.update(state)
    gs._save(group_state)
    monkeypatch.setattr(GroupExecutions, "reconcile", AsyncMock())
    listed = await service.execution_list(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    attachments = {
        record["execution_id"]: record["attachments"] for record in listed["executions"]
    }
    assert attachments["old"] == [
        {"name": "final.md", "path": "/final.md"},
    ]
    assert attachments["new"] == [attachment]
    assert gs.group_files.group_attachment_paths(
        [], [old_execution, new_execution], state["file_overrides"]
    ) == {
        "/report.md",
        "/final.md",
    }


@pytest.mark.asyncio
async def test_execution_status_update_preserves_attachment_publication_time(
    service, monkeypatch
):
    from jiuwenswarm.server.runtime import group_execution as ge

    group = await create(service)
    executions = ge.GroupExecutions(group["group_id"])
    executions.path.write_text(
        json.dumps(
            {
                "exec": {
                    "execution_id": "exec",
                    "execution_kind": "agent",
                    "status": "running",
                    "revision": 1,
                    "attachments": [],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ge.GroupExecutions, "publish", AsyncMock())
    monkeypatch.setattr(ge, "time", SimpleNamespace(time=lambda: 100))
    attachment = {"name": "report.md", "path": "/report.md"}
    await executions.update("exec", attachments=[attachment])
    monkeypatch.setattr(ge, "time", SimpleNamespace(time=lambda: 200))
    result = await executions.update("exec", phase="publishing")
    assert result["updated_at"] == 200
    assert result["attachments_published_at"] == 100


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["collision", "missing", "permission", "outside", "symlink", "save"]
)
async def test_file_rename_failure_preserves_files_and_metadata(
    service, tmp_path, monkeypatch, failure
):
    group = await create(service)
    root = gs.group_files.team_home(group["team_name"]) / "outputs"
    root.mkdir(parents=True)
    source = (tmp_path if failure == "outside" else root) / "report.md"
    source.write_text("original", encoding="utf-8")
    target = source.with_name("final.md")
    if failure == "collision":
        target.write_text("existing", encoding="utf-8")
    if failure == "symlink":
        link = root / "linked.md"
        try:
            link.symlink_to(source)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows account cannot create symbolic links")
            raise
        source = link
    _publish_file(group, source)
    before = gs.read_group(group["group_id"]).get("file_overrides")
    if failure == "missing":
        source.unlink()
    elif failure == "permission":
        monkeypatch.setattr(
            gs.group_files.os, "link", Mock(side_effect=PermissionError("denied"))
        )
    elif failure == "save":
        monkeypatch.setattr(gs, "_save", Mock(side_effect=OSError("disk full")))
    with pytest.raises(gs.GroupError) as caught:
        await service.file_rename(
            group["group_id"],
            {"path": str(source), "name": "final.md"},
            user_id="owner",
            channel_id="web",
        )
    expected_code = {
        "collision": "FILE_EXISTS",
        "missing": "NOT_FOUND",
        "permission": "PERMISSION_DENIED",
        "outside": "FILE_RENAME_FORBIDDEN",
        "symlink": "FILE_RENAME_FORBIDDEN",
        "save": "FILE_RENAME_FAILED",
    }
    assert caught.value.code == expected_code[failure]
    assert gs.read_group(group["group_id"]).get("file_overrides") == before
    if failure != "missing":
        assert source.read_text(encoding="utf-8") == "original"
    if failure == "collision":
        assert target.read_text(encoding="utf-8") == "existing"
    else:
        assert not target.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["", "   ", "a/b.md", "a\\b.md", "..", "x" * 256, "bad\nname", 3]
)
async def test_file_rename_rejects_unsafe_names(service, name):
    group = await create(service)
    _publish_file(group, "/tmp/report.md")
    with pytest.raises(ValueError):
        await service.file_rename(
            group["group_id"],
            {"path": "/tmp/report.md", "name": name},
            user_id="owner",
            channel_id="web",
        )


@pytest.mark.asyncio
async def test_file_operations_only_accept_this_groups_attachments(service, tmp_path):
    group = await create(service)
    other = await create(service, token="two")
    outside = tmp_path / "secret.txt"
    outside.write_text("keep", encoding="utf-8")
    _publish_file(other, outside)
    for call in (
        service.file_delete(
            group["group_id"], {"path": str(outside)}, user_id="owner", channel_id="web"
        ),
        service.file_rename(
            group["group_id"],
            {"path": str(outside), "name": "x.txt"},
            user_id="owner",
            channel_id="web",
        ),
    ):
        with pytest.raises(gs.GroupError) as error:
            await call
        assert error.value.code == "NOT_FOUND"
    with pytest.raises(gs.GroupError):
        await service.file_delete(
            other["group_id"],
            {"path": str(outside)},
            user_id="intruder",
            channel_id="web",
        )
    assert outside.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_file_delete_removes_workspace_file_and_hides_attachment(service):
    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "outputs" / "report.md"
    path.parent.mkdir(parents=True)
    path.write_text("draft", encoding="utf-8")
    _publish_file(group, path)
    result = await service.file_delete(
        group["group_id"], {"path": str(path)}, user_id="owner", channel_id="web"
    )
    assert result["deleted"] is True and result["file_removed"] is True
    assert not path.exists()
    assert await _attachments(service, group) == []
    # The attachment is still recorded, so a retry stays idempotent.
    retry = await service.file_delete(
        group["group_id"], {"path": str(path)}, user_id="owner", channel_id="web"
    )
    assert retry["file_removed"] is False


@pytest.mark.asyncio
async def test_file_delete_outside_team_workspace_only_hides_attachment(
    service, tmp_path
):
    group = await create(service)
    project_file = tmp_path / "project" / "main.py"
    project_file.parent.mkdir()
    project_file.write_text("print(1)", encoding="utf-8")
    _publish_file(group, project_file, name="main.py")
    result = await service.file_delete(
        group["group_id"],
        {"path": str(project_file)},
        user_id="owner",
        channel_id="web",
    )
    assert result["file_removed"] is False
    assert project_file.read_text(encoding="utf-8") == "print(1)"
    assert await _attachments(service, group) == []


@pytest.mark.asyncio
async def test_file_delete_does_not_follow_symlinks_out_of_workspace(service, tmp_path):
    group = await create(service)
    target = tmp_path / "target.txt"
    target.write_text("keep", encoding="utf-8")
    link = gs.group_files.team_home(group["team_name"]) / "outputs" / "link.txt"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows account cannot create symbolic links")
        raise
    _publish_file(group, link, name="link.txt")
    result = await service.file_delete(
        group["group_id"], {"path": str(link)}, user_id="owner", channel_id="web"
    )
    assert result["file_removed"] is False
    assert target.read_text(encoding="utf-8") == "keep"


def test_deleted_attachment_reappears_when_rewritten_later(tmp_path):
    path = tmp_path / "report.md"
    path.write_text("new", encoding="utf-8")
    item = {"name": "report.md", "path": str(path)}
    old = {str(path): {"deleted_at": path.stat().st_mtime - 10}}
    assert gs.group_files.apply_file_overrides([item], old) == [item]
    current = {str(path): {"deleted_at": path.stat().st_mtime + 10}}
    assert gs.group_files.apply_file_overrides([item], current) == []
    missing = {str(tmp_path / "gone.md"): {"deleted_at": 1, "name": "x"}}
    assert (
        gs.group_files.apply_file_overrides(
            [{"path": str(tmp_path / "gone.md")}], missing
        )
        == []
    )


@pytest.mark.asyncio
async def test_execution_snapshots_apply_file_overrides(service, monkeypatch):
    from jiuwenswarm.server.runtime.group_execution import GroupExecutions

    group = await create(service)
    path = gs.group_files.team_home(group["team_name"]) / "outputs" / "plan.md"
    path.parent.mkdir(parents=True)
    path.write_text("plan", encoding="utf-8")
    GroupExecutions(group["group_id"]).path.write_text(
        json.dumps(
            {
                "exec-one": {
                    "execution_id": "exec-one",
                    "execution_kind": "agent",
                    "created_at": 1,
                    "status": "completed",
                    "attachments": [{"name": "plan.md", "path": str(path)}],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(GroupExecutions, "reconcile", AsyncMock())
    await service.file_rename(
        group["group_id"],
        {"path": str(path), "name": "trip.md"},
        user_id="owner",
        channel_id="web",
    )
    listed = await service.execution_list(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    fetched = await service.execution_get(
        group["group_id"],
        {"execution_id": "exec-one"},
        user_id="owner",
        channel_id="web",
    )
    assert listed["executions"][0]["attachments"][0]["name"] == "trip.md"
    assert fetched["attachments"][0]["name"] == "trip.md"
    assert listed["executions"][0]["attachments"][0]["path"] == str(
        path.with_name("trip.md")
    )
    assert fetched["attachments"][0]["path"] == str(path.with_name("trip.md"))


@pytest.mark.asyncio
async def test_clear_history_hides_earlier_messages_and_finished_cards(
    service, monkeypatch
):
    from jiuwenswarm.server.runtime.group_execution import GroupExecutions

    group = await create(service)
    log = GroupConversationLog(group["team_name"], group["group_id"])

    def message(message_id, at):
        return ConversationMessage(
            message_id=message_id,
            team_name=group["team_name"],
            session_id=group["group_id"],
            client_message_id=message_id,
            sender="user",
            sender_name="User",
            content=message_id,
            timestamp=at,
            mentions=[],
            attachments=[],
        )

    clock = 1_800_000_000.0
    monkeypatch.setattr(gs, "time", SimpleNamespace(time=lambda: clock))
    log.sync([message("before", int((clock - 5) * 1000))])
    GroupExecutions(group["group_id"]).path.write_text(
        json.dumps(
            {
                "done": {
                    "execution_id": "done",
                    "execution_kind": "agent",
                    "created_at": clock - 5,
                    "status": "completed",
                },
                "busy": {
                    "execution_id": "busy",
                    "execution_kind": "agent",
                    "created_at": clock - 5,
                    "status": "running",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(GroupExecutions, "reconcile", AsyncMock())
    result = await service.clear_history(
        group["group_id"], user_id="owner", channel_id="web"
    )
    assert result["cleared"] is True and result["history_cleared_at"] == clock
    log.sync(
        [
            message("before", int((clock - 5) * 1000)),
            message("after", int((clock + 5) * 1000)),
        ]
    )
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert [item["message_id"] for item in history["messages"]] == [
        "after"
    ] and history["total"] == 1
    executions = await service.execution_list(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert [item["execution_id"] for item in executions["executions"]] == ["busy"]
    with pytest.raises(gs.GroupError):
        await service.execution_get(
            group["group_id"],
            {"execution_id": "done"},
            user_id="owner",
            channel_id="web",
        )
    with pytest.raises(gs.GroupError):
        await service.clear_history(
            group["group_id"], user_id="intruder", channel_id="web"
        )


def test_agent_attachment_aliases_support_preview_and_file_operations():
    from jiuwenswarm.server.runtime.group_execution import public_execution

    attachment = {
        "file_path": "/team/report.md",
        "file_name": "report.md",
        "content_type": "text/markdown",
    }
    expected = {**attachment, "path": "/team/report.md", "name": "report.md"}
    assert gs.group_files.apply_file_overrides([attachment], {}) == [expected]
    assert "path" not in attachment
    assert public_execution({"attachments": [attachment]})["attachments"] == [expected]
    assert gs._with_file_overrides({"attachments": [attachment]}, {})[
        "attachments"
    ] == [expected]
    assert gs.group_files.group_attachment_paths(
        [{"attachments": [attachment]}], []
    ) == {"/team/report.md"}
    renamed = gs.group_files.apply_file_overrides(
        [attachment], {"/team/report.md": {"name": "new.md"}}
    )
    assert renamed[0]["name"] == "new.md"
    canonical = {**attachment, "path": "/team/other.md", "name": "other.md"}
    assert gs.group_files.apply_file_overrides([canonical], {}) == [canonical]


@pytest.mark.parametrize("cli_agent", ["claude", "codex"])
@pytest.mark.asyncio
async def test_public_group_member_exposes_cli_provider_without_runtime_secrets(
    service, cli_agent
):
    group = await create(service)
    state = gs.read_group(group["group_id"])
    member = {
        "kind": "agent_template",
        "id": "external",
        "member_name": "cli",
        "display_name": "11",
    }
    state["members"] = [member]
    state["compiled"] = {
        "cli": {
            "member": {
                "role_type": "external_cli",
                "external_cli": {"cli_agent": cli_agent, "env": {"TOKEN": "secret"}},
            }
        }
    }
    public = gs._public(state)
    assert public["members"] == [{**member, "cli_agent": cli_agent}]
    assert "cli_agent" not in state["members"][0]
    assert "compiled" not in public


@pytest.mark.parametrize("configured", [[], ["claude"], [{"cli_agent": "codex"}]])
def test_group_cli_kinds_follow_current_config_switches(monkeypatch, configured):
    from jiuwenswarm.common import config
    from jiuwenswarm.agents.swarm.group_chat import enabled_group_cli_kinds

    monkeypatch.setattr(
        config,
        "get_config",
        lambda: {
            "modes": {"team": {"jiuwen_team": {"external_cli_agents": configured}}},
        },
    )
    expected = {
        item if isinstance(item, str) else item["cli_agent"] for item in configured
    }
    assert enabled_group_cli_kinds() == expected


@pytest.mark.asyncio
async def test_disabled_cli_cannot_join_even_when_live_backend_declares_it(
    service, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.schema.team import ExternalCliAgentSpec
    from jiuwenswarm.agents.swarm import group_chat

    member = _codex_expert(tmp_path, monkeypatch, {})
    group = await create(service)
    backend = _cli_backend(
        ExternalCliAgentSpec(cli_agent="codex", skill_conflict="append")
    )
    service.backend_resolver.return_value = backend
    monkeypatch.setattr(group_chat, "enabled_group_cli_kinds", lambda: set())
    with pytest.raises(gs.GroupError) as error:
        await service.add_member(
            group["group_id"],
            {"member": member},
            user_id="owner",
            channel_id="web",
            request_id="disabled",
        )
    assert error.value.code == "EXTERNAL_CLI_DISABLED"
    assert str(error.value) == "codex"
    assert gs.read_group(group["group_id"])["members"] == []
    backend.spawn_external_cli_agent.assert_not_awaited()
    with pytest.raises(gs.GroupError) as create_error:
        await create(service, token="disabled-create", members=[member])
    assert create_error.value.code == "EXTERNAL_CLI_DISABLED"


def test_empty_group_does_not_declare_disabled_installed_clis(monkeypatch):
    from openjiuwen.agent_teams.external.cli_agent import backends
    from jiuwenswarm.common import config

    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(backends, "missing_sdk_requirement", lambda _: None)
    spec = TeamAgentSpec(
        agents={"leader": DeepAgentSpec(), "teammate": DeepAgentSpec()},
        team_name="empty-group",
        leader=LeaderSpec(member_name="host"),
    )
    assemble_group_members(spec, [])
    assert spec.external_cli_agents == []


@pytest.mark.asyncio
async def test_delete_cleans_runs_kept_under_the_outer_team_home(service, monkeypatch):
    from jiuwenswarm.agents.swarm.group_chat import group_runs_dir

    group = await create(service)
    runs = group_runs_dir(group["team_name"])
    runs.mkdir(parents=True)
    (runs / "one.json").write_text(
        json.dumps({"team_name": "group-expert-one", "session_id": "group-run-one"})
    )
    (runs / "one").mkdir()
    remove = AsyncMock(return_value=True)
    monkeypatch.setattr(gs.Runner, "delete_agent_team", remove)
    service.runtime.delete_session.return_value = SimpleNamespace(ok=True)
    await service.delete(group["group_id"], user_id="owner", channel_id="web")
    assert remove.await_args.kwargs["team_name"] == "group-expert-one"
    assert not runs.exists()


@pytest.mark.asyncio
async def test_auto_reply_defaults_and_settings_persist(service, monkeypatch):
    from jiuwenswarm.server.runtime import model_routing_registry as registry

    group = await create(
        service,
        members=[
            {"kind": "agent_template", "id": "leader", "member_name": "writer"},
            {"kind": "agent_group", "id": "team", "member_name": "lab"},
        ],
    )
    group_id = group["group_id"]
    assert group["auto_reply"] == {"enabled": False, "model_selection": None}
    assert "reply_rules" not in group

    async def update(**params):
        return await service.update(group_id, params, user_id="owner", channel_id="web")

    changed = await update(auto_reply={"enabled": False})
    assert changed["auto_reply"] == {"enabled": False, "model_selection": None}
    assert gs.read_group(group_id)["auto_reply"]["enabled"] is False

    resolved = []
    monkeypatch.setattr(registry.ModelSelectionResolver, "__init__", lambda self: None)
    monkeypatch.setattr(
        registry.ModelSelectionResolver,
        "resolve",
        lambda self, selection: resolved.append(selection),
    )
    changed = await update(
        auto_reply={"model_selection": {"type": "model", "id": "small"}}
    )
    assert changed["auto_reply"] == {
        "enabled": False,
        "model_selection": {"type": "model", "id": "small"},
    }
    assert resolved[0].id == "small"
    changed = await update(auto_reply={"enabled": True, "model_selection": None})
    assert changed["auto_reply"] == {"enabled": True, "model_selection": None}

    def unresolved(self, selection):
        raise ValueError("unknown model")

    monkeypatch.setattr(registry.ModelSelectionResolver, "resolve", unresolved)
    for params in (
        {"reply_rules": {"lab": "mention"}},
        {"auto_reply": {"enabled": "yes"}},
        {"auto_reply": {"limit": 2}},
        {"auto_reply": None},
        {"auto_reply": {"model_selection": {"type": "model", "id": "missing"}}},
    ):
        with pytest.raises(gs.GroupError) as rejected:
            await update(**params)
        assert rejected.value.code == "BAD_REQUEST"
    with pytest.raises(gs.GroupError, match="not found"):
        await service.update(
            group_id,
            {"auto_reply": {"enabled": False}},
            user_id="other",
            channel_id="web",
        )
    assert gs.read_group(group_id)["auto_reply"]["enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved_auto_reply", [None, {"enabled": True, "model_selection": None}]
)
async def test_auto_reply_restores_existing_group_preference(service, saved_auto_reply):
    group = await create(
        service,
        members=[{"kind": "agent_template", "id": "leader", "member_name": "writer"}],
    )
    path = gs.group_path(group["group_id"])
    state = json.loads(path.read_text(encoding="utf-8"))
    if saved_auto_reply is None:
        state.pop("auto_reply", None)
    else:
        state["auto_reply"] = saved_auto_reply
    # A per-member rule saved by an earlier build is ignored: one group switch covers everyone.
    state["reply_rules"] = {"writer": "mention"}
    path.write_text(json.dumps(state), encoding="utf-8")

    restored = service.get(group["group_id"], user_id="owner", channel_id="web")
    expected = saved_auto_reply or {"enabled": False, "model_selection": None}
    assert restored["auto_reply"] == expected
    assert gs.read_group(group["group_id"])["auto_reply"] == expected
    assert "reply_rules" not in restored
    history = await service.history(
        group["group_id"], {}, user_id="owner", channel_id="web"
    )
    assert history["auto_replies"] == {}


@pytest.mark.asyncio
async def test_remove_member_offline_idempotent_conflict_and_former_members(service):
    group = await create(
        service,
        members=[
            {
                "kind": "agent_template",
                "id": "leader",
                "member_name": "writer",
                "display_name": "Writer",
            },
            {
                "kind": "agent_group",
                "id": "team",
                "member_name": "lab",
                "display_name": "Lab Team",
            },
        ],
    )
    group_id = group["group_id"]
    args = {"user_id": "owner", "channel_id": "web", "request_id": "rm-1"}

    removed = await service.remove_member(
        group_id, {"member_name": "writer", "client_request_id": "rm-1"}, **args
    )
    assert removed["status"] == "removed"
    assert removed["event_type"] == "group.member.removed"
    assert removed["member_name"] == "writer"
    # Idempotent retry with the same client_request_id succeeds.
    assert (
        await service.remove_member(
            group_id, {"member_name": "writer", "client_request_id": "rm-1"}, **args
        )
        == removed
    )

    with pytest.raises(gs.GroupError) as conflict:
        await service.remove_member(
            group_id, {"member_name": "lab", "client_request_id": "rm-1"}, **args
        )
    assert conflict.value.code == "CONFLICT"

    with pytest.raises(gs.GroupError) as missing:
        await service.remove_member(
            group_id, {"member_name": "writer", "client_request_id": "rm-2"}, **args
        )
    assert missing.value.code == "NOT_FOUND"

    public = service.get(group_id, user_id="owner", channel_id="web")
    assert [m["member_name"] for m in public["members"]] == ["lab"]
    assert [m["member_name"] for m in public["former_members"]] == ["writer"]
    assert "writer" not in gs.read_group(group_id)["compiled"]

    # Removing the last AI member is allowed.
    await service.remove_member(
        group_id, {"member_name": "lab", "client_request_id": "rm-3"}, **args
    )
    public = service.get(group_id, user_id="owner", channel_id="web")
    assert public["members"] == []
    assert {m["member_name"] for m in public["former_members"]} == {"writer", "lab"}


@pytest.mark.asyncio
async def test_legacy_group_metadata_has_member_removal_defaults(service):
    from jiuwenswarm.server.runtime.group_metadata import read_group as read_metadata

    group_id = (await create(service))["group_id"]
    state = gs.read_group(group_id)
    state.pop("remove_receipts", None)
    state.pop("former_members", None)
    gs._save(state)

    metadata = read_metadata(group_id, path=gs.group_path(group_id))
    assert metadata["remove_receipts"] == {}
    assert metadata["former_members"] == {}
    assert gs.read_group(group_id) == metadata


@pytest.mark.asyncio
async def test_remove_member_online_shuts_down_runtime_and_cancels_work(
    service, monkeypatch
):
    from jiuwenswarm.server.runtime.group_execution import GroupExecutions
    from jiuwenswarm.server.runtime.group_questions import (
        GroupQuestions,
        register_question_target,
    )

    group = await create(
        service,
        members=[
            {
                "kind": "agent_group",
                "id": "team",
                "member_name": "lab",
                "display_name": "Lab Team",
            },
        ],
    )
    group_id = group["group_id"]

    # Seed an active private-team execution and a pending question for the member.
    store = GroupExecutions(group_id)
    store.save(
        {
            "exec-1": {
                "execution_id": "exec-1",
                "member_name": "lab",
                "execution_kind": "team",
                "status": "running",
                "phase": "executing",
                "revision": 1,
                "created_at": 100.0,
                "updated_at": 100.0,
                "team_session_id": "private-session-1",
            }
        }
    )

    class _DummyTarget:
        pass

    dummy_target = _DummyTarget()
    questions = GroupQuestions(group_id)
    target_key = register_question_target(group_id, group_id, "lab", dummy_target)
    questions.save(
        {
            "q-1": {
                "request_id": "q-1",
                "native_request_id": "native-1",
                "questions": [{"question": "Continue?", "options": [{"label": "Yes"}]}],
                "source": "ask_user_interrupt",
                "target": target_key,
                "member_name": "lab",
                "execution_id": "exec-1",
                "created_at": 100.0,
                "status": "pending",
            }
        }
    )

    backend = SimpleNamespace(
        team_name=group["team_name"],
        leader_member_name="team_leader",
        db=SimpleNamespace(
            initialize=AsyncMock(),
            member=SimpleNamespace(
                get_member=AsyncMock(return_value=SimpleNamespace(member_name="lab"))
            ),
        ),
        shutdown_member=AsyncMock(return_value=SimpleNamespace(ok=True, reason="")),
        message_manager=SimpleNamespace(send_message=AsyncMock()),
    )
    service.backend_resolver = AsyncMock(return_value=backend)
    pushes = []

    class FakePush:
        async def send_push(self, payload):
            pushes.append(payload)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.transport.WebSocketGatewayPushTransport",
        lambda: FakePush(),
    )

    await service.remove_member(
        group_id,
        {"member_name": "lab", "client_request_id": "rm-online"},
        user_id="owner",
        channel_id="web",
        request_id="req-online",
    )

    backend.shutdown_member.assert_awaited_once_with("lab", force=True)
    backend.message_manager.send_message.assert_awaited_once()
    assert store.read()["exec-1"]["status"] == "cancelled"
    assert questions.read()["q-1"]["status"] == "cancelled"
    service.manager_factory("web").stop_session_runtime.assert_awaited_once_with(
        "private-session-1",
        reason="group.member.remove.private",
    )
    assert any(
        item["payload"].get("event_type") == "group.member.removed" for item in pushes
    )


@pytest.mark.asyncio
async def test_remove_colleague_invokes_canceller_and_marks_departed_history(service):
    from openjiuwen.agent_teams.schema.conversation import ConversationMessage
    from jiuwenswarm.server.jiuwenmate.swarmchat.port import converted

    group = await create(service)
    group_id = group["group_id"]
    state = gs.read_group(group_id)
    state["members"] = [
        {
            "kind": "colleague",
            "id": "agent-xiaojiu",
            "member_name": "col-1",
            "display_name": "小九",
        },
    ]
    state["compiled"]["col-1"] = {
        "member": {
            "member_name": "col-1",
            "display_name": "小九",
            "role_type": "host_managed",
        },
        "avatar_url": "/avatar/xiaojiu.png",
        "colleague_category": "assistant",
        "is_default": True,
    }
    gs._save(state)

    canceller = AsyncMock()
    await service.remove_member(
        group_id,
        {"member_name": "col-1", "client_request_id": "rm-col"},
        user_id="owner",
        channel_id="web",
        request_id="req-col",
        colleague_canceller=canceller,
    )
    canceller.assert_awaited_once_with(group_id, "agent-xiaojiu", "col-1")
    updated = gs.read_group(group_id)
    msg = ConversationMessage(
        message_id="m-1",
        team_name=updated["team_name"],
        session_id=group_id,
        client_message_id="cm-1",
        sender="col-1",
        sender_name="小九",
        content="请选方案 A 或 B",
        timestamp=1700000000000,
        mentions=[],
        attachments=[],
    )
    assert converted(updated, msg).sender_name == "小九 (已离群)"


@pytest.mark.asyncio
async def test_sync_group_roster_normalizes_model_name_for_model_group_pool(service):
    group = await create(service)
    state = gs.read_group(group["group_id"])
    state["compiled"] = {
        "expert-a": {
            "member": {
                "member_name": "expert-a",
                "display_name": "Expert A",
                "desc": "Normal expert",
                "prompt": "be helpful",
                "model_name": "legacy-single-model",
            },
        },
        "cli-b": {
            "member": {
                "member_name": "cli-b",
                "display_name": "CLI B",
                "desc": "CLI expert",
                "prompt": "use cli",
                "model_name": "claude-sonnet",
                "external_cli": {"cli_agent": "claude"},
            },
        },
    }
    allocated = []

    def fake_allocate(model_name=None):
        allocated.append(model_name)
        return SimpleNamespace(model_name=model_name)

    backend = SimpleNamespace(
        conversation_mode="group_chat",
        team_name=state["team_name"],
        leader_member_name="team_leader",
        teammate_mode="inprocess",
        group_chat_spec=SimpleNamespace(predefined_members=[]),
        is_model_group_pool=lambda: True,
        allocate_model=fake_allocate,
        db=SimpleNamespace(
            initialize=AsyncMock(),
            team=SimpleNamespace(
                get_team=AsyncMock(
                    return_value=SimpleNamespace(team_name=state["team_name"])
                )
            ),
            member=SimpleNamespace(get_member=AsyncMock(return_value=None)),
        ),
        spawn_member=AsyncMock(return_value=SimpleNamespace(ok=True, reason="")),
        spawn_external_cli_agent=AsyncMock(
            return_value=SimpleNamespace(ok=True, reason="")
        ),
        message_manager=SimpleNamespace(send_message=AsyncMock()),
    )

    await gs.sync_group_roster(state, backend)
    assert allocated == ["*", "claude-sonnet"]


def test_sync_child_model_config_aligns_private_team_with_outer_model_group():
    from openjiuwen.agent_teams.schema.team import TeamRole
    from jiuwenswarm.agents.swarm.group_chat import _sync_child_model_config

    outer_entry = SimpleNamespace(
        model_copy=lambda deep=True: SimpleNamespace(
            model_name="*", api_provider="intelli_router"
        )
    )
    normal_member = SimpleNamespace(role_type=TeamRole.TEAMMATE, model_name="old-model")
    cli_member = SimpleNamespace(
        role_type=TeamRole.EXTERNAL_CLI, model_name="claude-sonnet"
    )
    child = SimpleNamespace(
        model_pool=[SimpleNamespace(model_name="old-model")],
        model_pool_strategy="by_model_name",
        model_router="stale-router",
        model_intelli_router="stale-intelli",
        leader=SimpleNamespace(model_name="old-model"),
        predefined_members=[normal_member, cli_member],
    )
    backend = SimpleNamespace(
        is_model_group_pool=lambda: True,
        group_chat_spec=SimpleNamespace(
            model_pool=[outer_entry],
            model_pool_strategy="intelli_router",
        ),
    )

    _sync_child_model_config(child, backend)
    assert child.model_pool_strategy == "intelli_router"
    assert len(child.model_pool) == 1 and child.model_pool[0].model_name == "*"
    assert child.model_router is None and child.model_intelli_router is None
    assert child.leader.model_name == "*"
    assert normal_member.model_name == "*"
    assert cli_member.model_name == "claude-sonnet"


def test_sync_child_model_config_aligns_single_model_pool_and_skips_multi_entry_pool():
    from openjiuwen.agent_teams.schema.team import TeamRole
    from jiuwenswarm.agents.swarm.group_chat import _sync_child_model_config

    single_entry = SimpleNamespace(
        model_name="new-model",
        model_copy=lambda deep=True: SimpleNamespace(model_name="new-model"),
    )
    normal_member = SimpleNamespace(role_type=TeamRole.TEAMMATE, model_name="old-model")
    cli_member = SimpleNamespace(
        role_type=TeamRole.EXTERNAL_CLI, model_name="claude-sonnet"
    )
    child = SimpleNamespace(
        model_pool=[SimpleNamespace(model_name="old-model")],
        model_pool_strategy="by_model_name",
        model_router="keep-router",
        model_intelli_router="keep-intelli",
        leader=SimpleNamespace(model_name="old-model"),
        predefined_members=[normal_member, cli_member],
    )
    single_backend = SimpleNamespace(
        is_model_group_pool=lambda: False,
        group_chat_spec=SimpleNamespace(
            model_pool=[single_entry],
            model_pool_strategy="by_model_name",
        ),
    )

    _sync_child_model_config(child, single_backend)
    assert child.model_pool_strategy == "by_model_name"
    assert len(child.model_pool) == 1 and child.model_pool[0].model_name == "new-model"
    assert (
        child.model_router == "keep-router"
        and child.model_intelli_router == "keep-intelli"
    )
    assert child.leader.model_name == "new-model"
    assert normal_member.model_name == "new-model"
    assert cli_member.model_name == "claude-sonnet"

    # Multi-entry non-group pool leaves child config untouched.
    multi_backend = SimpleNamespace(
        is_model_group_pool=lambda: False,
        group_chat_spec=SimpleNamespace(
            model_pool=[
                SimpleNamespace(model_name="m1"),
                SimpleNamespace(model_name="m2"),
            ],
            model_pool_strategy="round_robin",
        ),
    )
    _sync_child_model_config(child, multi_backend)
    assert child.model_pool_strategy == "by_model_name"
    assert child.leader.model_name == "new-model"


@pytest.mark.asyncio
async def test_delete_releases_group_lock_while_stopping_runtime_and_serializes_concurrent_deletes(
    service,
):
    group = await create(service)
    group_id = group["group_id"]
    stopping = asyncio.Event()
    proceed = asyncio.Event()
    lock_acquired_during_stop = False
    stop_calls = 0

    async def stop_runtime(session_id, reason=""):
        nonlocal lock_acquired_during_stop, stop_calls
        stop_calls += 1
        assert session_id == group_id
        assert reason == "group.delete"
        # A member teardown callback acquiring group_lock(group_id) must not deadlock.
        async with gs.group_lock(group_id):
            assert gs.read_group(group_id)["status"] == "deleting"
            lock_acquired_during_stop = True
        stopping.set()
        await proceed.wait()

    service.manager_factory("web").stop_session_runtime = AsyncMock(
        side_effect=stop_runtime
    )

    first = asyncio.create_task(
        service.delete(group_id, user_id="owner", channel_id="web")
    )
    await asyncio.wait_for(stopping.wait(), timeout=2)
    assert lock_acquired_during_stop

    # A second concurrent delete must serialize behind the first, not double-stop.
    second = asyncio.create_task(
        service.delete(group_id, user_id="owner", channel_id="web")
    )
    await asyncio.sleep(0.05)
    assert not second.done()
    assert stop_calls == 1

    proceed.set()
    result = await asyncio.wait_for(first, timeout=2)
    assert result == {"group_id": group_id, "deleted": True}
    with pytest.raises(gs.GroupError, match="group not found"):
        await asyncio.wait_for(second, timeout=2)
    assert stop_calls == 1
    assert gs.read_group(group_id) is None
