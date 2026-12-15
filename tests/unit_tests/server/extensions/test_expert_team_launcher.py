# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for JiuwenExpertTeamLauncher (activate + stop rollback)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.team.expert_org.launcher import (
    JiuwenExpertTeamLauncher,
    _align_spec_storage,
)


@pytest.fixture(autouse=True)
def isolate_organization_identity_store(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_organization_identity_store.team_home",
        lambda name: tmp_path / name,
    )


@pytest.fixture(autouse=True)
def bypass_enterprise_package_allowlist(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.allows",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.require_allowed",
        lambda *args, **kwargs: None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["org_summary_background", "org_expert_background"])
async def test_only_summary_errors_notify_organization_runtime(monkeypatch, source):
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers
    from jiuwenswarm.server.utils import stream_utils

    monkeypatch.setattr(team_helpers, "_is_leader_output", lambda chunk: False)
    monkeypatch.setattr(team_helpers, "_is_teammate_output", lambda chunk: True)
    monkeypatch.setattr(team_helpers, "_enrich_teammate_event", lambda parsed, chunk: parsed)
    monkeypatch.setattr(stream_utils, "decode_stream_chunk", lambda chunk: {
        "event_type": "chat.error", "member_name": "delivery-drafter", "error": "iteration limit",
    })
    org_runtime = SimpleNamespace(notify_summary_member_failure=AsyncMock())
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace(), organization_runtime=org_runtime)
    launcher.push_expert_payload = AsyncMock(return_value=True)
    await launcher._relay_expert_chunk(
        object(), team_id="summary", session_id="session", channel_id="web",
        round_id="org-turn", frame_sequence=12, source=source,
    )
    assert org_runtime.notify_summary_member_failure.await_count == (1 if source == "org_summary_background" else 0)
    if source == "org_summary_background":
        assert org_runtime.notify_summary_member_failure.call_args.kwargs["turn_id"] == "org-turn:12"
    launcher.push_expert_payload.assert_awaited_once()


@pytest.mark.asyncio
async def test_relay_subagent_usage_snapshot_read_is_offloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep, team_helpers
    from jiuwenswarm.server.runtime.session import session_token_usage

    loop_thread = threading.get_ident()
    read_threads: list[int] = []

    def _read_usage(session_id: str) -> dict[str, Any]:
        read_threads.append(threading.get_ident())
        return {"revision": 1, "session_id": session_id}

    monkeypatch.setattr(team_helpers, "_is_leader_output", lambda _chunk: True)
    monkeypatch.setattr(team_helpers, "_is_teammate_output", lambda _chunk: False)
    monkeypatch.setattr(session_token_usage, "get_session_token_usage", _read_usage)
    monkeypatch.setattr(interface_deep, "append_history_record", lambda **_kwargs: None)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())

    await launcher._relay_expert_chunk(
        SimpleNamespace(
            type="subagent_updated",
            role="leader",
            payload={
                "subagent_updated": {
                    "parent_session_id": "parent-session",
                    "subagent_id": "child-session",
                    "status": "running",
                }
            },
        ),
        team_id="team-1",
        session_id="parent-session",
        channel_id="web",
        round_id="round-1",
    )

    assert read_threads and all(thread_id != loop_thread for thread_id in read_threads)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [
    "org_expert_background", "org_summary_background", "org_root_background", "org_root_delivery",
])
@pytest.mark.parametrize("role", ["leader", "teammate"])
async def test_organization_stream_keeps_round_id_through_web_gateway(source: str, role: str) -> None:
    """Transport frames stay unique while browser chunks share one request boundary."""
    import json

    from e2a.wire_codec import parse_agent_server_wire_chunk
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.message_handler.message_handler import MessageHandler
    from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

    transport = SimpleNamespace(send_push=AsyncMock(return_value=True))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())
    launcher._get_push_transport = lambda: transport
    chunks = [
        ("chat.delta", "**处理"), ("chat.delta", "结论**"), ("chat.delta", "：完成。"),
        ("chat.final", "**处理结论**：完成。"),
    ]
    for sequence, (event, content) in enumerate(chunks):
        assert await launcher.push_expert_payload(
            {"event_type": event, "content": content, "role": role, "member_name": "analyst"},
            team_id="expert", session_id="session", channel_id="web",
            round_id="org-round", frame_sequence=sequence, source=source,
        )
    pushes = [call.args[0] for call in transport.send_push.call_args_list]
    assert len({push["request_id"] for push in pushes}) == 4
    events = []
    for push in pushes:
        wire = json.loads(json.dumps(build_server_push_wire(push)))
        chunk = parse_agent_server_wire_chunk(wire)
        assert chunk.request_id == push["request_id"]
        message = MessageHandler._chunk_to_message(chunk, "session")
        events.append(WebChannel._build_event_payload(message, chunk.payload["event_type"]))
    assert {event["request_id"] for event in events} == {"org-round"}
    assert "".join(event["content"] for event in events[:-1]) == events[-1]["content"]
    assert all(event["role"] == role and event["member_name"] == "analyst" for event in events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "is_group", "event_type", "recorded"),
    [
        ("org_expert_direct", False, "chat.final", True),
        ("org_expert_background", True, "chat.final", True),
        ("org_root_background", True, "chat.tool_call", True),
        ("org_expert_background", False, "chat.final", True),
        ("org_summary_background", True, "chat.delta", False),
    ],
)
async def test_group_background_replies_are_written_to_session_history(
    monkeypatch, source, is_group, event_type, recorded
):
    history = []

    def append_history_record(**kwargs):
        history.append(kwargs)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.append_history_record",
        append_history_record,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.group_service.read_group",
        lambda group_id: {"group_id": group_id} if is_group else None,
    )
    transport = SimpleNamespace(send_push=AsyncMock(return_value=True))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())
    launcher._get_push_transport = lambda: transport

    delivered = await launcher.push_expert_payload(
        {"event_type": event_type, "content": "可行性报告"},
        team_id="org-expert-owner",
        session_id="web-group",
        channel_id="web",
        round_id="org-round",
        frame_sequence=1,
        source=source,
    )

    assert delivered is True
    assert bool(history) is recorded
    if recorded:
        assert history[0]["session_id"] == "web-group"
        assert history[0]["event_type"] == event_type
        assert history[0]["mode"] == "team"


@pytest.mark.asyncio
async def test_group_reply_is_stored_when_no_browser_is_attached(monkeypatch):
    history = []
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.append_history_record",
        lambda **kwargs: history.append(kwargs),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.group_service.read_group",
        lambda group_id: {
            "group_id": group_id,
            "organization_teams": [
                {"team_id": "org-expert-owner", "role": "owner"},
            ],
        },
    )
    transport = SimpleNamespace(send_push=AsyncMock(return_value=False))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())
    launcher._get_push_transport = lambda: transport

    delivered = await launcher.push_expert_payload(
        {"event_type": "chat.final", "content": "可行性报告"},
        team_id="org-expert-owner",
        session_id="web-group",
        channel_id="web",
        round_id="org-round",
        frame_sequence=2,
        source="org_root_background",
    )

    assert delivered is False
    assert history and history[0]["content"] == "可行性报告"
    assert history[0]["extra"]["swarm_group_owner"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["org_expert_direct", "org_expert_background"])
async def test_push_failure_preserves_direct_cause_and_background_result(source):
    failure = OSError("transport disconnected")
    transport = SimpleNamespace(send_push=AsyncMock(side_effect=failure))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())
    launcher._get_push_transport = lambda: transport
    operation = launcher.push_expert_payload(
        {"event_type": "chat.final", "content": "result"},
        team_id="expert", session_id="session", channel_id="web",
        round_id="org-round", frame_sequence=0, source=source,
    )
    if source == "org_expert_direct":
        with pytest.raises(RuntimeError, match="failed to deliver direct expert output") as error:
            await operation
        assert error.value.__cause__ is failure
    else:
        assert await operation is False


class _FakeSpec:
    def __init__(self, team_name: str, metadata: dict | None = None) -> None:
        self.team_name = team_name
        self.metadata = dict(metadata or {"capabilities": ["frontend"]})
        self.storage = None
        self.leader = SimpleNamespace(display_name="Expert Leader", desc="leader public")

    def model_copy(self, update: dict) -> _FakeSpec:
        merged_metadata = dict(self.metadata)
        if "metadata" in update:
            merged_metadata.update(update["metadata"])
        return _FakeSpec(
            update.get("team_name", self.team_name),
            metadata=merged_metadata,
        )


class _FakeDb:
    def __init__(self, connection_string: str = "/tmp/shared-team.db") -> None:
        self.config = SimpleNamespace(
            db_type="sqlite",
            connection_string=connection_string,
            db_timeout=5,
            db_enable_wal=True,
        )


class _FakeAgent:
    def __init__(self, team_name: str, db: object) -> None:
        self.member_name = f"leader-{team_name}"
        self.spec = SimpleNamespace(metadata={"capabilities": ["frontend", "ui"]})
        self.build_team_calls: list[dict] = []

        async def _build_team(**kwargs):
            self.build_team_calls.append(kwargs)

        self.team_backend = SimpleNamespace(
            team_name=team_name,
            leader_member_name=f"leader-{team_name}",
            member_name=f"leader-{team_name}",
            db=db,
            task_manager=SimpleNamespace(db=db),
            message_manager=SimpleNamespace(db=db),
            build_team=_build_team,
        )


class _FakeActivation:
    def __init__(self, agent: _FakeAgent) -> None:
        self.agent = agent


class _FakePool:
    def __init__(self, entries: dict[str, _FakeAgent]) -> None:
        self._entries = entries

    async def get(self, team_name: str):
        agent = self._entries.get(team_name)
        if agent is None:
            return None
        return SimpleNamespace(agent=agent, team_name=team_name)

    async def teams_for_session(self, session_id: str):
        return []


class _FakeRuntime:
    def __init__(self, shared_db: object) -> None:
        self.shared_db = shared_db
        self.entries: dict[str, _FakeAgent] = {}
        self.activate_calls: list[tuple[str, str]] = []
        self.stop_calls: list[tuple[str, str]] = []
        self.pause_calls: list[tuple[str, str]] = []
        self.fail_activate = False

    @property
    def pool(self) -> _FakePool:
        return _FakePool(self.entries)

    async def activate(self, spec, session_id):
        self.activate_calls.append((spec.team_name, session_id))
        if self.fail_activate:
            raise RuntimeError("activate failed")
        agent = _FakeAgent(spec.team_name, self.shared_db)
        caps = getattr(spec, "metadata", {}).get("capabilities", ["frontend", "ui"])
        agent.spec = SimpleNamespace(metadata={"capabilities": list(caps)})
        self.entries[spec.team_name] = agent
        return _FakeActivation(agent)

    async def stop_team(self, *, team_name: str, session_id: str) -> bool:
        self.stop_calls.append((team_name, session_id))
        self.entries.pop(team_name, None)
        return True

    async def pause(self, *, team_name: str, session_id: str) -> bool:
        self.pause_calls.append((team_name, session_id))
        return True


@pytest.fixture(autouse=True)
def agent_group_loader(monkeypatch: pytest.MonkeyPatch, tmp_path):
    package_dir = tmp_path / "sample-expert-group"
    package_dir.mkdir()
    package = SimpleNamespace(
        package_dir=package_dir,
        manifest={
            "name": "sample-expert-group",
            "instruction": "expert group instruction",
            "capabilities": ["frontend"],
        },
        templates={},
        instruction="expert group instruction",
        capabilities=("frontend",),
    )
    calls = {"resolve": 0, "load": 0}

    def _resolve(_name):
        calls["resolve"] += 1
        return package_dir

    def _load(path):
        calls["load"] += 1
        assert path == package_dir
        return package

    def locate(name):
        return SimpleNamespace(name=name, path=_resolve(name))

    monkeypatch.setattr(
        "openjiuwen.agent_teams.experts.catalog._process_catalog",
        SimpleNamespace(locate_group=AsyncMock(side_effect=locate)),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.extension_package_manager.resolve_agent_group_dir",
        _resolve,
    )
    monkeypatch.setattr(
        "openjiuwen.agent_teams.experts.load_agent_group_package_bundle",
        _load,
    )
    return calls


def test_align_spec_storage_uses_donor_connection_string(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _StorageSpec:
        def __init__(self, type: str, params: dict) -> None:
            captured["type"] = type
            captured["params"] = params

    import sys

    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.agent_teams.schema.blueprint",
        SimpleNamespace(StorageSpec=_StorageSpec),
    )

    spec = _FakeSpec("expert-team")
    donor_db = _FakeDb("/data/org-team.db")
    _align_spec_storage(spec, donor_db)
    assert captured["type"] == "sqlite"
    assert captured["params"]["connection_string"] == "/data/org-team.db"
    assert spec.storage is not None


@pytest.mark.asyncio
async def test_expert_spec_snapshots_group_name_without_changing_team_alias(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.agents.swarm import assembly
    from jiuwenswarm.server.runtime import extension_package_manager as catalog
    from jiuwenswarm.agents.swarm import config as team_config

    identity = {"id": "asset", "name": "expert-group", "display_name": "专家团"}
    snapshot = {"mcp": {"servers": [{"name": "enterprise"}]}}
    resolve = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(team_config, "resolve_team_config", resolve)
    def load(_, *, config_base):
        assert config_base is snapshot
        return _FakeSpec("owner")
    monkeypatch.setattr(TeamManager, "load_default_team_spec", load)
    monkeypatch.setattr(catalog, "resolve_agent_group_display_identity", lambda _: identity)
    enrich = Mock()
    monkeypatch.setattr(assembly, "enrich_team_spec_for_swarm", enrich)
    spec = await JiuwenExpertTeamLauncher()._build_enriched_spec(
        team_id="expert", session_id="session", agent_group_name="expert-group",
        agent_group_package=SimpleNamespace(capabilities=("analysis",)),
        display_name="Team alias",
    )
    assert spec.metadata["team_group_identity"] == identity
    assert spec.metadata["agent_group_name"] == "expert-group"
    assert spec.metadata["display_name"] == "Team alias"
    assert spec.metadata["capabilities"] == ["analysis"]
    resolve.assert_awaited_once_with("session")
    assert enrich.call_args.kwargs["config_base"] is snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_team_id", [None, "org-expert-specified"])
async def test_launch_creates_resolvable_team(
    monkeypatch: pytest.MonkeyPatch, agent_group_loader, explicit_team_id,
) -> None:
    shared_db = _FakeDb()
    runtime = _FakeRuntime(shared_db)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    launched = await launcher.launch(
        organization_id="org-1",
        agent_group_name="sample-expert-group",
        session_id="sess-1",
        display_name="Sample",
        team_id=explicit_team_id,
    )

    assert launched.team_id.startswith("org-expert-")
    if explicit_team_id is None:
        assert len(launched.team_id.removeprefix("org-expert-")) == 12
    else:
        assert launched.team_id == explicit_team_id
    assert launched.agent_group_name == "sample-expert-group"
    from jiuwenswarm.server.runtime.team_organization_identity_store import load_organization_team_identity

    assert load_organization_team_identity(launched.team_id) == {
        "agent_group_name": "sample-expert-group", "display_name": "Sample",
    }
    assert launched.leader_id == f"leader-{launched.team_id}"
    assert launched.capabilities == ("frontend",)
    assert launched.to_dict()["team_id"] == launched.team_id

    assert runtime.activate_calls == [(launched.team_id, "sess-1")]
    assert runtime.pause_calls == [(launched.team_id, "sess-1")]
    assert runtime.stop_calls == []
    pooled = await runtime.pool.get(launched.team_id)
    assert pooled is not None
    assert pooled.agent.team_backend.team_name == launched.team_id
    assert agent_group_loader == {"resolve": 2, "load": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError("read only"), OSError("disk full"), ValueError("invalid identity"), RuntimeError("unexpected sidecar failure")])
async def test_identity_write_failure_does_not_rollback_activated_team(monkeypatch, error):
    from jiuwenswarm.agents.harness.team.expert_org import launcher as launcher_module

    warnings = Mock(wraps=launcher_module.logger.warning)
    monkeypatch.setattr(launcher_module.logger, "warning", warnings)
    runtime = _FakeRuntime(_FakeDb())
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(launcher, "_build_enriched_spec", build)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.expert_org.launcher.save_organization_team_identity", fail
    )
    launched = await launcher.launch(
        organization_id="org", agent_group_name="sample-expert-group", session_id="session"
    )
    assert await runtime.pool.get(launched.team_id) is not None
    assert runtime.pause_calls == [(launched.team_id, "session")]
    assert runtime.stop_calls == []
    assert any(
        "identity persistence failed" in call.args[0] and launched.team_id in call.args[1:]
        for call in warnings.call_args_list
    )


@pytest.mark.asyncio
async def test_launch_with_owner_uses_shared_db_for_task_and_message_managers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_db = _FakeDb("/tmp/org-owner.db")
    runtime = _FakeRuntime(shared_db)
    owner_agent = _FakeAgent("owner-team", shared_db)
    runtime.entries["owner-team"] = owner_agent

    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    launched = await launcher.launch(
        organization_id="org-1",
        agent_group_name="sample-expert-group",
        session_id="sess-1",
        display_name="Sample Experts",
        share_db_from_team_id="owner-team",
    )

    expert = runtime.entries[launched.team_id]
    assert expert.team_backend.db is shared_db
    assert expert.team_backend.task_manager.db is shared_db
    assert expert.team_backend.message_manager.db is shared_db
    assert expert.build_team_calls == [
        {
            "display_name": "Sample Experts",
            "desc": "expert group instruction",
            "leader_display_name": "Expert Leader",
            "leader_desc": "leader public",
        }
    ]
    assert runtime.pause_calls == [(launched.team_id, "sess-1")]


@pytest.mark.asyncio
async def test_launch_refuses_expert_roster_over_member_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.enterprise.team import member_limits

    shared_db = _FakeDb("/tmp/org-owner.db")
    runtime = _FakeRuntime(shared_db)
    runtime.entries["owner-team"] = _FakeAgent("owner-team", shared_db)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    class _PackageSpec:
        def __init__(self, team_name: str, member_count: int) -> None:
            self.team_name = team_name
            self.metadata = {"capabilities": []}
            self.storage = None
            self.leader = SimpleNamespace(display_name="Leader", desc="leader")
            self.predefined_members = [
                SimpleNamespace(member_name=f"expert-{index}")
                for index in range(member_count)
            ]

    async def _fake_build(**kwargs):
        return _PackageSpec(kwargs["team_id"], 6)

    async def _fake_limit(_session_id: str):
        return 5, object()

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)
    monkeypatch.setattr(member_limits, "resolve_session_member_limit", _fake_limit)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise", lambda: True
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.quota.team_quota_enabled", lambda: True
    )

    with pytest.raises(ValueError, match="该团队预设 7 人"):
        await launcher.launch(
            organization_id="org-1",
            agent_group_name="sample-expert-group",
            session_id="sess-1",
            share_db_from_team_id="owner-team",
        )

    # Refused before activation, so there is nothing to roll back.
    assert runtime.activate_calls == []
    assert runtime.stop_calls == []


@pytest.mark.asyncio
async def test_launch_refuses_oversized_roster_without_donor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.enterprise.team import member_limits

    runtime = _FakeRuntime(_FakeDb())
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    class _PackageSpec:
        def __init__(self, team_name: str, member_count: int) -> None:
            self.team_name = team_name
            self.metadata = {"capabilities": []}
            self.storage = None
            self.leader = SimpleNamespace(display_name="Leader", desc="leader")
            self.predefined_members = [
                SimpleNamespace(member_name=f"expert-{index}")
                for index in range(member_count)
            ]

    async def _fake_build(**kwargs):
        return _PackageSpec(kwargs["team_id"], 6)

    async def _fake_limit(_session_id: str):
        return 5, object()

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)
    monkeypatch.setattr(member_limits, "resolve_session_member_limit", _fake_limit)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.quota.team_quota_enabled", lambda: True
    )

    with pytest.raises(ValueError, match="该团队预设 7 人"):
        await launcher.launch(
            organization_id="org-1",
            agent_group_name="sample-expert-group",
            session_id="sess-1",
        )

    # Standalone expert Teams must be checked before activation too.
    assert runtime.activate_calls == []
    assert runtime.stop_calls == []


def test_attach_expert_member_guard_uses_runtime_team_id(monkeypatch) -> None:
    from jiuwenswarm.agents.harness.team.expert_org import launcher as launcher_module

    captured: dict[str, object] = {}

    def _attach(_agent, **kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.member_limits.attach_teammate_limit_guard",
        _attach,
    )

    owner = SimpleNamespace(user_id="user1")

    launcher_module._attach_expert_member_guard(
        object(), team_id="team-1", limit=5, owner=owner
    )

    assert captured == {"max_teammates": 5, "team_id": "team-1", "owner": owner}


def test_attach_expert_member_guard_uses_roster_without_owner(monkeypatch) -> None:
    from jiuwenswarm.agents.harness.team.expert_org import launcher as launcher_module

    captured: dict[str, object] = {}

    def _attach(_agent, **kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.member_limits.attach_teammate_limit_guard",
        _attach,
    )

    launcher_module._attach_expert_member_guard(
        object(), team_id="team-1", limit=5, owner=None
    )

    assert captured == {"max_teammates": 5, "team_id": "", "owner": None}


@pytest.mark.asyncio
async def test_launch_allocates_unique_team_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    shared_db = _FakeDb()
    runtime = _FakeRuntime(shared_db)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    first = await launcher.launch(
        organization_id="org",
        agent_group_name="frontend-group",
        session_id="s",
    )
    second = await launcher.launch(
        organization_id="org",
        agent_group_name="frontend-group",
        session_id="s",
    )
    assert first.team_id.startswith("org-expert-")
    assert second.team_id.startswith("org-expert-")
    assert first.team_id != second.team_id
    assert len(first.team_id.removeprefix("org-expert-")) == 12
    assert len(second.team_id.removeprefix("org-expert-")) == 12


@pytest.mark.asyncio
async def test_launch_does_not_stop_when_spec_build_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _FakeRuntime(_FakeDb())
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fail_build(**_kwargs):
        raise RuntimeError("spec build failed")

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fail_build)

    with pytest.raises(RuntimeError, match="spec build failed"):
        await launcher.launch(
            organization_id="org-1",
            agent_group_name="sample-expert-group",
            session_id="sess-1",
        )

    assert runtime.activate_calls == []
    assert runtime.stop_calls == []


@pytest.mark.asyncio
async def test_launch_rolls_back_when_activate_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_db = _FakeDb()
    runtime = _FakeRuntime(shared_db)
    runtime.fail_activate = True
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    with pytest.raises(RuntimeError, match="activate failed"):
        await launcher.launch(
            organization_id="org-1",
            agent_group_name="sample-expert-group",
            session_id="sess-1",
        )

    assert len(runtime.stop_calls) == 1
    stopped_team_id, stopped_session_id = runtime.stop_calls[0]
    assert stopped_team_id.startswith("org-expert-")
    assert stopped_session_id == "sess-1"
    assert await runtime.pool.get(stopped_team_id) is None


@pytest.mark.asyncio
async def test_stop_removes_team(monkeypatch: pytest.MonkeyPatch) -> None:
    shared_db = _FakeDb()
    runtime = _FakeRuntime(shared_db)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(kwargs["team_id"])

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    launched = await launcher.launch(
        organization_id="org-1",
        agent_group_name="g",
        session_id="sess-1",
    )
    await launcher.stop(team_id=launched.team_id, session_id="sess-1")
    assert await runtime.pool.get(launched.team_id) is None


@pytest.mark.asyncio
async def test_launch_requires_agent_group_name() -> None:
    launcher = JiuwenExpertTeamLauncher(runtime_manager=_FakeRuntime(_FakeDb()))
    with pytest.raises(ValueError, match="agent_group_name"):
        await launcher.launch(
            organization_id="org-1",
            agent_group_name="  ",
            session_id="sess-1",
        )


def test_verify_shared_database_rejects_mismatched_task_manager_db() -> None:
    shared_db = _FakeDb()
    other_db = _FakeDb("/other.db")
    launcher = JiuwenExpertTeamLauncher()
    expert_agent = _FakeAgent("expert", shared_db)
    expert_agent.team_backend.task_manager = SimpleNamespace(db=other_db)
    donor_backend = SimpleNamespace(db=shared_db)

    with pytest.raises(ValueError, match="task_manager must use the shared TeamDatabase"):
        launcher._verify_shared_database(expert_agent, donor_backend)


@pytest.mark.asyncio
async def test_organization_turn_rejects_group_outside_current_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    streamed: list[object] = []
    interacted: list[object] = []

    class _Agent:
        spec = SimpleNamespace(metadata={
            "expert_team": True,
            "agent_group_name": "finance",
            "channel_id": "web",
        })

        async def stream(self, inputs, session):
            streamed.append(inputs)
            yield SimpleNamespace(payload={"event_type": "chat.final"})

    entry = SimpleNamespace(
        agent=_Agent(),
        current_session_id="sess-1",
        state=RuntimeState.PAUSED,
    )

    class _Pool:
        async def get(self, team_id):
            assert team_id == "expert"
            return entry

    async def interact(*_args, **kwargs):
        interacted.append(kwargs)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.organization_packages.team_package_availability",
        lambda *_args, **_kwargs: {"available": True, "agent_group_name": "finance"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.allows",
        lambda kind, package_id: False,
    )
    launcher = JiuwenExpertTeamLauncher(
        runtime_manager=SimpleNamespace(pool=_Pool(), interact=interact)
    )

    assert await launcher.run_organization_turn("expert", "sess-1", {"query": "next"}) is False
    assert streamed == []
    assert interacted == []


@pytest.mark.asyncio
async def test_run_organization_turn_falls_back_for_owner_team() -> None:
    """Non-expert (owner) teams must use the default org runner, not return False."""
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    default_calls: list[tuple[str, str, object]] = []

    class _OwnerRuntime:
        def __init__(self) -> None:
            self.pool = SimpleNamespace(
                get=self._get,
            )

        async def _get(self, team_id: str):
            return SimpleNamespace(
                current_session_id="sess-owner",
                state=RuntimeState.PAUSED,
                agent=SimpleNamespace(
                    spec=SimpleNamespace(metadata={"capabilities": ["general"]}),
                ),
            )

        async def run_organization_turn(self, *, team_name: str, session_id: str, inputs: object) -> bool:
            default_calls.append((team_name, session_id, inputs))
            return True

    launcher = JiuwenExpertTeamLauncher(runtime_manager=_OwnerRuntime())
    ok = await launcher.run_organization_turn(
        "retry-claim-demo",
        "sess-owner",
        {"query": "org unclaimed expired"},
    )
    assert ok is True
    assert default_calls == [
        ("retry-claim-demo", "sess-owner", {"query": "org unclaimed expired"}),
    ]


@pytest.mark.asyncio
async def test_launch_reflects_metadata_capabilities_from_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_db = _FakeDb()
    runtime = _FakeRuntime(shared_db)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _fake_build(**kwargs):
        return _FakeSpec(
            kwargs["team_id"],
            metadata={"capabilities": ["finance", "risk"]},
        )

    monkeypatch.setattr(launcher, "_build_enriched_spec", _fake_build)

    launched = await launcher.launch(
        organization_id="org-1",
        agent_group_name="finance-group",
        session_id="sess-1",
    )
    assert launched.capabilities == ("finance", "risk")


@pytest.mark.asyncio
async def test_build_preserves_bootstrap_capabilities_after_swarm_enrichment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.agents.swarm import assembly

    monkeypatch.setattr(
        TeamManager,
        "load_default_team_spec",
        lambda _session_id, **kwargs: _FakeSpec("default"),
    )

    def _fake_enrich(spec, **_kwargs):
        spec.metadata = {**spec.metadata, "capabilities": ["finance"]}

    monkeypatch.setattr(assembly, "enrich_team_spec_for_swarm", _fake_enrich)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=SimpleNamespace())

    spec = await launcher._build_enriched_spec(
        team_id="expert-team",
        session_id="sess-1",
        agent_group_name="finance-group",
        agent_group_package=SimpleNamespace(capabilities=["finance"]),
        display_name=None,
        extra_capabilities=["group-member:business", "group-coordination"],
    )

    assert spec.metadata["capabilities"] == [
        "finance",
        "group-member:business",
        "group-coordination",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("group_policy", [False, True])
async def test_group_lifecycle_rail_is_an_opt_in_leader_spec(monkeypatch, group_policy):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.agents.swarm import assembly
    from jiuwenswarm.agents.swarm.group_org_lifecycle import organization_lifecycle_spec, POLICY
    from openjiuwen.harness.schema.deep_agent_spec import RailSpec

    monkeypatch.setattr(TeamManager, "load_default_team_spec", lambda _, **kwargs: _FakeSpec("default"))

    def _enrich(spec, **_kwargs):
        spec.agents = {
            "leader": SimpleNamespace(rails=[RailSpec(type="existing-leader")]),
            "worker": SimpleNamespace(rails=[RailSpec(type="existing-worker")]),
        }

    monkeypatch.setattr(assembly, "enrich_team_spec_for_swarm", _enrich)
    spec = await JiuwenExpertTeamLauncher()._build_enriched_spec(
        team_id="finance", session_id="group", agent_group_name="finance-group",
        agent_group_package=SimpleNamespace(capabilities=["finance"]), display_name=None,
        leader_rails=[organization_lifecycle_spec("finance")] if group_policy else None,
    )
    assert [rail.type for rail in spec.agents["leader"].rails] == (
        ["existing-leader", POLICY] if group_policy else ["existing-leader"]
    )
    assert [rail.type for rail in spec.agents["worker"].rails] == ["existing-worker"]


@pytest.mark.asyncio
@pytest.mark.parametrize("is_expert", [False, True])
async def test_organization_turn_routes_root_team_to_core_runtime(is_expert: bool) -> None:
    """An installed expert runner executes both ordinary and expert Root Team follow-ups."""
    calls = []
    agent = SimpleNamespace(spec=SimpleNamespace(metadata={"expert_team": is_expert}))
    entry = SimpleNamespace(agent=agent, current_session_id="sess-1")

    class _Pool:
        async def get(self, team_id):
            return entry if team_id == "ordinary-team" else None

    async def run_organization_turn(**kwargs):
        calls.append(kwargs)
        return True

    runtime = SimpleNamespace(pool=_Pool(), run_organization_turn=run_organization_turn)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)
    assert await launcher.run_organization_turn("ordinary-team", "sess-1", {"query": "review children"})
    assert calls == [{
        "team_name": "ordinary-team",
        "session_id": "sess-1",
        "inputs": {"query": "review children"},
    }]
    if not is_expert:
        assert not await launcher.run_organization_turn(
            "ordinary-team", "sess-1", {"query": "review children"}, source="org_expert_direct"
        )


@pytest.mark.asyncio
async def test_summary_background_turn_relays_model_frames() -> None:
    """Only the explicitly marked Summary Team uses the host event relay."""
    from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    relayed = []

    class _Agent:
        spec = SimpleNamespace(metadata={"summary_team": True, "channel_id": "web"})

        async def stream(self, inputs, session):
            yield SimpleNamespace(payload={"event_type": "chat.reasoning"})

    agent = _Agent()
    entry = SimpleNamespace(agent=agent, current_session_id="sess-1", state=RuntimeState.PAUSED)

    class _Pool:
        async def get(self, team_id):
            return entry

    async def _post_run():
        return None

    async def _activate(spec, session_id, inputs):
        return SimpleNamespace(
            agent=agent,
            action=SimpleNamespace(kind=RunActionKind.RESUME_FROM_PAUSE),
            session=SimpleNamespace(post_run=_post_run),
        )

    async def _finalize(**kwargs):
        return None

    runtime = SimpleNamespace(pool=_Pool(), activate=_activate, finalize=_finalize)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _relay(chunk, **kwargs):
        relayed.append((chunk.payload["event_type"], kwargs["team_id"]))
        return {"event_type": "chat.reasoning", "role": "leader"}

    launcher._relay_expert_chunk = _relay
    assert await launcher.run_organization_turn(
        "summary-team", "sess-1", {"query": "summarize"}, source="org_summary_background"
    )
    assert relayed == [("chat.reasoning", "summary-team")]


@pytest.mark.asyncio
async def test_root_summary_delivery_turn_relays_owner_output() -> None:
    """A Summary completion marker relays the Root Leader's verified delivery."""
    from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    received_inputs = []
    relayed = []

    class _Agent:
        spec = SimpleNamespace(metadata={"channel_id": "web"})

        async def stream(self, inputs, session):
            received_inputs.append(inputs)
            yield SimpleNamespace(payload={"event_type": "chat.final", "content": "verified report"})

    agent = _Agent()
    entry = SimpleNamespace(agent=agent, current_session_id="sess-1", state=RuntimeState.PAUSED)

    class _Pool:
        async def get(self, team_id):
            return entry

    async def _post_run():
        return None

    async def _activate(spec, session_id, inputs):
        return SimpleNamespace(
            agent=agent,
            action=SimpleNamespace(kind=RunActionKind.RESUME_FROM_PAUSE),
            session=SimpleNamespace(post_run=_post_run),
        )

    async def _finalize(**kwargs):
        return None

    runtime = SimpleNamespace(pool=_Pool(), activate=_activate, finalize=_finalize)
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime)

    async def _relay(chunk, **kwargs):
        relayed.append((chunk.payload["event_type"], kwargs["source"], kwargs["team_id"]))
        return {"event_type": "chat.final", "role": "leader"}

    launcher._relay_expert_chunk = _relay
    assert await launcher.run_organization_turn(
        "root-team", "sess-1", {"query": "deliver", "_org_relay_source": "org_root_delivery"}
    )
    assert received_inputs == [{"query": "deliver"}]
    assert relayed == [("chat.final", "org_root_delivery", "root-team")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "team_id", "owner_team_id", "ends_owner_processing"),
    [
        ("org_root_delivery", "owner-team", "owner-team", True),
        ("org_root_background", "owner-team", "owner-team", True),
        ("org_root_background", "expert-team", "owner-team", False),
        ("org_expert_background", "expert-team", "owner-team", False),
        ("org_summary_background", "summary-team", "owner-team", False),
    ],
)
async def test_org_turn_closes_only_owner_processing(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    team_id: str,
    owner_team_id: str,
    ends_owner_processing: bool,
) -> None:
    from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    from e2a.wire_codec import parse_agent_server_wire_chunk
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.message_handler.message_handler import MessageHandler
    from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda _session_id, **_kwargs: {"team_name": owner_team_id},
    )

    class _Agent:
        spec = SimpleNamespace(metadata={"channel_id": "web", "expert_team": True})

        async def stream(self, inputs, session):
            yield SimpleNamespace(payload={"event_type": "chat.final", "content": "done"})
            yield SimpleNamespace(payload={"event_type": "team.completed"})

    agent = _Agent()
    entry = SimpleNamespace(agent=agent, current_session_id="sess-1", state=RuntimeState.PAUSED)

    async def _get(_team_id):
        return entry

    async def _post_run():
        return None

    async def _activate(_spec, _session_id, _inputs):
        return SimpleNamespace(
            agent=agent,
            action=SimpleNamespace(kind=RunActionKind.RESUME_FROM_PAUSE),
            session=SimpleNamespace(post_run=_post_run),
        )

    async def _finalize(**_kwargs):
        return None

    runtime = SimpleNamespace(
        pool=SimpleNamespace(get=_get), activate=_activate, finalize=_finalize,
    )
    transport = SimpleNamespace(send_push=AsyncMock(return_value=True))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime, push_transport=transport)

    async def _relay(_chunk, **kwargs):
        await launcher.push_expert_payload(
            {"event_type": "chat.final", "content": "done"},
            team_id=team_id, session_id="sess-1", channel_id="web",
            round_id=kwargs["round_id"], frame_sequence=0, source=kwargs["source"],
        )
        return {"event_type": "chat.final", "role": "leader"}

    launcher._relay_expert_chunk = _relay
    assert await launcher.run_organization_turn(
        team_id, "sess-1", {"query": "finish", "_org_relay_source": source}, source=source,
    )

    pushes = [call.args[0] for call in transport.send_push.call_args_list]
    event_types = [push["payload"]["event_type"] for push in pushes]
    assert event_types == ["chat.processing_status", "chat.final", "org.turn_completed", "chat.processing_status"]
    assert pushes[0]["payload"]["is_processing"] is True
    assert pushes[-1]["payload"]["is_processing"] is False
    assert pushes[0]["payload"]["request_id"] == pushes[-1]["payload"]["request_id"]
    assert pushes[-1]["payload"]["source"] == source
    if ends_owner_processing:
        wire = build_server_push_wire(pushes[-1])
        chunk = parse_agent_server_wire_chunk(wire)
        message = MessageHandler._chunk_to_message(chunk, "sess-1")
        browser_event = WebChannel._build_event_payload(message, "chat.processing_status")
        assert browser_event["is_processing"] is False
        assert browser_event.get("is_complete", False) is False
        assert browser_event["team_id"] == team_id


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["team.idle", "team.completed", "eof", "error"])
@pytest.mark.parametrize("finalize_fails", [False, True])
async def test_summary_turn_closes_reasoning_after_an_earlier_final(ending, finalize_fails):
    """A report segment is not the end of a Summary Leader's tool loop."""
    from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    from e2a.wire_codec import parse_agent_server_wire_chunk
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.message_handler.message_handler import MessageHandler
    from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

    class Agent:
        spec = SimpleNamespace(metadata={"summary_team": True, "channel_id": "web"})

        async def stream(self, inputs, session):
            yield SimpleNamespace(payload={"event_type": "chat.final", "content": "report"})
            yield SimpleNamespace(payload={"event_type": "chat.reasoning", "content": "submit report"})
            if ending == "error":
                raise RuntimeError("submission failed")
            if ending != "eof":
                try:
                    yield SimpleNamespace(payload={"event_type": ending})
                finally:
                    runtime.finalize.assert_not_awaited()

    agent = Agent()
    entry = SimpleNamespace(agent=agent, current_session_id="session", state=RuntimeState.PAUSED)
    entry.interact_gate = SimpleNamespace(close_and_drain=AsyncMock())
    runtime = SimpleNamespace(
        pool=SimpleNamespace(get=AsyncMock(return_value=entry)),
        activate=AsyncMock(return_value=SimpleNamespace(
            agent=agent, action=SimpleNamespace(kind=RunActionKind.RESUME_FROM_PAUSE),
            session=SimpleNamespace(post_run=AsyncMock()),
        )),
        finalize=AsyncMock(side_effect=RuntimeError("finalize failed") if finalize_fails else None),
    )
    transport = SimpleNamespace(send_push=AsyncMock(return_value=True))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime, push_transport=transport)

    async def relay(chunk, **kwargs):
        await launcher.push_expert_payload(chunk.payload, **{
            key: value for key, value in kwargs.items() if key != "summary_task_id"
        })
        return {**chunk.payload, "role": "leader"}

    launcher._relay_expert_chunk = relay
    ok = await launcher.run_organization_turn(
        "summary-team", "session", {}, source="org_summary_background", request_id="round-1",
    )
    assert ok is (ending != "error")
    pushes = [call.args[0] for call in transport.send_push.call_args_list]
    assert [push["payload"]["event_type"] for push in pushes] == [
        "chat.processing_status", "chat.final", "chat.reasoning",
        "chat.error" if ending == "error" else "org.turn_completed", "chat.processing_status",
    ]
    terminal = pushes[-2]
    assert terminal["is_complete"] is False  # Do not close the shared Owner subscription.
    chunk = parse_agent_server_wire_chunk(build_server_push_wire(terminal))
    message = MessageHandler._chunk_to_message(chunk, "session")
    frame = object.__new__(WebChannel)._serialize_frame(message, None)
    assert frame["event"] == terminal["payload"]["event_type"]
    assert frame["payload"]["team_id"] == "summary-team"
    assert frame["payload"]["request_id"] == "round-1"
    if ending != "error":
        channel = object.__new__(WebChannel)
        channel._session_busy = {"session": True}
        channel._expert_processing_requests = {}
        channel._track_session_busy(message)
        assert channel.is_session_busy("session") is True
    runtime.finalize.assert_awaited_once()
    entry.interact_gate.close_and_drain.assert_awaited_once()
    runtime.activate.return_value.session.post_run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("source", ["org_expert_direct", "org_expert_background"])
@pytest.mark.parametrize("diagnostic_failure", [False, True])
async def test_cleanup_push_failure_preserves_turn_result_and_unregisters(monkeypatch, failed, source, diagnostic_failure):
    from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
    from openjiuwen.agent_teams.runtime.pool import RuntimeState
    from jiuwenswarm.server.runtime.organization_execution import active_turns
    if diagnostic_failure:
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.team.expert_org.turn_diagnostics.OrganizationTurnDiagnostics.stop",
            AsyncMock(side_effect=RuntimeError("diagnostic cleanup failed")),
        )

    async def stream(inputs, session):
        if failed:
            raise RuntimeError("model failed")
        if False:
            yield None
    agent = SimpleNamespace(spec=SimpleNamespace(metadata={"expert_team": True, "channel_id": "web"}), stream=stream)
    entry = SimpleNamespace(agent=agent, current_session_id="session", state=RuntimeState.PAUSED)
    runtime = SimpleNamespace(pool=SimpleNamespace(get=AsyncMock(return_value=entry)), finalize=AsyncMock(),
                              activate=AsyncMock(return_value=SimpleNamespace(agent=agent,
                                  action=SimpleNamespace(kind=RunActionKind.RESUME_FROM_PAUSE),
                                  session=SimpleNamespace(post_run=AsyncMock()))))
    async def send(push):
        if push["payload"].get("is_processing") is False:
            raise OSError("connection closed during cleanup")
        return True
    transport = SimpleNamespace(send_push=AsyncMock(side_effect=send))
    launcher = JiuwenExpertTeamLauncher(runtime_manager=runtime, push_transport=transport)
    monkeypatch.setattr(launcher, "_flush_expert_history", AsyncMock())
    monkeypatch.setattr(launcher, "_persist_expert_history", AsyncMock())
    assert await launcher.run_organization_turn("expert", "session", {}, source=source) is not failed
    assert active_turns("session") == []
    ids = [call.args[0]["request_id"] for call in transport.send_push.call_args_list]
    assert len(ids) == len(set(ids))
