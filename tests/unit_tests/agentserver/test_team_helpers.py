# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for team evolution monitor helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.runtime.background_task_controller import BackgroundTaskController
from openjiuwen.agent_teams.schema.status import MemberStatus
from openjiuwen.agent_teams.schema.team import TeamRole

from jiuwenswarm.agents.harness.team.handlers.workflow_state import (
    WorkflowAgentState,
    WorkflowPhaseState,
    WorkflowRunState,
)

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import evolution_helpers
from jiuwenswarm.server.runtime.agent_adapter import team_helpers


def _broadcast_recorder(events: list[dict], manager=None):
    async def _record(_channel_id, session_id: str, event: dict) -> None:
        events.append(event)

    return _record


async def _noop_broadcast(*_args, **_kwargs) -> None:
    return None


@pytest.fixture(autouse=True)
def _record_unattended_team_history(monkeypatch):
    """Keep unattended Team history writes out of the real session store.

    ``_UnattendedTeamRoundHistoryWriter`` fires whenever a fake manager's
    ``broadcast_event`` reports no waiter; without this blanket the affected
    tests would silently append records to ~/.jiuwenswarm.  Tests that
    assert on history records re-patch ``append_history_record`` on the
    same monkeypatch instance, which overrides this recorder.
    """
    recorded: list[dict] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kwargs: recorded.append(kwargs)
    )
    return recorded


def test_team_event_queue_is_bounded() -> None:
    queue = team_helpers._new_team_event_queue()

    assert queue.maxsize == team_helpers.TEAM_EVENT_QUEUE_MAXSIZE
    assert queue.maxsize > 0


def test_group_input_maps_expert_team_to_outer_leader_and_preserves_identity():
    request = SimpleNamespace(request_id="req-1", params={
        "type": "group_chat", "client_message_id": "stable-1", "body": "请分析",
        "mentions": ["alice", {"member_name": "bob"},
                     {"leader_member_name": "research_proxy"}, "alice"],
        "attachments": [{"path": "/workspace/report.txt"}],
    })
    payload = team_helpers._group_chat_input(request, "other")
    assert payload == {
        "type": "group_chat", "client_message_id": "stable-1", "body": "请分析",
        "mentions": ["alice", "bob", "research_proxy"],
        "attachments": [{"path": "/workspace/report.txt"}],
    }
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

    turn = UserTurn(text="other", channel="web", language="zh", files={})
    assert team_helpers._deliverable(turn, payload) is payload
    request.params = {"query": {"type": "group_chat", "body": "public"}}
    assert team_helpers._group_chat_input(request, "other")["client_message_id"] == "req-1"
    request.params = {"query": "normal", "mentions": ["alice"]}
    assert team_helpers._group_chat_input(request, "normal") is None
    request.params = {"type": "group_chat", "mentions": [{"display_name": "专家"}]}
    with pytest.raises(ValueError, match="core member name"):
        team_helpers._group_chat_input(request, "text")


@pytest.mark.parametrize("fields,error", [
    ({"body": 123}, "body must be a string"),
    ({"client_message_id": " "}, "requires client_message_id"),
    ({"attachments": {}}, "attachments must be an array"),
    ({"attachments": ["file.txt"]}, "attachments must contain JSON objects"),
])
def test_group_input_validates_without_core_payload_type(fields, error):
    request = SimpleNamespace(request_id="req-1", params={"type": "group_chat", **fields})
    with pytest.raises(ValueError, match=error):
        team_helpers._group_chat_input(request, "text")


@pytest.mark.anyio
@pytest.mark.parametrize("active,mentions", [(False, []), (True, []), (True, ["alice"])])
async def test_group_request_routes_without_prompt_and_finishes_public_ack(monkeypatch, active, mentions):
    started = active
    class Manager(_InactiveTeamRuntimeManagerMixin):
        def has_stream_task(self, session_id, *, generation: int | None = None):
            return started

        def is_runtime_active(self, session_id):
            return active

    manager = Manager()
    manager.get_swarm_enriched_team_spec = AsyncMock(
        return_value=SimpleNamespace(team_name="unit-team", enable_swarmflow=False),
    )
    manager.interact = AsyncMock(return_value=(True, None))
    queue = asyncio.Queue()
    queue.put_nowait({"event_type": "team.group_message.accepted", "client_message_id": "req-group"})
    async def start_stream(**kwargs):
        nonlocal started
        started = True
        return queue
    start = AsyncMock(side_effect=start_stream)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", start)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *args, **kwargs: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", Mock())
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", Mock())
    monkeypatch.setattr(team_helpers, "_handle_team_slash_command", AsyncMock(return_value=None))
    # AgentRequest (not SimpleNamespace): stream path uses dataclasses.replace().
    # Active follow-ups need TeamExecutionContext + waiter_kind=NONE so the
    # interact path does not attach an undrainable persistent waiter.
    group_params = {"type": "group_chat", "mentions": mentions}
    request = (
        _runtime_followup_request("session-group", "req-group", group_params)
        if active
        else AgentRequest(
            request_id="req-group",
            channel_id="web",
            session_id="session-group",
            metadata={},
            params={"mode": "team", **group_params},
        )
    )
    chunks = [chunk async for chunk in team_helpers.process_team_message_stream(
        request, {"query": "讨论"}, object(),
    )]
    payload = (manager.interact.await_args.args[1] if active else start.await_args.kwargs["query"])
    assert payload == {
        "type": "group_chat", "body": "讨论", "client_message_id": "req-group",
        "mentions": mentions, "attachments": [],
    }
    assert chunks[-1].is_complete
    assert any(chunk.payload and chunk.payload.get("event_type") == "team.group_message.accepted"
               for chunk in chunks)
    if not mentions:
        assert any(chunk.payload and chunk.payload.get("event_type") == "chat.processing_status"
                   and chunk.payload["is_complete"] for chunk in chunks)


def test_agent_group_selection_inherits_session_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": "finance-group"},
    )

    assert team_helpers._resolve_agent_group_selection(
        session_id="s",
        params={},
        is_first_request=False,
    ) == ("finance-group", False)


def test_agent_group_selection_binds_only_on_first_team_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {},
    )

    assert team_helpers._resolve_agent_group_selection(
        session_id="s",
        params={"agent_group_name": "sample-expert-group"},
        is_first_request=True,
    ) == ("sample-expert-group", True)

    with pytest.raises(ValueError, match="only be selected"):
        team_helpers._resolve_agent_group_selection(
            session_id="s",
            params={"agent_group_name": "sample-expert-group"},
            is_first_request=False,
        )


def test_agent_group_selection_rejects_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": "group-a"},
    )

    with pytest.raises(ValueError, match="cannot be changed"):
        team_helpers._resolve_agent_group_selection(
            session_id="s",
            params={"agent_group_name": "group-b"},
            is_first_request=True,
        )


def test_team_skill_selection_contract() -> None:
    assert team_helpers._resolve_team_skill_selection({}) is None
    assert team_helpers._resolve_team_skill_selection({"skills": []}) == []
    assert team_helpers._resolve_team_skill_selection(
        {"skills": [" review ", "review", "security"]}
    ) == ["review", "security"]

    for invalid in (None, "review", [""], [1], ["../review"]):
        with pytest.raises(ValueError):
            team_helpers._resolve_team_skill_selection({"skills": invalid})


@pytest.mark.parametrize("params", [None, {}, {"skills": []}])
def test_agent_group_skill_selection_preserves_package_skills(
    params: dict[str, Any] | None,
) -> None:
    assert team_helpers._resolve_team_skill_selection(
        params,
        agent_group_name="review-group",
    ) is None


@pytest.mark.parametrize("skills", [["review"], [" review ", "security"]])
def test_agent_group_skill_selection_rejects_extra_skills(skills: list[str]) -> None:
    with pytest.raises(ValueError, match="skills cannot be selected"):
        team_helpers._resolve_team_skill_selection(
            {"skills": skills},
            agent_group_name="review-group",
        )


@pytest.mark.parametrize("skills", [None, "review", {}])
def test_agent_group_skill_selection_still_requires_a_list(skills: Any) -> None:
    with pytest.raises(ValueError, match="skills must be a list"):
        team_helpers._resolve_team_skill_selection(
            {"skills": skills},
            agent_group_name="review-group",
        )


@pytest.mark.anyio
async def test_apply_team_skill_selection_is_visible_to_all_members(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from openjiuwen.agent_teams.skill.visibility import SCOPE_TEAM, read_skill_visibility

    from jiuwenswarm.server.runtime.skill.skill_manager import (
        _compose_workspace_skill_visibility,
    )

    skills_root = tmp_path / "skills"
    skill_dir = skills_root / "technical-review"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: technical-review\ndescription: Review proposals\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(team_helpers, "get_agent_skills_dir", lambda: skills_root)

    reloads: list[str] = []

    class _Manager:
        @staticmethod
        async def reload_team_skill_views(session_id: str) -> int:
            reloads.append(session_id)
            return 2

    team_path = tmp_path / "team-workspace" / "skills-visibility.json"
    spec = SimpleNamespace(
        team_name="review-team",
        build_context=SimpleNamespace(team_skill_visibility_path=str(team_path)),
    )

    await team_helpers._apply_team_skill_selection(
        team_manager=_Manager(),
        session_id="session-review",
        team_spec=spec,
        skill_names=["technical-review"],
    )

    visibility = read_skill_visibility(
        team_path,
        scope=SCOPE_TEAM,
        entity_id="review-team",
    )
    assert visibility.allow == ["technical-review"]
    assert visibility.deny == []
    assert reloads == ["session-review"]

    for member_name in ("leader", "architect", "risk-reviewer"):
        enabled, disabled = _compose_workspace_skill_visibility(
            member_path=tmp_path / member_name / "skills-visibility.json",
            member_id=member_name,
            team_path=team_path,
            team_id="review-team",
        )
        assert enabled == {"technical-review"}
        assert "technical-review" not in disabled

    # An explicit empty selection clears Team-level narrowing and restores the
    # visibility layer's default "inherit the library" behavior.
    await team_helpers._apply_team_skill_selection(
        team_manager=_Manager(),
        session_id="session-review",
        team_spec=spec,
        skill_names=[],
    )
    cleared = read_skill_visibility(
        team_path,
        scope=SCOPE_TEAM,
        entity_id="review-team",
    )
    assert cleared.allow == []
    assert cleared.deny == []


@pytest.mark.anyio
async def test_apply_team_skill_selection_rejects_unavailable_skill(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    monkeypatch.setattr(team_helpers, "get_agent_skills_dir", lambda: skills_root)
    team_path = tmp_path / "team-workspace" / "skills-visibility.json"
    spec = SimpleNamespace(
        team_name="review-team",
        build_context=SimpleNamespace(team_skill_visibility_path=str(team_path)),
    )

    with pytest.raises(ValueError, match="team skill not installed"):
        await team_helpers._apply_team_skill_selection(
            team_manager=object(),
            session_id="session-review",
            team_spec=spec,
            skill_names=["missing-skill"],
        )
    assert not team_path.exists()


def test_validate_installed_team_skills_rejects_globally_disabled_skill(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime import skill as skill_runtime

    skills_root = tmp_path / "skills"
    skill_dir = skills_root / "disabled-review"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: disabled-review\ndescription: Disabled\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(team_helpers, "get_agent_skills_dir", lambda: skills_root)
    monkeypatch.setattr(
        skill_runtime,
        "load_execution_disabled_skills",
        lambda: ["disabled-review"],
    )

    with pytest.raises(ValueError, match="team skill is disabled"):
        team_helpers._validate_installed_team_skills(["disabled-review"])


def test_persist_team_history_event_keeps_human_spawn_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_history_record",
        lambda **kwargs: persisted.append(kwargs),
    )

    team_helpers._persist_team_history_event(
        "web",
        "sess_werewolf",
        {
            "event_type": "team.member",
            "event": {
                "type": "team.member.spawned",
                "team_id": "werewolf",
                "member_id": "villager-human",
                "name": "人类玩家",
                "mode": "human",
                "status": "idle",
            },
        },
    )

    assert len(persisted) == 1
    assert persisted[0]["event_type"] == "team.member"
    assert persisted[0]["mode"] == "team"
    assert persisted[0]["extra"] == {
        "session_id": "sess_werewolf",
        "event": {
            "type": "team.member.spawned",
            "team_id": "werewolf",
            "member_id": "villager-human",
            "name": "人类玩家",
            "mode": "human",
            "status": "idle",
        },
    }


def test_persist_team_history_event_keeps_registered_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Created-but-unstarted members must survive a page refresh."""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_history_record",
        lambda **kwargs: persisted.append(kwargs),
    )

    team_helpers._persist_team_history_event(
        "web",
        "sess_roster",
        {
            "event_type": "team.member",
            "event": {
                "type": "team.member.registered",
                "team_id": "demo-team",
                "member_id": "analyst",
                "name": "Analyst",
                "status": "unstarted",
            },
        },
    )

    assert len(persisted) == 1
    assert persisted[0]["extra"]["event"]["type"] == "team.member.registered"
    assert persisted[0]["extra"]["event"]["member_id"] == "analyst"


@pytest.mark.anyio
async def test_read_team_roster_db_fallback_excludes_leader(monkeypatch):
    """The leader row carries role="teammate", so the fallback must exclude by name."""
    calls: list[dict[str, Any]] = []

    async def _fake_from_db(team_name: str, *, exclude_leader: bool = False):
        calls.append({"team_name": team_name, "exclude_leader": exclude_leader})
        return [{"member_id": "analyst", "status": "unstarted", "role": "teammate"}]

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers.TeamMonitorHandler,
        "get_member_list_from_db",
        staticmethod(_fake_from_db),
    )

    members = await team_helpers._read_team_roster("web", "sess-fallback", "demo-team")

    assert calls == [{"team_name": "demo-team", "exclude_leader": True}]
    assert [m["member_id"] for m in members] == ["analyst"]


class _InactiveTeamRuntimeManagerMixin:
    """Provide the session-scoped runtime state API for inactive test managers."""

    def __init__(self) -> None:
        self._test_rounds: dict[str, str] = {}
        self._test_startup_locks: dict[str, asyncio.Lock] = {}

    def get_startup_lock(self, session_id: str) -> asyncio.Lock:
        return self._test_startup_locks.setdefault(session_id, asyncio.Lock())

    def hold_idle(self, session_id: str, marker: dict) -> None:
        self.__dict__.setdefault("_test_held_idle", {})[session_id] = marker

    def pop_held_idle(self, session_id: str):
        return self.__dict__.setdefault("_test_held_idle", {}).pop(session_id, None)

    def get_background_task_controller(self, session_id: str):
        # Real TeamManager owns the per-session controller; the helpers reach it
        # through get_team_manager(), so a patched manager must serve one too.
        from openjiuwen.agent_teams.runtime.background_task_controller import BackgroundTaskController

        return self.__dict__.setdefault("_test_controllers", {}).setdefault(
            session_id, BackgroundTaskController()
        )

    @staticmethod
    def is_runtime_active(session_id: str) -> bool:
        _ = session_id
        return False

    @staticmethod
    def is_runtime_pending(session_id: str) -> bool:
        _ = session_id
        return False

    @staticmethod
    def clear_pending_runtime(session_id: str) -> None:
        _ = session_id

    def has_input_waiters(self, session_id: str) -> bool:
        # Fakes carry no attach-only bookkeeping, so every waiter is an
        # input waiter and the distinction collapses to has_waiters.
        return self.has_waiters(session_id)

    def has_interactive_waiter(self, session_id: str) -> bool:
        # Fakes model no exclusive (Heartbeat) waiters, so any registered
        # waiter counts as interactive.
        return self.has_waiters(session_id)

    def report_round_state(
        self,
        session_id: str,
        generation: int | None,
        *,
        running: bool,
    ) -> None:
        # Fakes own no round-state reporter; there is nothing to align.
        _ = session_id, generation, running

    @staticmethod
    def has_waiters(session_id: str) -> bool:
        return False

    @staticmethod
    def get_waiters(session_id: str) -> list[tuple[str, asyncio.Queue]]:
        return []

    @staticmethod
    def add_waiter(
        session_id: str,
        request_id: str,
        queue: asyncio.Queue,
        *,
        exclusive: bool = False,
        attach_only: bool = False,
        generation: int | None = None,
    ) -> None:
        pass

    @staticmethod
    def remove_waiter(
        session_id: str,
        request_id: str,
        *,
        generation: int | None = None,
    ) -> None:
        pass

    @staticmethod
    def broadcast_event(
        session_id: str, event: dict, *, channel_id: str | None = None
    ) -> None:
        pass

    def begin_round(
        self,
        session_id: str,
        request_id: str,
        **_kwargs: Any,
    ) -> None:
        self._test_rounds[session_id] = request_id

    async def release_round(
        self,
        session_id: str,
        request_id: str,
        *,
        generation: int | None = None,
    ) -> bool:
        _ = generation
        if self._test_rounds.get(session_id) != request_id:
            return False
        self._test_rounds.pop(session_id, None)
        return True

    def is_round_owner(self, session_id: str, request_id: str) -> bool:
        return self._test_rounds.get(session_id) == request_id

    def is_round_active(self, session_id: str) -> bool:
        return session_id in self._test_rounds

    async def abort_round(self, session_id: str, request_id: str) -> bool:
        return await self.release_round(session_id, request_id)

    @staticmethod
    def is_session_initialized(session_id: str) -> bool:
        return False

    @staticmethod
    def clear_session_initialized(session_id: str) -> None:
        pass

    @staticmethod
    def setdefault_cron_completion(session_id: str, default: dict) -> dict:
        return default

    @staticmethod
    def pop_cron_completion(session_id: str) -> dict | None:
        return None

    @staticmethod
    def get_cron_completion(session_id: str) -> dict | None:
        return None

    @staticmethod
    def get_team_evolution_watcher(session_id: str) -> asyncio.Task | None:
        return None

    @staticmethod
    def get_team_skill_rail(session_id: str):
        return None

    @staticmethod
    def get_team_evolution_enabled(session_id: str) -> bool:
        return True

    @staticmethod
    def get_monitor(session_id: str):
        return None

    @staticmethod
    def register_monitor(session_id: str, handler) -> None:
        pass

    @staticmethod
    def get_workflow_handler(session_id: str):
        return None

    @staticmethod
    def pop_workflow_handler(session_id: str):
        return None

    @staticmethod
    def register_workflow_handler(session_id: str, handler) -> None:
        pass

    @staticmethod
    def has_stream_task(
        session_id: str, *, generation: int | None = None
    ) -> bool:
        _ = generation
        return False

    @staticmethod
    def commit_runtime_ready(session_id: str, team_name: str) -> None:
        pass

    @staticmethod
    async def attach_distributed_hooks_for_runner_runtime(session_id: str, *args, **kwargs) -> None:
        pass

    @staticmethod
    def register_team_evolution_watcher(session_id: str, task) -> None:
        pass

    @staticmethod
    def pop_team_evolution_watcher(session_id: str):
        return None

    @staticmethod
    def pop_stream_task(
        session_id: str, *, generation: int | None = None
    ) -> asyncio.Task | None:
        _ = generation
        return None


class _FakeTransport:
    pushes: list[dict] = []

    def __init__(self):
        self.pushes = self.__class__.pushes

    async def send_push(self, payload: dict) -> None:
        self.pushes.append(payload)


class _FakeRail:
    def __init__(self, batches: list[list[object]], *, pending_first: bool = True):
        self._batches = list(batches)
        self._pending_first = pending_first
        self._drain_calls = 0
        self.drain_waits: list[bool] = []
        self.signal_trigger = True
        self.review_trigger = False
        self.auto_save = False

    async def drain_pending_approval_events(self, wait: bool = False, timeout: float | None = None):
        self._drain_calls += 1
        self.drain_waits.append(wait)
        if self._batches:
            return self._batches.pop(0)
        return []


class _FakeProgressOnlyRail(_FakeRail):
    def __init__(self):
        super().__init__(
            [
                [
                    SimpleNamespace(
                        type="llm_reasoning",
                        payload={
                            "request_id": "team_skill_evolve_timeout",
                            "content": "[Team Skill Evolution] progress",
                        },
                    )
                ],
            ],
            pending_first=False,
        )
        self.cleanup_calls = 0

    async def cleanup_background_tasks(self) -> None:
        self.cleanup_calls += 1


class _TeamHelpersTestApi:
    @staticmethod
    async def watch_team_evolution_and_push(
            channel_id: str | None,
            session_id: str,
            rail: object,
    ) -> None:
        watcher = getattr(team_helpers, "_watch_team_evolution_and_push")
        await watcher(channel_id, session_id, rail)

    @staticmethod
    def ensure_team_evolution_watcher(
            channel_id: str | None,
            session_id: str,
            *,
            source: str = "unknown",
    ) -> None:
        ensure_watcher = getattr(team_helpers, "ensure_team_evolution_watcher")
        ensure_watcher(channel_id, session_id, source=source)

    @staticmethod
    async def handle_team_slash_command(
            channel_id: str | None,
            session_id: str,
            query: str,
        **kwargs,
    ) -> dict[str, object] | None:
        handler = getattr(team_helpers, "_handle_team_slash_command")
        kwargs.setdefault("evolution_enabled", True)
        return await handler(channel_id, session_id, query, **kwargs)

    @staticmethod
    async def consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            **kwargs,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_stream_with_query")
        kwargs.setdefault("round_id", 1)
        await consumer(channel_id, session_id, spec, query, **kwargs)

    @staticmethod
    async def consume_monitor_events(
            channel_id: str | None,
            session_id: str,
            monitor_handler: object,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_monitor_events")
        await consumer(channel_id, session_id, monitor_handler)

    @staticmethod
    def extract_query_directives(query: str) -> tuple[str, bool, bool]:
        fn = getattr(team_helpers, "_extract_query_directives")
        return fn(query)

    @staticmethod
    async def consume_workflow_events(
            channel_id: str | None,
            session_id: str,
            workflow_handler: object,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_workflow_events")
        await consumer(channel_id, session_id, workflow_handler)

    @staticmethod
    def seed_cron_team_waiter(
            waiter_key: tuple[str, str],
            request_id: str,
    ) -> None:
        """Seed a cron waiter on the shared _CronFakeManager.

        waiter_key is (channel_id, session_id); the waiter is registered by
        session_id (matching production TeamManager.get_waiters).
        """
        _channel_id, session_id = waiter_key
        _CronFakeManager._waiters[session_id] = [(request_id, asyncio.Queue())]
        _CronFakeManager._completion.clear()

    @staticmethod
    def try_finish_cron_team_stream(
            channel_id: str | None,
            session_id: str,
            event: dict[str, object],
    ) -> None:
        fn = getattr(team_helpers, "_try_finish_cron_team_stream")
        fn(channel_id, session_id, event)

    @staticmethod
    def clear_cron_team_waiter(waiter_key: tuple[str, str]) -> None:
        _channel_id, session_id = waiter_key
        _CronFakeManager._waiters.pop(session_id, None)
        _CronFakeManager._completion.pop(session_id, None)


class _CronFakeManager(_InactiveTeamRuntimeManagerMixin):
    """Fake TeamManager with waiter + completion state for cron team stream tests."""

    _waiters: dict[str, list[tuple[str, asyncio.Queue]]] = {}
    _completion: dict[str, dict] = {}
    _stream_tasks: dict[str, asyncio.Task] = {}

    @classmethod
    def reset(cls) -> None:
        cls._waiters.clear()
        cls._completion.clear()
        cls._stream_tasks.clear()

    @classmethod
    def get_waiters(cls, session_id: str) -> list[tuple[str, asyncio.Queue]]:
        return cls._waiters.get(session_id, [])

    @classmethod
    def setdefault_cron_completion(cls, session_id: str, default: dict) -> dict:
        return cls._completion.setdefault(session_id, default)

    @classmethod
    def pop_cron_completion(cls, session_id: str) -> dict | None:
        return cls._completion.pop(session_id, None)

    @classmethod
    def get_cron_completion(cls, session_id: str) -> dict | None:
        return cls._completion.get(session_id)

    @classmethod
    def cron_completion_owner(cls, session_id: str, request_id: str) -> dict:
        return {"request_id": request_id, "stream_task": cls._stream_tasks.get(session_id)}

    @classmethod
    async def finish_cron_stream(cls, session_id: str, completion: dict, round_id) -> None:
        task = cls.pop_stream_task(session_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await team_helpers._broadcast_event("tui", session_id, {
            "event_type": "chat.processing_status", "is_processing": False, "rid": round_id,
        })
        cls.pop_cron_completion(session_id)

    @classmethod
    def pop_stream_task(cls, session_id: str, *, generation: int | None = None) -> asyncio.Task | None:
        return cls._stream_tasks.pop(session_id, None)


@pytest.fixture(autouse=True)
def single_skill_library(tmp_path, monkeypatch):
    """Point the single physical Skill library at this test's tmp directory.

    Teams no longer own a mirrored ``<team_workspace>/skills`` directory, so
    team slash commands resolve every Skill through ``get_agent_skills_dir()``.
    Redirecting it keeps the suite off the developer's real library.
    """
    library = _skill_library_dir(tmp_path)
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(team_helpers, "get_agent_skills_dir", lambda: library)
    return library


def _skill_library_dir(tmp_path):
    """Return the single physical Skill library used by these tests."""
    return tmp_path / "global-skills"


def _write_team_skill(tmp_path, name: str, *, records: list[dict] | None = None) -> str:
    skills_dir = _skill_library_dir(tmp_path)
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "kind: swarm-skill\n"
        "---\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    skill_dir.joinpath("evolutions.json").write_text(
        json.dumps(
            {
                "skill_id": name,
                "version": "1.0.0",
                "updated_at": "2026-06-11T00:00:00Z",
                "entries": records or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return str(skills_dir)


def _write_regular_skill(tmp_path, name: str, *, records: list[dict] | None = None) -> str:
    skills_dir = _skill_library_dir(tmp_path)
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    skill_dir.joinpath("evolutions.json").write_text(
        json.dumps(
            {
                "skill_id": name,
                "version": "1.0.0",
                "updated_at": "2026-06-11T00:00:00Z",
                "entries": records or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return str(skills_dir)


def _evolution_record(content: str, *, score: float = 1.0) -> dict:
    return {
        "id": "ev_test",
        "source": "user_correction",
        "timestamp": "2026-06-11T00:00:00Z",
        "context": "test",
        "change": {
            "section": "Instructions",
            "action": "append",
            "content": content,
            "target": "body",
        },
        "applied": False,
        "score": score,
        "usage_stats": {
            "times_presented": 0,
            "times_used": 0,
            "times_positive": 0,
            "times_negative": 0,
        },
        "summary": content,
    }



def _delivered_content(payload: Any) -> Any:
    """Return the user text carried by a team delivery.

    Team-wide input arrives as the same JSON envelope a single agent receives
    (see ``UserTurn.render``), so the user's own words are unwrapped for the
    assertion. Member-addressed messages are delivered verbatim and need no
    unwrapping.
    """
    if not isinstance(payload, str) or "{" not in payload:
        return payload
    try:
        return json.loads(payload[payload.index("{"):])["content"]
    except (ValueError, KeyError):
        return payload


def _delivered(calls: list) -> list:
    """Map recorded delivery calls to ``(session_id, user content)``."""
    return [(session_id, _delivered_content(payload)) for session_id, payload in calls]


def _runtime_followup_request(
    session_id: str,
    request_id: str,
    params: dict[str, Any] | None = None,
) -> AgentRequest:
    """Build a follow-up request shaped like a real Runtime-submitted one.

    Production follow-ups always carry a ``TeamExecutionContext`` and route
    waiter attachment through ``waiter_kind`` (``NONE`` for submit-only
    lanes). Tests that call ``process_team_message_stream`` without the
    context fall into the legacy no-context branch, where the
    ``has_interactive_waiter`` callable-probe attaches a waiter that plain
    interact-style fakes can never drain (no event source, stream task flag
    pinned True) — the stream then loops forever on ``request_queue.get``.
    """
    from jiuwenswarm.runtime.session.model import (
        TEAM_EXECUTION_CONTEXT_METADATA_KEY,
        SessionLifecycleContext,
        SessionWorkKind,
        TeamExecutionContext,
        TeamExecutionDetails,
        TeamWaiterKind,
    )

    context = TeamExecutionContext(
        session=SessionLifecycleContext(session_id=session_id, generation=1),
        execution_id=f"exec-{request_id}",
        request_id=request_id,
        work_kind=SessionWorkKind.TEAM_REQUEST,
        channel_id="web",
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
    )
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id=session_id,
        metadata={TEAM_EXECUTION_CONTEXT_METADATA_KEY: context},
        params={"mode": "team", **(params or {})},
    )



@pytest.mark.anyio
@pytest.mark.parametrize(
    ("signal_trigger", "auto_save"),
    [(False, False), (True, True)],
)
async def test_team_evolution_monitor_skips_without_pending_signal_approval(
        monkeypatch,
        signal_trigger: bool,
        auto_save: bool,
):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_req1", "questions": [{"header": "x"}]},
    )
    rail = _FakeRail([[approval_event]])
    rail.signal_trigger = signal_trigger
    rail.auto_save = auto_save

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )

    await _TeamHelpersTestApi.watch_team_evolution_and_push(
        "web",
        "sess-no-signal-approval",
        rail,
    )

    assert _FakeTransport.pushes == []
    assert rail.drain_waits == []


@pytest.mark.anyio
async def test_team_evolution_monitor_pushes_status_with_real_request_id(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_req1", "questions": [{"header": "x"}]},
    )
    reasoning_event = SimpleNamespace(
        type="llm_reasoning",
        payload={"content": "[Team Skill Evolution] started"},
    )
    rail = _FakeRail([[reasoning_event, approval_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda evt: {"event_type": "chat.reasoning", "content": evt.payload.get("content", "")},
    )

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-1", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    event_types = [push["payload"]["event_type"] for push in _FakeTransport.pushes]
    assert event_types == [
        "chat.evolution_status",
        "chat.ask_user_question",
        "chat.evolution_status",
    ]
    assert _FakeTransport.pushes[0]["request_id"] == "team_skill_evolve_req1"
    assert _FakeTransport.pushes[0]["payload"]["request_id"] == "team_skill_evolve_req1"
    assert _FakeTransport.pushes[2]["payload"]["status"] == "end"
    assert _FakeTransport.pushes[2]["payload"]["stage"] == "approval_required"
    assert rail.drain_waits
    assert set(rail.drain_waits) == {False}


@pytest.mark.anyio
async def test_team_evolution_monitor_waits_for_real_request_id(monkeypatch):
    _FakeTransport.pushes = []
    reasoning_event = SimpleNamespace(
        type="llm_reasoning",
        payload={"content": "[Team Skill Evolution] started"},
    )
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_real", "questions": [{"header": "x"}]},
    )
    rail = _FakeRail([[reasoning_event], [approval_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda evt: {"event_type": "chat.reasoning", "content": evt.payload.get("content", "")},
    )

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-1", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert [push["request_id"] for push in status_pushes] == [
        "team_skill_evolve_real",
        "team_skill_evolve_real",
    ]


@pytest.mark.anyio
async def test_team_evolution_monitor_starts_cycle_for_started_progress_without_request_id(
        monkeypatch,
):
    _FakeTransport.pushes = []
    progress_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "progress", "stage": "started"},
            "content": "[Team Skill Evolution] started",
        },
    )
    outcome_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": "failed"},
            "content": "failed before approval",
        },
    )
    rail = _FakeRail([[progress_event], [outcome_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-progress", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert status_pushes == []


@pytest.mark.anyio
async def test_team_evolution_monitor_maps_sdk_progress_stages(monkeypatch):
    _FakeTransport.pushes = []
    detecting_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_stages",
            },
            "request_id": "team_skill_evolve_stages",
            "content": "[Team Skill Evolution] detecting",
        },
    )
    generating_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_stages",
            },
            "request_id": "team_skill_evolve_stages",
            "content": "[Team Skill Evolution] generating",
        },
    )
    outcome_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": "completed"},
            "request_id": "team_skill_evolve_stages",
            "content": "done",
        },
    )
    rail = _FakeRail([[detecting_event], [generating_event], [outcome_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-stages", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == [
        "start",
        "end",
    ]
    assert [push["payload"]["stage"] for push in status_pushes] == [
        "generating",
        "completed",
    ]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_stages"}


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_meta_request_id_and_ends_on_cancelled(monkeypatch):
    _FakeTransport.pushes = []
    detecting_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "[Team Skill Evolution] detecting",
        },
    )
    generating_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "[Team Skill Evolution] generating",
        },
    )
    cancelled_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "cancelled",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "no actionable evolution signals detected",
        },
    )
    rail = _FakeRail(
        [[detecting_event], [generating_event], [cancelled_event]],
        pending_first=False,
    )

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-meta", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == [
        "start",
        "end",
    ]
    assert [push["payload"]["stage"] for push in status_pushes] == [
        "generating",
        "hidden",
    ]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_meta"}


@pytest.mark.anyio
async def test_team_evolution_monitor_filters_progress_by_request_id(monkeypatch):
    _FakeTransport.pushes = []
    request_a_detecting = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_a",
            },
            "content": "[Team Skill Evolution] detecting A",
        },
    )
    request_b_generating = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_b",
            },
            "content": "[Team Skill Evolution] generating B",
        },
    )
    request_a_generating = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_a",
            },
            "content": "[Team Skill Evolution] generating A",
        },
    )
    request_a_completed = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "completed",
                "request_id": "team_skill_evolve_a",
            },
            "content": "done A",
        },
    )
    rail = _FakeRail(
        [[request_a_detecting], [request_a_generating, request_b_generating], [request_a_completed]],
        pending_first=False,
    )

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-filter", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [(push["request_id"], push["payload"]["status"], push["payload"]["stage"]) for push in status_pushes] == [
        ("team_skill_evolve_a", "start", "generating"),
        ("team_skill_evolve_a", "end", "completed"),
    ]
    assert all("generating B" not in push["payload"].get("message", "") for push in status_pushes)


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_delivery_context_metadata(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_meta", "questions": [{"header": "x"}]},
    )
    rail = _FakeRail([[approval_event]], pending_first=False)
    recorded_calls: list[dict] = []

    def _fake_build_server_push_message(**kwargs):
        recorded_calls.append(dict(kwargs))
        message = dict(kwargs)
        message["channel_id"] = kwargs["fallback_channel_id"]
        message["metadata"] = {"route": "from-delivery-context"}
        return message

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "build_server_push_message",
        _fake_build_server_push_message,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-meta", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert recorded_calls
    assert all(call["session_id"] == "sess-meta" for call in recorded_calls)
    assert all(call["fallback_channel_id"] == "web" for call in recorded_calls)
    assert _FakeTransport.pushes
    assert all(push["metadata"] == {"route": "from-delivery-context"} for push in _FakeTransport.pushes)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "expected_stage"),
    [
        ("completed", "completed"),
        ("failed", "hidden"),
        ("timed_out", "hidden"),
    ],
)
async def test_team_evolution_monitor_reads_terminal_outcome_from_host_events(
        monkeypatch,
        status: str,
        expected_stage: str,
):
    _FakeTransport.pushes = []
    outcome_event = SimpleNamespace(
        type="chat.evolution_status",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": status},
            "request_id": "team_skill_evolve_outcome",
            "content": status,
        },
    )
    rail = _FakeRail([[outcome_event]], pending_first=True)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-outcome", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_outcome"}
    assert status_pushes[-1]["payload"]["stage"] == expected_stage
    assert status_pushes[-1]["payload"]["message"] == status


@pytest.mark.anyio
async def test_team_evolution_monitor_maps_noop_progress_to_no_evolution_generated(
        monkeypatch,
):
    _FakeTransport.pushes = []
    progress_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "progress", "stage": "completed"},
            "content": "No evolution signals detected",
        },
    )
    rail = _FakeRail([[progress_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-noop", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[-1]["payload"]["stage"] == "no_evolution_no_signal"


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_approval_request_id_without_provisional_start(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_real", "questions": [{"header": "x"}]},
    )

    class _PendingThenApprovalRail:
        def __init__(self):
            self._drain_calls = 0
            self.signal_trigger = True
            self.review_trigger = False
            self.auto_save = False

        async def drain_pending_approval_events(self, wait: bool = False, timeout: float | None = None):
            assert wait is False
            self._drain_calls += 1
            if self._drain_calls == 1:
                return [approval_event]
            return []

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push(
            "web",
            "sess-rebind",
            _PendingThenApprovalRail(),
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_starts = []
    approval_pushes = []
    for push in _FakeTransport.pushes:
        event_type = push["payload"]["event_type"]
        if event_type == "chat.ask_user_question":
            approval_pushes.append(push)
        if (
                event_type == "chat.evolution_status"
                and push["payload"]["status"] == "start"
        ):
            status_starts.append(push)
    assert len(status_starts) == 1
    assert status_starts[0]["request_id"] == "team_skill_evolve_real"
    assert approval_pushes[0]["request_id"] == "team_skill_evolve_real"
    assert approval_pushes[0]["payload"]["request_id"] == "team_skill_evolve_real"


@pytest.mark.anyio
async def test_team_evolution_monitor_keeps_idle_listener_after_timeout(monkeypatch):
    _FakeTransport.pushes = []
    rail = _FakeRail([], pending_first=True)

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 0.01)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push(
            "web",
            "sess-idle",
            rail,
        )
    )
    await asyncio.sleep(0.03)

    assert task.done() is False
    assert _FakeTransport.pushes == []
    assert rail.drain_waits
    assert set(rail.drain_waits) == {False}

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
async def test_team_evolution_monitor_times_out_after_idle_progress(monkeypatch):
    _FakeTransport.pushes = []
    rail = _FakeProgressOnlyRail()

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 0.01)

    await _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-timeout", rail)

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[0]["request_id"] == "team_skill_evolve_timeout"
    assert status_pushes[-1]["payload"]["stage"] == "hidden"
    assert "timed out" in status_pushes[-1]["payload"]["message"]
    assert rail.cleanup_calls == 1


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_sdk_timeout_before_legacy_fallback(monkeypatch):
    class _SdkTimeoutProgressRail(_FakeProgressOnlyRail):
        @property
        def evolution_total_timeout_secs(self) -> float:
            return 0.01

    _FakeTransport.pushes = []
    rail = _SdkTimeoutProgressRail()

    monkeypatch.setattr(
        "jiuwenswarm.runtime.host_services.RuntimeHostPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 100.0)
    monkeypatch.setattr(evolution_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_GRACE_SEC", 0.001)

    await asyncio.wait_for(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-sdk-timeout", rail),
        timeout=0.2,
    )

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[-1]["payload"]["stage"] == "hidden"
    assert rail.cleanup_calls == 1


@pytest.mark.anyio
async def test_ensure_team_evolution_watcher_starts_without_reasoning_gate(monkeypatch):
    registered: dict[str, asyncio.Task] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return SimpleNamespace(
                signal_trigger=True,
                review_trigger=False,
                auto_save=False,
            )

        @staticmethod
        def register_team_evolution_watcher(
                session_id: str,
                task: asyncio.Task,
        ) -> None:
            registered[session_id] = task

        @staticmethod
        def pop_team_evolution_watcher(session_id: str):
            return registered.pop(session_id, None)

    async def _fake_watch(channel_id, session_id, rail):
        await asyncio.sleep(3600)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_watch_team_evolution_and_push", _fake_watch)

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-2")

    watcher = registered["sess-2"]
    assert isinstance(watcher, asyncio.Task)
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher


@pytest.mark.anyio
async def test_ensure_team_evolution_watcher_defers_when_rail_missing(monkeypatch):
    deferred: list[str] = []

    class _FakeManager:
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return None

        @staticmethod
        def mark_team_evolution_watcher_deferred(session_id: str) -> None:
            deferred.append(session_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-missing", source="runtime_ready")

    assert deferred == ["sess-missing"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    (
        "signal_trigger",
        "review_trigger",
        "auto_save",
        "review_feedback_enabled",
        "should_start",
    ),
    [
        (False, False, False, False, False),
        (False, True, False, False, False),
        (True, False, False, False, True),
        (True, True, False, False, True),
        (True, False, True, False, False),
        (False, True, False, True, True),
        (False, True, True, True, True),
    ],
)
async def test_ensure_team_evolution_watcher_requires_host_visible_events(
        monkeypatch,
        signal_trigger: bool,
        review_trigger: bool,
        auto_save: bool,
        review_feedback_enabled: bool,
        should_start: bool,
):
    registered: dict[str, asyncio.Task] = {}

    class _Rail:
        pass

    _Rail.signal_trigger = signal_trigger
    _Rail.review_trigger = review_trigger
    _Rail.auto_save = auto_save
    _Rail.review_feedback_evolution_enabled = review_feedback_enabled

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return _Rail()

        @staticmethod
        def register_team_evolution_watcher(
                session_id: str,
                task: asyncio.Task,
        ) -> None:
            registered[session_id] = task

        @staticmethod
        def pop_team_evolution_watcher(session_id: str):
            return registered.pop(session_id, None)

    async def _fake_watch(channel_id, session_id, rail):
        await asyncio.sleep(3600)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_watch_team_evolution_and_push", _fake_watch)

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-1")

    if not should_start:
        assert registered == {}
        return

    watcher = registered["sess-1"]
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher


@pytest.mark.anyio
@pytest.mark.parametrize("activation_kind", ["resume", "create", "cold_recover", "new_team_in_session"])
async def test_consume_stream_with_query_launches_watcher_after_runtime_ready(monkeypatch, activation_kind):
    calls: list[str] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            calls.append(f"commit:{session_id}:{team_name}")

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append(
                f"hooks:{kwargs['session_id']}:{kwargs['team_name']}:{kwargs['channel_id']}"
            )

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            calls.append(f"clear:{session_id}")

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            calls.append(f"clear_active:{session_id}")

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None):
            calls.append(f"pop:{session_id}")
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            calls.append(f"register_workflow_handler:{session_id}")

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(kind="ready")

    monkeypatch.setattr(
        team_helpers.Runner,
        "run_agent_team_streaming",
        _fake_stream,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {
            "event_type": "team.runtime_ready",
            "team_name": "ready-team",
            "activation_kind": activation_kind,
        },
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "sync_team_identity_metadata",
        lambda **kwargs: calls.append(f"sync:{kwargs['session_id']}:{kwargs['ready_team_name']}"),
    )

    async def _fake_monitor(
            channel_id: str | None,
            session_id: str,
            team_name: str,
            hide_dm: bool = False,
            enable_swarmflow: bool = False,
    ) -> None:
        calls.append(f"monitor:{session_id}:{team_name}")

    monkeypatch.setattr(team_helpers, "ensure_monitor_handlers_for_active_runtime", _fake_monitor)

    async def _freeze(channel_id, session_id, team_name):
        calls.append(f"freeze:{session_id}:{team_name}")

    monkeypatch.setattr(team_helpers, "_broadcast_cold_recovered_task_freeze", _freeze)
    monkeypatch.setattr(
        team_helpers,
        "ensure_team_evolution_watcher",
        lambda channel_id, session_id, *, source="unknown": calls.append(
            f"watcher:{session_id}:{source}"
        ),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-runtime",
        SimpleNamespace(team_name="spec-team"),
        "hello",
    )

    expected = [
        "sync:sess-runtime:ready-team",
        "commit:sess-runtime:ready-team",
        "hooks:sess-runtime:ready-team:web",
        "monitor:sess-runtime:ready-team",
    ]
    if activation_kind in {"cold_recover", "new_team_in_session"}:
        expected.append("freeze:sess-runtime:ready-team")
    expected.append("watcher:sess-runtime:runtime_ready")
    assert calls[:len(expected)] == expected
    assert ("freeze:sess-runtime:ready-team" in calls) == (activation_kind in {"cold_recover", "new_team_in_session"})
    assert calls[-3:] == [
        "clear:sess-runtime",
        "clear_active:sess-runtime",
        "pop:sess-runtime",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("monitor_team", ["old-team", "other-team", None])
async def test_cold_recovered_task_freeze_persists_only_scoped_running_tasks(monkeypatch, monitor_team):
    tasks = [
        {"task_id": status, "status": status, "title": status}
        for status in ("planning", "in_progress", "in_review", "pending", "completed", "cancelled")
    ]
    persisted = []
    broadcasted = []

    async def _snapshot():
        return {"tasks": tasks, "team_id": monitor_team}

    monitor = SimpleNamespace(team_id=monitor_team, get_team_snapshot=_snapshot) if monitor_team else None
    manager = SimpleNamespace(get_monitor_handler=lambda sid: monitor)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_history_event", lambda channel, sid, event: persisted.append((channel, sid, event)))

    async def _broadcast(channel, sid, event):
        assert persisted[-1] == (channel, sid, event)
        broadcasted.append(event)

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast)
    await team_helpers._broadcast_cold_recovered_task_freeze("web", "session-old", "old-team")
    expected = ["planning", "in_progress", "in_review"] if monitor_team == "old-team" else []
    assert [event["event"]["task_id"] for event in broadcasted] == expected
    assert len(persisted) == len(expected)
    for event in broadcasted:
        assert event["session_id"] == "session-old"
        assert event["event"]["type"] == "team.task.interrupted"
        assert event["event"]["progress_frozen"] is True
        assert event["event"]["progress_frozen_reason"] == "runtime_unavailable"
    assert all("progress_frozen" not in task for task in tasks)


@pytest.mark.anyio
async def test_consume_stream_with_query_holds_input_for_completed_stream(monkeypatch):
    """team.completed holds new input until the producer's cleanup finishes.

    The leader is stopped once the team completes, while Core closes the
    interact gate only after finalize; without the hold a follow-up is
    delivered to the dead leader and surfaces the raw delivery error.
    """
    calls: list[str] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            calls.append(f"clear:{session_id}")

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            calls.append(f"clear_active:{session_id}")

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None):
            calls.append(f"pop:{session_id}")
            return None

        @staticmethod
        def begin_request_stop(session_id: str) -> None:
            calls.append(f"hold:{session_id}")

        @staticmethod
        def end_request_stop(session_id: str) -> None:
            calls.append(f"release:{session_id}")

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(payload={"event_type": "team.completed", "member_count": 1})
        calls.append("runner_finished")

    async def _fake_org_finalize(**kwargs):
        calls.append("org_finalize")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {"event_type": "team.completed", "member_count": 1},
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_org_finalize)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-completed-hold",
        SimpleNamespace(team_name="spec-team"),
        "hello",
    )

    # The hold is taken when completion is announced (before the runtime
    # markers clear) and released only after the producer popped the stream.
    assert "hold:sess-completed-hold" in calls
    # Runner owns finalization. An early org pause lets a background turn
    # reuse the leader before the old stream has finished.
    assert "runner_finished" in calls
    assert "org_finalize" not in calls
    assert calls.index("hold:sess-completed-hold") < calls.index("clear:sess-completed-hold")
    assert calls.index("pop:sess-completed-hold") < calls.index("release:sess-completed-hold")
    assert calls[-1] == "release:sess-completed-hold"


@pytest.mark.anyio
async def test_consume_stream_with_query_releases_completed_hold_when_cleanup_fails(monkeypatch):
    """A cleanup exception must not leave the completed-stream gate hanging."""
    calls: list[str] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        async def release_current_round(session_id: str) -> bool:
            calls.append("release_round")
            raise RuntimeError("cleanup exploded")

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            calls.append(f"clear:{session_id}")

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            calls.append(f"clear_active:{session_id}")

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None):
            calls.append(f"pop:{session_id}")
            return None

        @staticmethod
        def begin_request_stop(session_id: str) -> None:
            calls.append(f"hold:{session_id}")

        @staticmethod
        def end_request_stop(session_id: str) -> None:
            calls.append(f"release:{session_id}")

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(payload={"event_type": "team.completed", "member_count": 1})

    async def _fake_org_finalize(**kwargs):
        calls.append("org_finalize")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {"event_type": "team.completed", "member_count": 1},
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_org_finalize)

    with pytest.raises(RuntimeError, match="cleanup exploded"):
        await _TeamHelpersTestApi.consume_stream_with_query(
            "web",
            "sess-cleanup-fail",
            SimpleNamespace(team_name="spec-team"),
            "hello",
        )

    # The cleanup failure stays observable, and the registration drops plus
    # the gate release still ran in the independent finally: stale
    # registrations must not outlive the open gate, or the next message
    # would be routed as a follow-up of the dead runtime.
    assert "hold:sess-cleanup-fail" in calls
    assert "clear:sess-cleanup-fail" in calls
    assert "clear_active:sess-cleanup-fail" in calls
    assert "pop:sess-cleanup-fail" in calls
    assert calls[-1] == "release:sess-cleanup-fail"


@pytest.mark.anyio
async def test_consume_stream_with_query_idle_keeps_stream_resumable(monkeypatch):
    """team.idle must not take the teardown hold.

    An idle stream deliberately stays open and is woken by the next message;
    a hold taken there would block the very message that should resume it.
    """
    calls: list[str] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            calls.append(f"clear:{session_id}")

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            calls.append(f"clear_active:{session_id}")

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None):
            calls.append(f"pop:{session_id}")
            return None

        @staticmethod
        def begin_request_stop(session_id: str) -> None:
            calls.append(f"hold:{session_id}")

        @staticmethod
        def end_request_stop(session_id: str) -> None:
            calls.append(f"release:{session_id}")

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(payload={"event_type": "team.idle", "member_count": 1})

    async def _fake_org_finalize(**kwargs):
        calls.append("org_finalize")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {"event_type": "team.idle", "member_count": 1},
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_org_finalize)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-idle-resumable",
        SimpleNamespace(team_name="spec-team"),
        "hello",
    )

    assert "hold:sess-idle-resumable" not in calls
    assert "release:sess-idle-resumable" not in calls
    assert "pop:sess-idle-resumable" in calls


def test_sync_team_identity_metadata_persists_ready_team_for_any_activation(monkeypatch):
    updates: list[dict[str, object]] = []

    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: updates.append(kwargs))

    team_helpers.sync_team_identity_metadata(
        channel_id="web",
        session_id="sess-runtime",
        ready_team_name="ready-team",
        activation_kind="resume",
    )

    # 只写 team_name，不碰 metadata.mode（sync_team_identity_metadata 曾写死
    # mode="team" 会盖掉 chat 轮次落盘的 team.work.plan，制造 session.plan_status
    # 误报 false 的空窗）。
    assert updates == [
        {
            "session_id": "sess-runtime",
            "channel_id": "web",
            "team_name": "ready-team",
        }
    ]


def test_sync_team_identity_metadata_keeps_existing_conflicting_team(monkeypatch):
    updates: list[dict[str, object]] = []

    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda session_id: {"team_name": "existing-team"},
    )
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: updates.append(kwargs))

    team_helpers.sync_team_identity_metadata(
        channel_id="web",
        session_id="sess-runtime",
        ready_team_name="ready-team",
        activation_kind="resume",
    )

    assert updates == []


@pytest.mark.anyio
async def test_consume_monitor_events_only_broadcasts_monitor_events(monkeypatch):
    broadcasted: list[dict[str, object]] = []
    event = {"event_type": "team.task", "event": {"type": "team.task.completed", "task_id": "task-1"}}

    class _FakeMonitorEventHandler:
        def __init__(self, events: list[dict[str, object]]):
            self._events = list(events)

        async def events(self):
            for item in self._events:
                yield item

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    monitor_handler = _FakeMonitorEventHandler([event])
    await _TeamHelpersTestApi.consume_monitor_events("web", "sess-monitor", monitor_handler)

    assert broadcasted == [event]


@pytest.mark.anyio
async def test_handle_team_slash_command_returns_team_evolve_list_summary(tmp_path):
    skills_dir = _write_team_skill(
        tmp_path,
        "demo-skill",
        records=[_evolution_record("Improve retry flow\nSecond line", score=0.88)],
    )

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-list",
        "/evolve_list demo-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "answer"
    assert 'Skill "demo-skill"' in result["output"]
    assert "Improve retry flow" in result["output"]


@pytest.mark.anyio
async def test_handle_team_slash_command_allows_evolve_rollback(monkeypatch, tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    async def _fake_handler(query: str, context: object) -> dict[str, object]:
        assert _delivered_content(query) == "/evolve_rollback demo-skill latest"
        assert getattr(context, "mode") == "team"
        assert getattr(context, "skills_dir") == skills_dir
        return {"output": "team rollback handled", "result_type": "answer"}

    monkeypatch.setattr(team_helpers, "handle_evolution_slash_command", _fake_handler)

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-rollback",
        "/evolve_rollback demo-skill latest",
        skills_dir=skills_dir,
    )

    assert result == {"output": "team rollback handled", "result_type": "answer"}


@pytest.mark.anyio
async def test_process_team_message_stream_forwards_project_dir_and_handles_team_evolve_list(
    monkeypatch,
    tmp_path,
):
    _write_team_skill(
        tmp_path,
        "demo-skill",
        records=[_evolution_record("First summary line")],
    )
    captured_spec: list[object] = []
    captured_build_kwargs: list[dict[str, Any]] = []
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            captured_build_kwargs.append(kwargs)
            spec = SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )
            captured_spec.append(spec)
            return spec

    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda channel_id: _FakeManager()
    )

    request = AgentRequest(
        session_id="sess-team-stream",
        request_id="req-team-stream",
        channel_id="web",
        metadata=None,
        params={"mode": "team", "project_dir": str(project_dir)},
    )
    inputs = {
        "query": "/evolve_list demo-skill",
        "project_dir": str(project_dir),
    }

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    assert len(chunks) == 3
    assert chunks[0].payload is not None
    assert chunks[0].payload["event_type"] == "chat.final"
    assert 'Skill "demo-skill"' in chunks[0].payload["content"]
    assert chunks[1].payload == {
        "event_type": "chat.processing_status",
        "session_id": "sess-team-stream",
        "is_processing": False,
        "is_complete": True,
    }
    assert chunks[1].is_complete is False
    assert chunks[2].is_complete is True
    assert captured_spec
    assert captured_build_kwargs[0]["project_dir"] == str(project_dir)


@pytest.mark.anyio
async def test_process_team_message_stream_emits_deferred_marker_for_followup(monkeypatch):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-followup"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = _runtime_followup_request("sess-team-followup", "req-team-followup")
    inputs = {"query": "$human-reporter claim task"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-followup", "$human-reporter claim task"),
    ]
    # follow-up short stream emits chat.processing_status_deferred
    # to tell the Gateway not to auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    assert len(chunks) == 2
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-followup",
    }
    assert chunks[0].is_complete is False
    assert chunks[1].payload is None
    assert chunks[1].is_complete is True


def _followup_manager(session_id: str):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(current_session_id, *, generation: int | None = None) -> bool:
            assert current_session_id == session_id
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, current_session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((current_session_id, query))
            return True, None

    return _FakeManager


@pytest.mark.anyio
async def test_followup_rejects_bound_group_outside_current_expansion(monkeypatch):
    manager = _followup_manager("sess-revoked-group")
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager())
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": "finance"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.allows",
        lambda kind, package_id: False,
    )

    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            _runtime_followup_request("sess-revoked-group", "req-revoked"),
            {"query": "continue"},
            object(),
        )
    ]

    assert manager.interact_calls == []
    assert chunks[-1].is_complete is True
    assert chunks[0].payload["event_type"] == "chat.error"
    assert "finance" in chunks[0].payload["error"]


@pytest.mark.anyio
async def test_followup_delivers_when_bound_group_remains_current(monkeypatch):
    manager = _followup_manager("sess-kept-group")
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager())
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": "finance"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.allows",
        lambda kind, package_id: True,
    )

    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            _runtime_followup_request("sess-kept-group", "req-kept"),
            {"query": "continue"},
            object(),
        )
    ]

    assert _delivered(manager.interact_calls) == [("sess-kept-group", "continue")]
    assert chunks[0].payload["event_type"] == "chat.processing_status_deferred"


@pytest.mark.anyio
async def test_attach_only_skips_bound_group_expansion_check(monkeypatch):
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    checked: list[str] = []

    def _deny(kind, package_id):
        checked.append(package_id)
        return False

    async def _observe(**_kwargs):
        yield SimpleNamespace(
            payload={"event_type": "chat.delta", "content": "still running"},
            is_complete=False,
        )

    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda channel_id: _InactiveTeamRuntimeManagerMixin()
    )
    monkeypatch.setattr(team_helpers, "_consume_attach_only_stream", _observe)
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": "finance"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages.allows",
        _deny,
    )

    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            _runtime_followup_request(
                "sess-attach-revoked",
                "req-attach",
                params={TEAM_ATTACH_ONLY_PARAM: True},
            ),
            {"query": ""},
            object(),
        )
    ]

    assert checked == []
    assert chunks[0].payload["content"] == "still running"


class _RecordingAdmission:
    """Admission double that only records which entry point was taken."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def begin_team_session_message(self, session_id: str) -> None:
        self.calls.append(("begin_team_session_message", session_id))

    async def begin_team_user(self, session_id: str) -> None:
        self.calls.append(("begin_team_user", session_id))

    async def begin_user(self, session_id: str) -> None:
        self.calls.append(("begin_user", session_id))

    async def complete_team_user_submission(
        self, session_id: str, *, accepted: bool
    ) -> None:
        self.calls.append(("complete_team_user_submission", session_id))

    async def end_team_user(self, session_id: str) -> None:
        self.calls.append(("end_team_user", session_id))


async def _run_team_followup_stream(
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
) -> list[tuple[str, str]]:
    """Drive one follow-up team stream and return the admission calls made."""

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-mailbox"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    # mailbox/steer/plain turns arrive through the Runtime, so they carry the
    # execution context (waiter_kind=NONE) that routes follow-ups through the
    # real submit-only lane instead of the legacy no-context waiter attach.
    request = _runtime_followup_request("sess-team-mailbox", "session-message-sm-unit", params=params)

    admission = _RecordingAdmission()
    token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )
    try:
        async for _chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "ping"},
            object(),
        ):
            pass
    finally:
        team_helpers.reset_team_heartbeat_service(token)
    # The delivered text is the rendered cross-turn envelope; only assert the
    # original query content survived it (the exact envelope shape is covered
    # by user_prompt_builder's own tests).
    assert len(_FakeManager.interact_calls) == 1
    delivered_session, delivered_query = _FakeManager.interact_calls[0]
    assert delivered_session == "sess-team-mailbox"
    assert '"content": "ping"' in delivered_query
    return admission.calls


@pytest.mark.anyio
async def test_team_followup_session_message_uses_mailbox_admission(monkeypatch):
    from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY

    calls = await _run_team_followup_stream(
        monkeypatch,
        {"mode": "team", SESSION_MESSAGE_INTERNAL_KEY: {"message_id": "sm-unit"}},
    )

    # The mailbox turn must take its own admission lane instead of the
    # interactive team slot, which would wait for the mailbox marker that
    # this very turn holds (self-deadlock).
    assert ("begin_team_session_message", "sess-team-mailbox") in calls
    assert all(call[0] != "begin_team_user" for call in calls)
    assert all(call[0] != "begin_user" for call in calls)


@pytest.mark.anyio
async def test_team_followup_session_message_steer_uses_interactive_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY

    calls = await _run_team_followup_stream(
        monkeypatch,
        {
            "mode": "team",
            "input_mode": "steer",
            SESSION_MESSAGE_INTERNAL_KEY: {"message_id": "sm-steer"},
        },
    )

    assert ("begin_team_user", "sess-team-mailbox") in calls
    assert all(call[0] != "begin_team_session_message" for call in calls)
    assert all(call[0] != "begin_user" for call in calls)


@pytest.mark.anyio
async def test_team_followup_plain_user_takes_interactive_admission(monkeypatch):
    calls = await _run_team_followup_stream(monkeypatch, {"mode": "team"})

    assert ("begin_team_user", "sess-team-mailbox") in calls
    assert all(call[0] != "begin_team_session_message" for call in calls)


@pytest.mark.anyio
async def test_attach_only_stream_relays_events_across_rounds_and_detaches_on_close(monkeypatch):
    """Entering a running Team Session observes live output without input.

    The subscription must survive a round's terminal frame (mailbox-triggered
    follow-ups start later rounds) and remove its waiter when the response
    stream closes.
    """
    from jiuwenswarm.agents.harness.team import TeamManager
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    manager = TeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    spec_calls: list[str] = []

    async def _no_spec(**kwargs):
        spec_calls.append("spec")
        return SimpleNamespace(team_name="unit-team")

    monkeypatch.setattr(manager, "get_swarm_enriched_team_spec", _no_spec)

    request = AgentRequest(
        request_id="attach-1",
        channel_id="web",
        session_id="sess-attach",
        metadata=None,
        params={"mode": "team", TEAM_ATTACH_ONLY_PARAM: True},
    )

    payloads: list[Any] = []
    second_round_seen = asyncio.Event()

    async def _consume() -> None:
        async for chunk in team_helpers.process_team_message_stream(
            request, {"query": ""}, object(),
        ):
            payloads.append(chunk.payload)
            if (
                isinstance(chunk.payload, dict)
                and chunk.payload.get("content") == "round two"
            ):
                second_round_seen.set()

    consumer = asyncio.create_task(_consume())
    try:
        async def _wait_attached() -> None:
            while not manager.get_waiters("sess-attach"):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(_wait_attached(), timeout=2.0)

        await manager.broadcast_event(
            "sess-attach", {"event_type": "chat.delta", "content": "round one"},
        )
        await manager.broadcast_event(
            "sess-attach",
            {
                "event_type": "chat.processing_status",
                "session_id": "sess-attach",
                "is_processing": False,
                "is_complete": True,
            },
        )
        # The terminal frame must not end the subscription: a later
        # mailbox-triggered round is still observed.
        await manager.broadcast_event(
            "sess-attach", {"event_type": "chat.delta", "content": "round two"},
        )
        await asyncio.wait_for(second_round_seen.wait(), timeout=2.0)
    finally:
        consumer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await consumer

    relayed = [
        payload
        for payload in payloads
        if isinstance(payload, dict) and payload.get("event_type") == "chat.delta"
    ]
    assert [payload["content"] for payload in relayed] == ["round one", "round two"]
    terminals = [
        payload
        for payload in payloads
        if isinstance(payload, dict)
        and payload.get("event_type") == "chat.processing_status"
    ]
    assert any(payload.get("is_processing") is False for payload in terminals)
    # Closing the response stream detaches the waiter; the attach path never
    # assembled a team spec (no input is submitted, no runtime is created).
    assert manager.get_waiters("sess-attach") == []
    assert spec_calls == []


@pytest.mark.anyio
async def test_attach_waiter_counts_as_interactive_subscription():
    """An attach waiter is an interactive subscription.

    While it is attached, a user message from the same Session must not
    register a second waiter (``waiter_kind=NONE`` submit-only stream) —
    otherwise every event would reach the frontend twice.
    """
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    assert manager.has_interactive_waiter("sess-multi") is False

    # Two windows attached to the same Session (attach waiters).
    for request_id in ("attach-window-1", "attach-window-2"):
        manager.add_waiter("sess-multi", request_id, asyncio.Queue())

    assert manager.has_interactive_waiter("sess-multi") is True

    # An exclusive (Heartbeat) waiter must not count as interactive, but the
    # attach waiters keep the Session interactive for user turns.
    manager.add_waiter("sess-multi", "hb-run", asyncio.Queue(), exclusive=True)
    assert manager.has_interactive_waiter("sess-multi") is True


@pytest.mark.anyio
async def test_broadcast_selects_one_attach_only_waiter():
    """Multiple attach observers must not duplicate one Team event."""
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    first_queue = asyncio.Queue()
    second_queue = asyncio.Queue()
    manager.add_waiter(
        "sess-attach-fanout",
        "attach-1",
        first_queue,
        attach_only=True,
    )
    manager.add_waiter(
        "sess-attach-fanout",
        "attach-2",
        second_queue,
        attach_only=True,
    )

    first_event = {"event_type": "chat.final", "content": "first"}
    await manager.broadcast_event("sess-attach-fanout", first_event)

    assert await first_queue.get() == first_event
    assert second_queue.empty()

    manager.remove_waiter("sess-attach-fanout", "attach-1")
    fallback_event = {"event_type": "chat.final", "content": "fallback"}
    await manager.broadcast_event("sess-attach-fanout", fallback_event)

    assert await second_queue.get() == fallback_event


@pytest.mark.anyio
async def test_broadcast_prefers_input_waiter_over_attach_only_waiter():
    """An input response stream is the upstream owner while it is attached."""
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    attach_queue = asyncio.Queue()
    input_queue = asyncio.Queue()
    manager.add_waiter(
        "sess-input-owner",
        "attach-1",
        attach_queue,
        attach_only=True,
    )
    manager.add_waiter("sess-input-owner", "turn-1", input_queue)

    event = {"event_type": "chat.reasoning", "content": "working"}
    await manager.broadcast_event("sess-input-owner", event)

    assert attach_queue.empty()
    assert await input_queue.get() == event


@pytest.mark.anyio
async def test_attach_only_waiter_does_not_flip_first_request():
    """An attach-only waiter must not make a fresh input look like a follow-up.

    With the Team stream stopped, a user turn would otherwise take the
    follow-up path and stall on ``gate_closed`` against a dead runtime.
    """
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    manager.add_waiter("sess-attach", "attach-1", asyncio.Queue(), attach_only=True)
    manager.add_waiter("sess-attach", "attach-2", asyncio.Queue(), attach_only=True)

    # Attach waiters receive broadcasts, but no input-owning stream exists.
    assert manager.has_waiters("sess-attach") is True
    assert manager.has_input_waiters("sess-attach") is False

    # A real input-owning waiter joins, then detaches: the flag follows it.
    manager.add_waiter("sess-attach", "turn-1", asyncio.Queue())
    assert manager.has_input_waiters("sess-attach") is True
    manager.remove_waiter("sess-attach", "turn-1")
    assert manager.has_input_waiters("sess-attach") is False

    # Detaching the last attach waiter clears all waiter bookkeeping.
    manager.remove_waiter("sess-attach", "attach-1")
    manager.remove_waiter("sess-attach", "attach-2")
    assert manager.has_waiters("sess-attach") is False
    assert manager.has_input_waiters("sess-attach") is False


@pytest.mark.anyio
async def test_attach_only_stream_does_not_settle_a_starting_round(monkeypatch):
    """An observer arriving before stream creation cannot declare the session idle."""
    from jiuwenswarm.agents.harness.team import TeamManager
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    manager = TeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    reported: list[tuple[str, int | None, bool]] = []
    monkeypatch.setattr(
        manager,
        "report_round_state",
        lambda session_id, generation, *, running: reported.append(
            (session_id, generation, running)
        ),
    )

    request = AgentRequest(
        request_id="attach-idle-1",
        channel_id="web",
        session_id="sess-attach-idle",
        metadata=None,
        params={"mode": "team", TEAM_ATTACH_ONLY_PARAM: True},
    )

    async def _consume() -> None:
        async for _chunk in team_helpers.process_team_message_stream(
            request, {"query": ""}, object(),
        ):
            break

    consumer = asyncio.create_task(_consume())
    try:
        async def _wait_attached() -> None:
            while not manager.is_attach_waiter("sess-attach-idle", "attach-idle-1"):
                if consumer.done():
                    if consumer.cancelled():
                        raise AssertionError(
                            "attach-only consumer cancelled before registering waiter"
                        )
                    error = consumer.exception()
                    if error is not None:
                        raise AssertionError(
                            "attach-only consumer failed before registering waiter"
                        ) from error
                    raise AssertionError(
                        "attach-only stream ended before registering waiter"
                    )
                await asyncio.sleep(0.01)

        # The 2s budget is too tight once process_team_message_stream has
        # already spent most of it on config/bootstrap under CI coverage.
        await asyncio.wait_for(_wait_attached(), timeout=10.0)
    finally:
        consumer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await consumer

    assert reported == []


@pytest.mark.anyio
async def test_team_round_restart_commits_running_before_mutation():
    from jiuwenswarm.agents.harness.team import TeamManager
    from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
    from jiuwenswarm.runtime.session.model import (
        SessionExecutionHandle, SessionExecutionState, SessionWorkKind, TeamExecutionDetails, TeamWaiterKind,
    )
    from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter

    coordinator = RuntimeSessionCoordinator()
    manager = TeamManager()
    TeamSessionLifecycleAdapter(coordinator, manager)
    handle = SessionExecutionHandle(
        execution_id="owner", session_id="team-resume", request_id="first",
        generation=1, work_kind=SessionWorkKind.TEAM_REQUEST,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
    )
    registry = coordinator._registry
    registry.register(handle)
    registry.mark_running(handle)
    manager.begin_round("team-resume", "first", generation=1)
    await manager.release_current_round("team-resume")
    assert handle.state is SessionExecutionState.WAITING_FOR_INPUT
    commits = []
    registry.set_before_change(lambda snapshot: commits.append((handle.state, snapshot.state)))
    manager.begin_round("team-resume", "second", generation=1)
    assert commits == [(SessionExecutionState.WAITING_FOR_INPUT, SessionExecutionState.RUNNING)]
    assert handle.state is SessionExecutionState.RUNNING
    await manager.release_current_round("team-resume")


@pytest.mark.anyio
async def test_attach_only_stream_is_not_an_inflight_turn(monkeypatch):
    """An attach-only subscription observes; it must not count as a Team turn in flight.

    Entering a Team Session from Web opens this subscription and keeps it for
    the Session's lifetime. Counted as in flight, it never ends, so the
    Session stays busy and mode.set can never leave Team mode.
    """
    from jiuwenswarm.agents.harness.team import TeamManager, team_manager
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    manager = TeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_manager, "_team_manager", manager)
    request = AgentRequest(
        request_id="attach-observer-1",
        channel_id="web",
        session_id="sess-attach-observer",
        metadata=None,
        params={"mode": "team.work.normal", TEAM_ATTACH_ONLY_PARAM: True},
    )

    async def _consume() -> None:
        async for _chunk in team_helpers.process_team_message_stream(
            request, {"query": ""}, object(),
        ):
            break

    consumer = asyncio.create_task(_consume())
    try:
        async def _wait_attached() -> None:
            while not manager.is_attach_waiter("sess-attach-observer", "attach-observer-1"):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(_wait_attached(), timeout=2.0)
        assert manager.has_inflight_request("sess-attach-observer") is False
        assert team_manager.team_session_has_active_work("sess-attach-observer") is False
        assert team_manager.team_session_has_parked_request(
            "sess-attach-observer", {"attach-observer-1"},
        ) is True
    finally:
        consumer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await consumer
    assert manager.is_attach_waiter("sess-attach-observer", "attach-observer-1") is False


def test_report_round_state_requires_generation_and_match():
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    reports: list[tuple[str, int, bool]] = []
    manager.set_round_state_reporter(
        lambda session_id, generation, running: reports.append(
            (session_id, generation, running)
        )
    )

    # Without a generation there is no Runtime execution to align.
    manager.report_round_state("sess-a", None, running=False)
    assert reports == []

    # A bound generation is reported through.
    manager.bind_generation("sess-a", 3)
    manager.report_round_state("sess-a", 3, running=False)
    assert reports == [("sess-a", 3, False)]

    # A mismatched generation must not leak into the current generation.
    manager.report_round_state("sess-a", 2, running=True)
    assert reports == [("sess-a", 3, False)]


class _RejectedResult:
    """Falsy Runner deliver result carrying a rejection reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __bool__(self) -> bool:
        return False


@pytest.mark.anyio
async def test_interact_rolls_back_restored_runtime_on_gate_closed(monkeypatch):
    """A restored-but-unusable runtime must not stay in the active map.

    The pool entry can still read RUNNING/PAUSED while the input gate is
    closed (stream teardown window). Keeping the restored marker makes
    follow-up boundary retries loop on gate_closed until timeout and leaves
    a half-restored Session that reports busy (undeletable).
    """
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()

    async def _fake_resolve(session_id):
        return "team-unit", SimpleNamespace(state="RUNNING")

    monkeypatch.setattr(manager, "_resolve_resumable_runner_entry", _fake_resolve)

    class _Runner:
        @staticmethod
        async def interact_agent_team(payload, **kwargs):
            return _RejectedResult("gate_closed")

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    monkeypatch.setattr(team_manager_module, "Runner", _Runner)

    success, reason = await manager.interact("sess-race", "hello")

    assert success is False
    assert reason == "gate_closed"
    assert manager.is_runtime_active("sess-race") is False


@pytest.mark.anyio
async def test_interact_keeps_restored_runtime_when_delivery_succeeds(monkeypatch):
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()

    async def _fake_resolve(session_id):
        return "team-unit", SimpleNamespace(state="PAUSED")

    monkeypatch.setattr(manager, "_resolve_resumable_runner_entry", _fake_resolve)

    class _Runner:
        @staticmethod
        async def interact_agent_team(payload, **kwargs):
            return True

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    monkeypatch.setattr(team_manager_module, "Runner", _Runner)

    success, reason = await manager.interact("sess-resume", "hello")

    assert success is True
    assert reason is None
    assert manager.is_runtime_active("sess-resume") is True


@pytest.mark.anyio
async def test_interact_does_not_rollback_preexisting_active_runtime(monkeypatch):
    """Only a marker restored within the rejected call is rolled back."""
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    manager._active_team_names["sess-live"] = "team-live"

    class _Runner:
        @staticmethod
        async def interact_agent_team(payload, **kwargs):
            return _RejectedResult("gate_closed")

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    monkeypatch.setattr(team_manager_module, "Runner", _Runner)

    success, reason = await manager.interact("sess-live", "hello")

    assert success is False
    # The marker existed before this call; a rejected interact must not drop
    # another owner's registration.
    assert manager.is_runtime_active("sess-live") is True


@pytest.mark.anyio
async def test_heartbeat_team_followup_waits_for_real_round_and_routes_once(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-heartbeat"
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            async def _complete_round() -> None:
                await asyncio.sleep(0)
                await self.broadcast_event(
                    session_id,
                    {
                        "event_type": "chat.final",
                        "content": "otter",
                        "rid": 2,
                    },
                )
                await self.broadcast_event(
                    session_id,
                    {
                        "event_type": "chat.processing_status",
                        "session_id": session_id,
                        "rid": 2,
                        "is_processing": False,
                        "is_complete": True,
                    },
                )

            asyncio.create_task(_complete_round())
            return True, None

    manager = _FakeManager()
    browser_queue: asyncio.Queue = asyncio.Queue()
    manager.add_waiter("sess-team-heartbeat", "req-browser", browser_queue)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)

    request = AgentRequest(
        session_id="sess-team-heartbeat",
        request_id="hb-run-2",
        channel_id="web",
        metadata={"automation": {"kind": "heartbeat", "run_id": "hb-run-2"}},
        params={"mode": "team"},
        user_id="owner",
    )

    heartbeat_token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=object())
    )
    try:
        chunks = []
        async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "say another animal"},
            object(),
        ):
            chunks.append(chunk)
    finally:
        team_helpers.reset_team_heartbeat_service(heartbeat_token)

    payloads = [chunk.payload for chunk in chunks if chunk.payload is not None]
    assert [payload["event_type"] for payload in payloads] == [
        "chat.final",
        "chat.processing_status",
    ]
    assert payloads[0]["content"] == "otter"
    assert chunks[-1].is_complete is True
    assert browser_queue.empty()
    assert manager.is_round_active("sess-team-heartbeat") is False

    await manager.broadcast_event(
        "sess-team-heartbeat",
        {"event_type": "chat.final", "content": "interactive"},
    )
    assert (await browser_queue.get())["content"] == "interactive"


def _group_session_metadata(group_session_id: str):
    def _metadata(session_id, **_kwargs):
        return {"type": "group_chat"} if session_id == group_session_id else {}

    return _metadata


def test_group_heartbeat_detection_requires_heartbeat_in_group_session(monkeypatch):
    monkeypatch.setattr(team_helpers, "get_session_metadata", _group_session_metadata("sess-group"))
    heartbeat = {"automation": {"kind": "heartbeat", "run_id": "hb"}}

    def _request(session_id, metadata):
        return SimpleNamespace(session_id=session_id, metadata=metadata, params={})

    assert team_helpers._is_group_heartbeat_request(_request("sess-group", heartbeat)) is True
    assert team_helpers._is_group_heartbeat_request(_request("sess-team", heartbeat)) is False
    assert team_helpers._is_group_heartbeat_request(_request("sess-group", {})) is False


@pytest.mark.anyio
async def test_group_heartbeat_followup_wakes_leader_privately(monkeypatch):
    from openjiuwen.agent_teams.interaction.payload import GodViewMessage
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    delivered: list = []

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query, *, run_context=None):
            delivered.append(query)

            async def _complete_round() -> None:
                await asyncio.sleep(0)
                await self.broadcast_event(
                    session_id,
                    {"event_type": "chat.final", "content": "progress checked", "rid": 2},
                )
                await self.broadcast_event(
                    session_id,
                    {
                        "event_type": "chat.processing_status",
                        "session_id": session_id,
                        "rid": 2,
                        "is_processing": False,
                        "is_complete": True,
                    },
                )

            asyncio.create_task(_complete_round())
            return True, None

    manager = _FakeManager()
    manager.add_waiter("sess-group-heartbeat", "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(
        team_helpers, "get_session_metadata", _group_session_metadata("sess-group-heartbeat")
    )
    request = AgentRequest(
        session_id="sess-group-heartbeat",
        request_id="hb-run-group",
        channel_id="web",
        metadata={"automation": {"kind": "heartbeat", "run_id": "hb-run-group"}},
        params={"query": "check run_team progress", "automation": {"kind": "heartbeat"}},
        user_id="owner",
    )

    heartbeat_token = team_helpers.bind_team_heartbeat_service(SimpleNamespace(admission=object()))
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request, {"query": "check run_team progress"}, object()
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(heartbeat_token)

    assert len(delivered) == 1
    payload = delivered[0]
    # Never a public group broadcast authored as the user.
    assert isinstance(payload, GodViewMessage)
    assert "check run_team progress" in payload.body
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_group_heartbeat_skips_cold_start_without_live_runtime(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        async def get_swarm_enriched_team_spec(self, **kwargs):
            raise AssertionError("a group heartbeat must not build a runtime")

        async def interact(self, session_id: str, query, *, run_context=None):
            raise AssertionError("a group heartbeat must not be delivered without a runtime")

    async def _prepare(**kwargs):
        return team_helpers._FirstTeamRequestPreparation(
            recovered_runtime=False, query=kwargs["query"], hide_dm=False, debug=False,
        )

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_prepare_first_team_request", _prepare)
    monkeypatch.setattr(
        team_helpers, "get_session_metadata", _group_session_metadata("sess-group-cold")
    )
    run_streaming = AsyncMock()
    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", run_streaming)
    request = AgentRequest(
        session_id="sess-group-cold",
        request_id="hb-run-cold",
        channel_id="web",
        metadata={"automation": {"kind": "heartbeat", "run_id": "hb-run-cold"}},
        params={"query": "check progress"},
        user_id="owner",
    )

    heartbeat_token = team_helpers.bind_team_heartbeat_service(SimpleNamespace(admission=object()))
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request, {"query": "check progress"}, object()
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(heartbeat_token)

    assert [chunk.payload for chunk in chunks] == [None]
    assert chunks[-1].is_complete is True
    run_streaming.assert_not_called()

@pytest.mark.anyio
async def test_interactive_followup_attaches_after_headless_heartbeat(monkeypatch):
    """A user can consume a stream whose only previous waiter was Heartbeat."""
    from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
        SessionRunAdmission,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return session_id == "sess-headless-first"

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            return True, None

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    admission = SessionRunAdmission()
    # AgentRequest (not SimpleNamespace): the team stream path runs
    # dataclasses.replace() on the request, which only accepts dataclasses.
    request = AgentRequest(
        request_id="req-user-after-heartbeat",
        channel_id="web",
        session_id="sess-headless-first",
        metadata={},
        params={"mode": "team"},
        user_id="owner",
    )

    heartbeat_token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )
    try:
        response_stream = team_helpers.process_team_message_stream(
            request,
            {"query": "continue visibly"},
            object(),
        )
        first_event = asyncio.create_task(anext(response_stream))
        for _ in range(100):
            waiters = manager.get_waiters("sess-headless-first")
            if waiters:
                break
            await asyncio.sleep(0.01)
        assert manager.has_interactive_waiter("sess-headless-first") is True
        request_queue = waiters[0][1]
        await request_queue.put({"event_type": "chat.final", "content": "visible"})
        await request_queue.put(
            {
                "event_type": "chat.processing_status",
                "is_processing": False,
                "is_complete": True,
            }
        )
        await admission.end_team_user("sess-headless-first")
        first = await asyncio.wait_for(first_event, timeout=1.0)
        second = await asyncio.wait_for(anext(response_stream), timeout=1.0)

        assert first.payload == {"event_type": "chat.final", "content": "visible"}
        assert second.payload["event_type"] == "chat.processing_status"
        assert second.payload["is_complete"] is True
        assert admission.is_user_active("sess-headless-first") is False

        await response_stream.aclose()
    finally:
        team_helpers.reset_team_heartbeat_service(heartbeat_token)
    assert manager.has_waiters("sess-headless-first") is False


@pytest.mark.anyio
async def test_cancelled_heartbeat_followup_aborts_submitted_team_round(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    progress = {"event_type": "chat.processing_status", "is_processing": True}

    class _FakeManager(TeamManager):
        aborted: tuple[str, str] | None = None

        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            await self.broadcast_event(session_id, progress)
            return True, None

        async def abort_round(self, session_id: str, request_id: str) -> bool:
            self.aborted = (session_id, request_id)
            return await self.release_round(session_id, request_id)

    manager = _FakeManager()
    manager.add_waiter("sess-team-cancel", "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    request = AgentRequest(
        session_id="sess-team-cancel",
        request_id="hb-run-cancel",
        channel_id="web",
        metadata={"automation": {"kind": "heartbeat", "run_id": "hb-run-cancel"}},
        params={"mode": "team"},
        user_id="owner",
    )

    async def _consume() -> None:
        heartbeat_token = team_helpers.bind_team_heartbeat_service(
            SimpleNamespace(admission=object())
        )
        try:
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "continue"},
                object(),
            ):
                if chunk.payload == progress:
                    # Cancel after the accepted round delivers its first event.
                    task.cancel()
        finally:
            team_helpers.reset_team_heartbeat_service(heartbeat_token)

    task = asyncio.create_task(_consume())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=30)

    assert manager.aborted == ("sess-team-cancel", "hb-run-cancel")
    assert manager.is_round_active("sess-team-cancel") is False


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["team", "team.plan", "team.code.plan"])
@pytest.mark.parametrize("completion_timing", ["after_ack", "final_before_ack", "terminal_before_ack"])
async def test_interactive_team_followup_uses_round_only_for_lifecycle(
    monkeypatch, mode, completion_timing,
):
    from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
        SessionRunAdmission,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            # Plan skip can finish without a model call, before interact returns.
            if completion_timing != "after_ack":
                await self.broadcast_event(
                    session_id, {"event_type": "chat.final", "content": "continued"},
                )
            if completion_timing == "terminal_before_ack":
                await self.broadcast_event(
                    session_id,
                    {
                        "event_type": "chat.processing_status",
                        "is_processing": False,
                        "is_complete": True,
                    },
                )
            return True, None

    manager = _FakeManager()
    browser_queue = asyncio.Queue()
    manager.add_waiter("sess-team-user", "req-browser", browser_queue)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    admission = SessionRunAdmission()
    request = AgentRequest(
        session_id="sess-team-user",
        request_id="req-user-followup",
        channel_id="web",
        metadata={},
        params={"mode": mode},
        user_id="owner",
    )

    heartbeat_token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "continue"},
                object(),
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(heartbeat_token)

    assert chunks[0].payload["event_type"] == "chat.processing_status_deferred"
    if completion_timing == "terminal_before_ack":
        # A late acknowledgement must not resurrect an already completed round.
        assert manager.is_round_active("sess-team-user") is False
        assert admission.is_user_active("sess-team-user") is False
        assert browser_queue.get_nowait()["event_type"] == "chat.final"
        assert browser_queue.get_nowait()["is_processing"] is False
        return
    # The user admission is retained until the actual Team round terminates,
    # even though the short follow-up transport has already returned.
    assert admission.is_user_active("sess-team-user") is True
    assert manager.is_round_active("sess-team-user") is True

    terminal_token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )
    try:
        if completion_timing == "after_ack":
            await team_helpers._broadcast_event(
                "web",
                "sess-team-user",
                {"event_type": "chat.final", "content": "continued"},
            )
        await team_helpers._broadcast_event(
            "web",
            "sess-team-user",
            {
                "event_type": "chat.processing_status",
                "is_processing": False,
                "is_complete": True,
            },
        )
    finally:
        team_helpers.reset_team_heartbeat_service(terminal_token)
    assert manager.is_round_active("sess-team-user") is False
    assert admission.is_user_active("sess-team-user") is False
    assert browser_queue.get_nowait()["event_type"] == "chat.final"
    assert browser_queue.get_nowait()["is_processing"] is False


@pytest.mark.anyio
async def test_interactive_team_round_created_without_heartbeat_admission_or_mcp_turn(
    monkeypatch,
):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            return True, None

    session_id = "sess-no-heartbeat-round"
    manager = _FakeManager()
    browser_queue = asyncio.Queue()
    manager.add_waiter(session_id, "req-browser", browser_queue)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(
        "jiuwenswarm.common.team_mcp_auth.team_mcp_turn_from_config",
        lambda *args, **kwargs: None,
    )
    request = AgentRequest(
        session_id=session_id,
        request_id="req-no-heartbeat",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
        user_id="owner",
    )
    token = team_helpers.bind_team_heartbeat_service(None)
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "continue"},
                object(),
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(token)

    assert chunks[0].payload["event_type"] == "chat.processing_status_deferred"
    assert manager.is_round_active(session_id) is True
    assert manager.active_round_request_id(session_id) == "req-no-heartbeat"
    await manager.release_round(session_id, "req-no-heartbeat")
    assert manager.is_round_active(session_id) is False


@pytest.mark.anyio
async def test_interactive_team_round_released_when_interact_rejected_without_admission(
    monkeypatch,
):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            return False, "rejected"

    session_id = "sess-rejected-no-heartbeat"
    manager = _FakeManager()
    manager.add_waiter(session_id, "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(
        "jiuwenswarm.common.team_mcp_auth.team_mcp_turn_from_config",
        lambda *args, **kwargs: None,
    )
    request = AgentRequest(
        session_id=session_id,
        request_id="req-rejected-no-heartbeat",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
        user_id="owner",
    )
    token = team_helpers.bind_team_heartbeat_service(None)
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "continue"},
                object(),
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(token)

    assert chunks[0].payload["event_type"] == "chat.error"
    assert chunks[-1].is_complete is True
    assert manager.is_round_active(session_id) is False


@pytest.mark.anyio
async def test_interactive_team_followup_reopens_round_without_heartbeat_admission(
    monkeypatch,
):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            self.record_accepted_activity_epoch(session_id, "stream-1", 1)
            await self.release_round(session_id, "req-reopen")
            return True, None

    session_id = "sess-reopen-no-heartbeat"
    manager = _FakeManager()
    manager.add_waiter(session_id, "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(
        "jiuwenswarm.common.team_mcp_auth.team_mcp_turn_from_config",
        lambda *args, **kwargs: None,
    )
    request = AgentRequest(
        session_id=session_id,
        request_id="req-reopen",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
        user_id="owner",
    )
    token = team_helpers.bind_team_heartbeat_service(None)
    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "continue"},
                object(),
            )
        ]
    finally:
        team_helpers.reset_team_heartbeat_service(token)

    assert chunks[0].payload["event_type"] == "chat.processing_status_deferred"
    assert manager.is_round_active(session_id) is True
    assert manager.is_round_owner(session_id, "req-reopen") is True
    await manager.release_round(session_id, "req-reopen")


@pytest.mark.anyio
async def test_enterprise_followup_submits_without_taking_the_session_waiter(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.enterprise.team.session_live import (
        stop_team_session_live,
    )

    class _FakeManager(TeamManager):
        def __init__(self) -> None:
            super().__init__()
            self.stream_alive = True
            self.waiter_ids: list[str] = []

        def has_stream_task(self, session_id: str) -> bool:
            return self.stream_alive

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str):
            self.waiter_ids = [
                request_id
                for request_id, _queue in self._pending_waiters.get(session_id, ())
            ]
            await self.broadcast_event(
                session_id,
                {"event_type": "chat.delta", "content": "四人团队"},
            )
            self.stream_alive = False
            return True, None

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    request = AgentRequest(
        session_id="sess-enterprise-followup",
        request_id="req-user-followup",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
        req_method=ReqMethod.CHAT_SEND,
        user_id="owner",
    )

    try:
        chunks = [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": "帮我创建一个4人团队"},
                object(),
            )
        ]
    finally:
        await stop_team_session_live("sess-enterprise-followup")

    assert manager.waiter_ids == ["team-session-live:sess-enterprise-followup"]
    assert any(
        isinstance(chunk.payload, dict)
        and chunk.payload.get("event_type") == "chat.processing_status_deferred"
        for chunk in chunks
    )
    assert all(
        not (isinstance(chunk.payload, dict) and chunk.payload.get("content") == "四人团队")
        for chunk in chunks
    )


@pytest.mark.anyio
@pytest.mark.parametrize("first_outcome", ["success", "error", "cancel", "before_publication", "after_publication"])
async def test_concurrent_team_cold_start_delivers_output_once(monkeypatch, first_outcome):
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        HOST_USER_ORIGIN_EXTERNAL,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
        TEAM_USER_TURN_KEY,
        UserTurn,
    )

    mixed = first_outcome in {"before_publication", "after_publication"}
    first_succeeds = first_outcome not in {"error", "cancel"}
    published = asyncio.Event()
    second_at_lock = asyncio.Event()
    admitted, notices, specs = [], [], []
    tasks = []

    def mixed_capabilities():
        return {"enable_hitt": True, "enable_bridge": True, "external_cli_agents": ["codex"]}

    preparing = asyncio.Event()
    allow_prepare = asyncio.Event()
    second_entered = asyncio.Event()
    interacted = asyncio.Event()
    runner_started = asyncio.Event()
    emit_output = asyncio.Event()
    starts = []
    interactions = []
    spec_calls = []

    class _FakeManager(TeamManager):
        def get_startup_lock(self, session_id):
            if mixed and len(tasks) == 2 and asyncio.current_task() is tasks[1]:
                second_at_lock.set()
            return super().get_startup_lock(session_id)

        def accept_smart_permission_turn(self, *args, **kwargs):
            state = super().accept_smart_permission_turn(*args, **kwargs)
            if mixed and not any(state is item for item in admitted):
                admitted.append(state)
            return state

        async def get_swarm_enriched_team_spec(self, **kwargs):
            spec_calls.append(kwargs["request_id"])
            spec = SimpleNamespace(team_name="unit-team", enable_swarmflow=False, agents={})
            if mixed:
                state = self.get_smart_permission_session(session_id)
                first = kwargs["request_id"] == "req-weather"
                if first:
                    assert state is not None
                    state.close()
                else:
                    assert state is None
                vars(spec).update(mixed_capabilities(), metadata={"team_smart_permission_fallback": first,
                                                                  "capability_settings": mixed_capabilities()})
                specs.append(spec)
            elif len(spec_calls) == 1:
                preparing.set()
                await allow_prepare.wait()
            return spec

        async def prepare_runtime_activation(self, session_id, team_name):
            if mixed:
                preparing.set()
                await allow_prepare.wait()
            await super().prepare_runtime_activation(session_id, team_name)

        def register_stream_task(self, session_id, task, *, generation=None):
            super().register_stream_task(session_id, task, generation=generation)
            published.set()

        async def interact(self, session_id, query, *, run_context=None):
            interactions.append(_delivered_content(query))
            interacted.set()
            return True, None

    manager = _FakeManager()
    session_id = "sess-concurrent-cold-start"

    async def _runner(channel_id, session_id, spec, query, **kwargs):
        starts.append(_delivered_content(query))
        runner_started.set()
        try:
            await emit_output.wait()
            await manager.broadcast_event(
                session_id, {"event_type": "chat.delta", "content": "杭州", "role": "leader"},
            )
        finally:
            manager.clear_pending_runtime(session_id)
            manager.pop_stream_task(session_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _runner)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    round_count = 0

    def _increment_round(_session_id):
        nonlocal round_count
        round_count += 1
        if first_outcome == "error" and round_count == 1:
            # Fail after pending runtime + waiter registration to exercise rollback.
            raise RuntimeError("startup failed")
        return round_count

    monkeypatch.setattr(team_helpers, "increment_session_round_count", _increment_round)
    monkeypatch.setattr(team_helpers, "_handle_team_slash_command", AsyncMock(return_value=None))
    monkeypatch.setattr(
        team_helpers, "_load_unanswered_cold_start_user_queries", AsyncMock(return_value=[]),
    )

    # This test exercises startup ownership, not session storage or cold config I/O.
    # Keep every outcome isolated; the success/error paths also read and write metadata.
    team_helpers.get_config()
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.sync_team_observability", lambda: None)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *_a, **_kw: {})
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._read_metadata", lambda *_a, **_kw: {},
    )
    monkeypatch.setattr(team_helpers, "update_session_metadata", Mock())
    monkeypatch.setattr(team_helpers, "append_history_record", Mock())

    if mixed:
        config = {**team_helpers.get_config(), "permissions": {"enabled": True, "mode": "auto"}}
        monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
        monkeypatch.setattr("jiuwenswarm.common.team_runtime_registry.get_existing_team_manager", lambda: manager)

        def persist_notice(*_args, event, **_kwargs):
            assert published.is_set() and manager.has_stream_task(session_id)
            notices.append(event)

        monkeypatch.setattr(team_helpers, "_persist_team_notice", persist_notice)

    async def _submit(request_id, query):
        request = AgentRequest(
            session_id=session_id, request_id=request_id, channel_id="web",
            metadata={}, params={"mode": "team"}, user_id="owner",
        )
        if request_id == "req-gold":
            second_entered.set()
        inputs = {"query": query}
        if mixed:
            inputs[TEAM_USER_TURN_KEY] = UserTurn(query, "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
        chunks = []
        async for chunk in team_helpers.process_team_message_stream(request, inputs, object()):
            if mixed and (chunk.payload or {}).get("notice_type") == "team_smart_permission_fallback":
                assert published.is_set()
            chunks.append(chunk)
        return chunks

    tasks.append(asyncio.create_task(_submit("req-weather", "查询杭州天气")))
    try:
        await asyncio.wait_for(preparing.wait(), timeout=1)
        if mixed:
            assert manager.get_startup_lock(session_id).locked() and not published.is_set()
            assert not notices and len(admitted) == 1 and not admitted[0].active
        if first_outcome != "after_publication":
            tasks.append(asyncio.create_task(_submit("req-gold", "查询今日金价")))
            await asyncio.wait_for(second_entered.wait(), timeout=1)
            assert spec_calls == ["req-weather"]
            if mixed:
                await asyncio.wait_for(second_at_lock.wait(), timeout=1)
                assert not tasks[1].done() and not published.is_set()
        if first_outcome == "cancel":
            tasks[0].cancel()
        else:
            allow_prepare.set()
        if mixed:
            await asyncio.wait_for(published.wait(), timeout=2)
            assert manager.has_stream_task(session_id) and not manager.is_session_initialized(session_id)
            if first_outcome == "after_publication":
                tasks.append(asyncio.create_task(_submit("req-gold", "查询今日金价")))
        await asyncio.wait_for(runner_started.wait(), timeout=2)
        if first_succeeds:
            await asyncio.wait_for(interacted.wait(), timeout=1)
            assert starts == ["查询杭州天气"]
            assert interactions == ["查询今日金价"]
            expected_waiter = "req-weather"
        else:
            assert starts == ["查询今日金价"]
            assert interactions == []
            expected_waiter = "req-gold"
        if mixed:
            assert manager.get_smart_permission_session(session_id) is None
            assert len(admitted) == 1 and not admitted[0].active
            assert config["permissions"] == {"enabled": True, "mode": "auto"}
            capabilities = mixed_capabilities()
            for spec in specs:
                assert spec.metadata["capability_settings"] == capabilities
                assert all(getattr(spec, name) == value for name, value in capabilities.items())
        assert [rid for rid, _ in manager.get_waiters(session_id)] == [expected_waiter]
        emit_output.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1)
        assert isinstance(results[1], list)
        if first_succeeds:
            assert isinstance(results[0], list)
            if mixed:
                assert [notice["notice_type"] for notice in notices] == ["team_smart_permission_fallback"]
                assert all(chunks[-1].is_complete for chunks in results)
        elif first_outcome == "error":
            assert isinstance(results[0], RuntimeError)
            assert str(results[0]) == "startup failed"
        elif first_outcome == "cancel":
            assert isinstance(results[0], asyncio.CancelledError)
        deltas = [
            chunk.payload["content"] for result in results if isinstance(result, list) for chunk in result
            if chunk.payload and chunk.payload.get("event_type") == "chat.delta"
        ]
        assert deltas == ["杭州"]
        assert not manager.has_waiters(session_id)
        assert not manager.is_runtime_pending(session_id)
        assert not manager.get_startup_lock(session_id).locked()
    finally:
        background = manager.pop_stream_task(session_id)
        if background is not None:
            tasks.append(background)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.anyio
async def test_concurrent_team_fallback_starts_one_replacement_stream(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    both_prepared = asyncio.Event()
    deliver_inputs = asyncio.Event()
    both_attempted = asyncio.Event()
    activation_started = asyncio.Event()
    allow_activation = asyncio.Event()
    interacted = asyncio.Event()
    finish = asyncio.Event()
    starts = []
    interactions = []

    class _FakeManager(TeamManager):
        old_stream_active = True
        spec_calls = 0
        activation_calls = 0
        delivery_attempts = 0

        def has_stream_task(self, session_id, *, generation: int | None = None):
            return self.old_stream_active or super().has_stream_task(session_id)

        async def get_swarm_enriched_team_spec(self, **kwargs):
            self.spec_calls += 1
            if self.spec_calls == 2:
                both_prepared.set()
            await deliver_inputs.wait()
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False, agents={})

        async def prepare_runtime_activation(self, session_id, team_name):
            self.activation_calls += 1
            activation_started.set()
            await allow_activation.wait()
            await super().prepare_runtime_activation(session_id, team_name)

        async def interact(self, session_id, query, *, run_context=None):
            self.delivery_attempts += 1
            if self.delivery_attempts == 2:
                both_attempted.set()
            if not self.has_stream_task(session_id):
                return False, "not_active"
            interactions.append(_delivered_content(query))
            interacted.set()
            return True, None

    manager = _FakeManager()
    session_id = "sess-concurrent-fallback"

    async def _runner(channel_id, session_id, spec, query, **kwargs):
        starts.append(_delivered_content(query))
        try:
            await finish.wait()
            await manager.broadcast_event(
                session_id, {"event_type": "chat.delta", "content": "杭州", "role": "leader"},
            )
        finally:
            manager.clear_pending_runtime(session_id)
            manager.pop_stream_task(session_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _runner)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda _: 1)
    monkeypatch.setattr(team_helpers, "_handle_team_slash_command", AsyncMock(return_value=None))
    monkeypatch.setattr(
        team_helpers, "_load_unanswered_cold_start_user_queries", AsyncMock(return_value=[]),
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.sync_team_observability", lambda: None)

    async def _submit(request_id, query):
        request = AgentRequest(
            session_id=session_id, request_id=request_id, channel_id="web",
            metadata={}, params={"mode": "team"}, user_id="owner",
        )
        return [
            chunk async for chunk in team_helpers.process_team_message_stream(
                request, {"query": query}, object(),
            )
        ]

    tasks = [
        asyncio.create_task(_submit("req-weather", "查询杭州天气")),
        asyncio.create_task(_submit("req-gold", "查询今日金价")),
    ]
    try:
        await asyncio.wait_for(both_prepared.wait(), timeout=1)
        manager.old_stream_active = False
        deliver_inputs.set()
        await asyncio.wait_for(both_attempted.wait(), timeout=1)
        await asyncio.wait_for(activation_started.wait(), timeout=1)
        assert manager.activation_calls == 1
        allow_activation.set()
        await asyncio.wait_for(interacted.wait(), timeout=1)
        assert starts == ["查询杭州天气"]
        assert interactions == ["查询今日金价"]
        assert len(manager.get_waiters(session_id)) == 1
        finish.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
        assert manager.activation_calls == 1
        assert sum(
            chunk.payload is not None and chunk.payload.get("event_type") == "chat.delta"
            for result in results for chunk in result
        ) == 1
    finally:
        background = manager.pop_stream_task(session_id)
        if background is not None:
            tasks.append(background)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.anyio
async def test_concurrent_team_steers_reach_interact_without_round_wait(monkeypatch):
    from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
        SessionRunAdmission,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    class _FakeManager(TeamManager):
        def __init__(self) -> None:
            super().__init__()
            self.interact_calls: list[str] = []

        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            self.interact_calls.append(query)
            return True, None

    manager = _FakeManager()
    manager.add_waiter("sess-concurrent-steer", "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    admission = SessionRunAdmission()

    async def _submit(request_id: str, query: str) -> list[Any]:
        request = AgentRequest(
            session_id="sess-concurrent-steer",
            request_id=request_id,
            channel_id="web",
            metadata={},
            params={"mode": "team"},
            user_id="owner",
        )
        return [
            chunk
            async for chunk in team_helpers.process_team_message_stream(
                request,
                {"query": query},
                object(),
            )
        ]

    token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )
    try:
        results = await asyncio.wait_for(
            asyncio.gather(
                _submit("req-steer-a", "Hangzhou weather"),
                _submit("req-steer-b", "Shanghai weather"),
            ),
            # Pure fake collaborators finish in milliseconds; the window is
            # only an anti-deadlock net, so leave CI scheduling headroom.
            timeout=10.0,
        )
    finally:
        team_helpers.reset_team_heartbeat_service(token)

    assert len(results) == 2
    assert len(manager.interact_calls) == 2
    assert manager.is_round_active("sess-concurrent-steer") is True
    assert admission.is_user_active("sess-concurrent-steer") is True
    await manager.broadcast_event(
        "sess-concurrent-steer",
        {"event_type": "chat.reasoning", "content": "working"},
    )
    await manager.broadcast_event(
        "sess-concurrent-steer",
        {
            "event_type": "chat.processing_status",
            "is_processing": False,
            "is_complete": True,
        },
    )
    assert admission.is_user_active("sess-concurrent-steer") is False


@pytest.mark.anyio
@pytest.mark.parametrize("request_kind", ["cron", "design"])
@pytest.mark.parametrize("finish", [False, True])
async def test_cron_team_followup_retains_bounded_round_ownership(monkeypatch, request_kind, finish):
    from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
        SessionRunAdmission,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    interacted = asyncio.Event()

    class _FakeManager(TeamManager):
        def has_stream_task(self, session_id, *, generation: int | None = None) -> bool:
            return True

        async def get_swarm_enriched_team_spec(self, **kwargs):
            return SimpleNamespace(team_name="unit-team")

        async def interact(self, session_id: str, query: str, *, run_context=None):
            interacted.set()
            return True, None

    manager = _FakeManager()
    manager.add_waiter("sess-cron-bounded", "req-browser", asyncio.Queue())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    admission = SessionRunAdmission()
    request_id = "cron-job:run-1" if request_kind == "cron" else "voice-design-round"
    request = AgentRequest(
        session_id="sess-cron-bounded",
        request_id=request_id,
        channel_id="web" if request_kind == "cron" else "video_tool",
        metadata={},
        params={"mode": "team"} if request_kind == "cron" else {
            "mode": "team.design", "managed_task_binding": {"endpoint": "test", "task_id": "test"},
        },
        user_id="owner",
    )
    if request_kind == "design":
        from jiuwenswarm.server.runtime.video_task import design_execution

        @contextlib.asynccontextmanager
        async def task_binding(*_):
            yield

        monkeypatch.setattr(design_execution, "bind_design_voice_task", task_binding)
        monkeypatch.setattr(team_helpers, "_bind_design_round_if_needed", AsyncMock(return_value=None))

    token = team_helpers.bind_team_heartbeat_service(
        SimpleNamespace(admission=admission)
    )

    async def _consume() -> None:
        async for _chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "scheduled work"},
            object(),
        ):
            pass

    task = asyncio.create_task(_consume())
    try:
        # Allow for cold imports and CI scheduling before checking round ownership.
        await asyncio.wait_for(interacted.wait(), timeout=10.0)
        assert manager.is_round_owner("sess-cron-bounded", request_id) is True
        assert admission.is_user_active("sess-cron-bounded") is True
        assert (
            await admission.try_begin_heartbeat("sess-cron-bounded", "hb-overlap")
            is False
        )
        if finish:
            queue = dict(manager.get_waiters("sess-cron-bounded"))[request_id]
            await queue.put({"event_type": "chat.final" if request_kind == "design" else "chat.delta",
                             "content": "The canvas has zero nodes."})
            await asyncio.sleep(0)
            assert not task.done(), "a text final is not a round completion receipt"
            await queue.put({"event_type": "chat.processing_status", "is_processing": False, "is_complete": True})
            await asyncio.wait_for(task, timeout=5.0)
            assert manager.has_stream_task("sess-cron-bounded"), "round completion must not stop the persistent Team"
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        team_helpers.reset_team_heartbeat_service(token)

    assert manager.is_round_active("sess-cron-bounded") is False
    assert admission.is_user_active("sess-cron-bounded") is False


@pytest.mark.anyio
async def test_design_bounded_waiter_requires_native_terminal_even_after_final(monkeypatch):
    queue = asyncio.Queue()
    completion = team_helpers.TeamRoundCompletion(leader_final_seen=True, leader_text="Result text")
    assert completion.can_complete()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: SimpleNamespace(has_stream_task=lambda _: True))
    stream = team_helpers._wait_for_bounded_team_round_events(
        request_queue=queue, round_state=completion, request_id="voice-design", channel_id="video_tool",
        session_id="design", require_terminal=True,
    )
    await queue.put({"event_type": "chat.final", "content": "Result text"})
    assert (await anext(stream))["event_type"] == "chat.final"
    pending = asyncio.create_task(anext(stream))
    try:
        done, _ = await asyncio.wait({pending}, timeout=0.15)
        assert not done, "text and the Cron completion heuristic cannot settle a Design task"
        await queue.put({"event_type": "chat.processing_status", "is_processing": False, "is_complete": True})
        assert (await asyncio.wait_for(pending, timeout=1))["is_complete"] is True
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
    finally:
        pending.cancel()
        await stream.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["team", "code.team"])
@pytest.mark.parametrize(
    ("stored_group", "requested_group", "active"),
    [
        pytest.param("", "review-group", False, id="first-request"),
        pytest.param("review-group", None, True, id="inherited-followup"),
        pytest.param("review-group", "review-group", True, id="explicit-followup"),
        pytest.param("review-group", None, False, id="cold-recovery"),
    ],
)
async def test_process_team_message_stream_rejects_agent_group_with_skills(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    stored_group: str,
    requested_group: str | None,
    active: bool,
) -> None:
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return active

    manager = _FakeManager()
    manager.get_swarm_enriched_team_spec = AsyncMock()
    manager.interact = AsyncMock()
    apply_selection = AsyncMock()
    start_round = AsyncMock()
    persist_metadata = Mock()
    persist_roots = Mock()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: {"agent_group_name": stored_group},
    )
    monkeypatch.setattr(team_helpers, "_apply_team_skill_selection", apply_selection)
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", start_round)
    monkeypatch.setattr(team_helpers, "update_session_metadata", persist_metadata)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", persist_roots)

    params = {"mode": mode, "skills": ["technical-review"]}
    if requested_group is not None:
        params["agent_group_name"] = requested_group
    request = AgentRequest(
        session_id="sess-group-skill-conflict",
        request_id="req-group-skill-conflict",
        channel_id="web",
        metadata=None,
        params=params,
    )
    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            request, {"query": "review this proposal"}, object()
        )
    ]

    assert len(chunks) == 3
    assert chunks[0].payload == {
        "event_type": "chat.error",
        "error": "skills cannot be selected when an agent_group_name is selected or bound",
    }
    assert chunks[0].is_complete is False
    assert chunks[1].payload == {
        "event_type": "chat.processing_status",
        "session_id": "sess-group-skill-conflict",
        "is_processing": False,
        "is_complete": True,
    }
    assert chunks[1].is_complete is False
    assert chunks[-1].is_complete is True
    manager.get_swarm_enriched_team_spec.assert_not_awaited()
    manager.interact.assert_not_awaited()
    apply_selection.assert_not_awaited()
    start_round.assert_not_awaited()
    persist_metadata.assert_not_called()
    persist_roots.assert_not_called()


@pytest.mark.anyio
async def test_process_team_message_stream_stops_when_team_assembly_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _AgentGroupMissingError(ValueError):
        code = "AGENT_GROUP_NOT_INSTALLED"

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        get_swarm_enriched_team_spec = AsyncMock(
            side_effect=_AgentGroupMissingError(
                "agent_group package not installed: deleted-group"
            )
        )

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    request = AgentRequest(
        session_id="sess-deleted-group",
        request_id="req-deleted-group",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
        user_id="owner",
    )
    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "continue"},
            object(),
        )
    ]

    assert [chunk.payload for chunk in chunks] == [
        {
            "event_type": "chat.error",
            "error": "agent_group package not installed: deleted-group",
            "code": "AGENT_GROUP_NOT_INSTALLED",
        },
        {
            "event_type": "chat.processing_status",
            "session_id": "sess-deleted-group",
            "is_processing": False,
            "is_complete": True,
        },
        None,
    ]
    assert [chunk.is_complete for chunk in chunks] == [False, False, True]


@pytest.mark.anyio
async def test_process_team_message_stream_forwards_team_migration_detail_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Lock chat.error forwarding of TeamMigrationError detail_key/detail_params."""
    from jiuwenswarm.common.utils import TeamMigrationError

    migration_path = tmp_path / "linked-skill"
    migration_error = TeamMigrationError(
        "teams.errors.teamMigrationLinkedPathUnsupported",
        path=migration_path,
        message=f"linked Team migration path is not supported: {migration_path}",
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        get_swarm_enriched_team_spec = AsyncMock(side_effect=migration_error)

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    request = AgentRequest(
        session_id="sess-team-migration",
        request_id="req-team-migration",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
        user_id="owner",
    )
    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "start"},
            object(),
        )
    ]

    assert [chunk.payload for chunk in chunks] == [
        {
            "event_type": "chat.error",
            "error": str(migration_error),
            "detail_key": "teams.errors.teamMigrationLinkedPathUnsupported",
            "detail_params": {"path": str(migration_path)},
        },
        {
            "event_type": "chat.processing_status",
            "session_id": "sess-team-migration",
            "is_processing": False,
            "is_complete": True,
        },
        None,
    ]
    assert [chunk.is_complete for chunk in chunks] == [False, False, True]


@pytest.mark.parametrize(
    ("reason", "detail_key", "error_substr"),
    [
        (
            "human_agent_not_enabled",
            "teams.errors.interact.humanAgentNotEnabled",
            "Human members are not enabled",
        ),
        (
            "unknown_human_agent",
            "teams.errors.interact.unknownHumanAgent",
            "$ only addresses human members",
        ),
        (
            "gate_closed",
            "teams.errors.interact.gateClosed",
            "Team is shutting down",
        ),
        (
            "totally_unknown",
            "teams.errors.interact.sendFailed",
            "Failed to send message",
        ),
    ],
)
def test_interact_chat_error_fields_maps_reason_to_detail_key(
    reason: str,
    detail_key: str,
    error_substr: str,
) -> None:
    fields = team_helpers._interact_chat_error_fields(reason)
    assert fields["detail_key"] == detail_key
    assert fields["reason"] == reason
    assert error_substr in fields["error"]


@pytest.mark.anyio
async def test_consume_stream_maps_interact_failed_to_chat_error_detail_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lock team.interact.failed -> chat.error with detail_key/reason (#7243/#7569)."""
    broadcasted: list[dict] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(kind="interact-failed")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {
            "event_type": "team.interact.failed",
            "reason": "human_agent_not_enabled",
        },
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-interact-failed",
        SimpleNamespace(team_name="unit-team"),
        "$file-writer do something",
    )

    error_events = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.error"
    ]
    assert error_events, "team.interact.failed must surface as chat.error"
    assert error_events[0]["detail_key"] == "teams.errors.interact.humanAgentNotEnabled"
    assert error_events[0]["reason"] == "human_agent_not_enabled"
    assert "Human members are not enabled" in error_events[0]["error"]


@pytest.mark.anyio
@pytest.mark.parametrize("skills_params", [{}, {"skills": []}], ids=["omitted", "empty"])
@pytest.mark.parametrize("state", ["first-request", "followup", "cold-recovery"])
async def test_process_team_message_stream_keeps_agent_group_skills(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    skills_params: dict[str, Any],
    state: str,
) -> None:
    from openjiuwen.agent_teams.skill.visibility import SCOPE_TEAM, set_skill_visibility

    first_request = state == "first-request"
    active = state == "followup"
    team_path = tmp_path / "team-workspace" / "skills-visibility.json"
    set_skill_visibility(
        team_path,
        scope=SCOPE_TEAM,
        entity_id="unit-team",
        allow=["packaged-review"],
        deny=["disabled-review"],
    )
    original_visibility = team_path.read_bytes()
    spec = SimpleNamespace(
        team_name="unit-team",
        build_context=SimpleNamespace(team_skill_visibility_path=str(team_path)),
        agents={
            name: SimpleNamespace(skills=["packaged-review"])
            for name in ("leader", "reviewer")
        },
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return active

    manager = _FakeManager()
    manager.get_swarm_enriched_team_spec = AsyncMock(return_value=spec)
    manager.interact = AsyncMock(return_value=(True, None))
    manager.reload_team_skill_views = AsyncMock()
    apply_selection = AsyncMock(wraps=team_helpers._apply_team_skill_selection)
    start_round = AsyncMock(return_value=asyncio.Queue())
    persist_metadata = Mock()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *args, **kwargs: (
            {} if first_request else {"agent_group_name": "review-group"}
        ),
    )
    monkeypatch.setattr(team_helpers, "_apply_team_skill_selection", apply_selection)
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", start_round)
    monkeypatch.setattr(team_helpers, "update_session_metadata", persist_metadata)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", Mock())
    monkeypatch.setattr(
        team_helpers, "_handle_team_slash_command", AsyncMock(return_value=None)
    )

    params = {"mode": "team", **skills_params}
    if first_request:
        params["agent_group_name"] = "review-group"
    request = _runtime_followup_request("sess-group-skills-preserved", "req-group-skills-preserved", params=params)
    chunks = [
        chunk
        async for chunk in team_helpers.process_team_message_stream(
            request, {"query": "review this proposal"}, object()
        )
    ]

    assert chunks[-1].is_complete is True
    assert not any(
        chunk.payload and chunk.payload.get("event_type") == "chat.error"
        for chunk in chunks
    )
    manager.get_swarm_enriched_team_spec.assert_awaited_once()
    spec_kwargs = manager.get_swarm_enriched_team_spec.await_args.kwargs
    assert spec_kwargs.get("agent_group_name") == "review-group"
    apply_selection.assert_not_awaited()
    manager.reload_team_skill_views.assert_not_awaited()
    assert team_path.read_bytes() == original_visibility
    assert all(member.skills == ["packaged-review"] for member in spec.agents.values())
    if active:
        manager.interact.assert_awaited_once()
        start_round.assert_not_awaited()
    else:
        start_round.assert_awaited_once()
        manager.interact.assert_not_awaited()
    if first_request:
        persist_metadata.assert_called_once_with(
            session_id=request.session_id,
            agent_group_name="review-group",
            touch_last_message_at=False,
            cache_bust=True,
            sync_write=True,
        )
    else:
        persist_metadata.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("skills", [["technical-review"], []], ids=["select", "clear"])
async def test_process_team_message_stream_applies_selected_skills_before_followup(
    monkeypatch: pytest.MonkeyPatch,
    skills: list[str],
) -> None:
    calls: list[dict[str, Any]] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @staticmethod
        async def interact(session_id: str, query: str, *, run_context=None):
            calls.append({"interact": session_id, "query": _delivered_content(query)})
            return True, None

    manager = _FakeManager()

    async def _record_selection(**kwargs: Any) -> None:
        calls.append(
            {
                "selection": kwargs["skill_names"],
                "session_id": kwargs["session_id"],
                "manager": kwargs["team_manager"],
            }
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_apply_team_skill_selection", _record_selection)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *args, **kwargs: {})

    request = _runtime_followup_request("sess-team-skills", "req-team-skills", params={"skills": skills})
    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "review this proposal"},
        object(),
    ):
        chunks.append(chunk)

    assert calls[0] == {
        "selection": skills,
        "session_id": "sess-team-skills",
        "manager": manager,
    }
    assert calls[1] == {
        "interact": "sess-team-skills",
        "query": "review this proposal",
    }
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_retries_followup_while_native_starts(monkeypatch):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-followup-starting"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return (
                False,
                "deliver_to_leader_failed:[123023] deepagent runtime error, "
                "reason: NativeHarness not started.",
            )

    async def _fake_retry(
        team_manager: object,
        session_id: str,
        query: str,
        *,
        initial_reason: str | None = None,
        run_context: object = None,
    ):
        assert team_manager is not None
        assert initial_reason == (
            "deliver_to_leader_failed:[123023] deepagent runtime error, "
            "reason: NativeHarness not started."
        )
        _FakeManager.interact_calls.append((session_id, f"retry:{_delivered_content(query)}"))
        return team_helpers._FollowupInteractBoundaryResult(
            success=True,
            reason=None,
            first_request_ready=False,
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)

    request = _runtime_followup_request("sess-team-followup-starting", "req-team-followup-starting")

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "启动中追问"},
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-followup-starting", "启动中追问"),
        ("sess-team-followup-starting", "retry:启动中追问"),
    ]
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-followup-starting",
    }
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_restarts_round_after_shutdown_race(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []
        stream_active = True

        @classmethod
        def has_stream_task(cls, session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-followup-stopped"
            return cls.stream_active

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return (
                False,
                "deliver_to_leader_failed:[123023] deepagent runtime error, "
                "reason: NativeHarness already stopped.",
            )

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            captured["registered"] = session_id

    async def _fake_retry(
        team_manager: object,
        session_id: str,
        query: str,
        *,
        initial_reason: str | None = None,
        run_context: object = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-stopped"
        assert query
        assert initial_reason == (
            "deliver_to_leader_failed:[123023] deepagent runtime error, "
            "reason: NativeHarness already stopped."
        )
        _FakeManager.stream_active = False
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=True,
        )

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: str,
        *,
        generation=None,
        round_request_id=None,
        cross_session_marker=None,
        run_context=None,
        interrupt_input=None,
        round_id: int,
        envs: dict | None = None,
        config_base=None,
    ) -> None:
        _ = channel_id, spec, envs
        captured["consumed"] = (session_id, query, round_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 7)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = _runtime_followup_request("sess-team-followup-stopped", "req-team-followup-stopped")

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "查询杭州天气"},
        object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-followup-stopped", "查询杭州天气"),
    ]
    assert captured["prepared"] == ("sess-team-followup-stopped", "unit-team")
    assert captured["registered"] == "sess-team-followup-stopped"
    consumed_session, consumed_query, consumed_round = captured["consumed"]
    assert (consumed_session, _delivered_content(consumed_query), consumed_round) == (
        "sess-team-followup-stopped",
        "查询杭州天气",
        7,
    )
    assert chunks[-1].is_complete is True
    assert not any(
        chunk.payload
        and chunk.payload.get("error") == "Failed to send message, please try again later"
        for chunk in chunks
    )


@pytest.mark.anyio
async def test_process_team_message_stream_fallback_reuses_first_request_directives(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []
        stream_active = True

        @classmethod
        def has_stream_task(cls, session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-followup-directives"
            return cls.stream_active

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return False, "gate_closed"

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            captured["registered"] = session_id

    async def _fake_retry(
        team_manager: object,
        session_id: str,
        query: str,
        *,
        initial_reason: str | None = None,
        run_context: object = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-directives"
        assert _delivered_content(query) == "/hide_dm /debug weather"
        assert initial_reason == "gate_closed"
        _FakeManager.stream_active = False
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=True,
        )

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: str,
        *,
        generation=None,
        round_request_id=None,
        cross_session_marker=None,
        run_context=None,
        interrupt_input=None,
        round_id: int,
        envs: dict | None = None,
        config_base=None,
    ) -> None:
        _ = channel_id, spec
        captured["consumed"] = (session_id, query, round_id, envs)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 9)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = _runtime_followup_request("sess-team-followup-directives", "req-team-followup-directives")

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "/hide_dm /debug weather"},
        object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-followup-directives", "/hide_dm /debug weather"),
    ]
    assert captured["prepared"] == ("sess-team-followup-directives", "unit-team")
    assert captured["registered"] == "sess-team-followup-directives"
    consumed_session, consumed_query, consumed_round = captured["consumed"][:3]
    assert (consumed_session, _delivered_content(consumed_query), consumed_round) == (
        "sess-team-followup-directives",
        "weather",
        9,
    )
    stream_envs = captured["consumed"][3]
    assert stream_envs["hide_dm"] is True
    assert stream_envs["JIUWENSWARM_TEAM_STREAM_TRACE"] == "1"
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_surfaces_gate_closed_after_shutdown_race_timeout(monkeypatch):
    """A gate_closed the drain guard could not resolve must surface as chat.error.

    The old silent terminal completion recorded empty successes with no
    answer for the user, so the rejection is now explicit and the stream
    still terminates.
    """
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-followup-timeout"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @staticmethod
        async def interact(session_id: str, query: str, *, run_context=None):
            assert session_id == "sess-team-followup-timeout"
            assert _delivered_content(query) == "还在收尾"
            return False, "gate_closed"

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            raise AssertionError("timed-out shutdown race should not start a new stream")

    async def _fake_retry(
        team_manager: object,
        session_id: str,
        query: str,
        *,
        initial_reason: str | None = None,
        run_context: object = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-timeout"
        assert query
        assert initial_reason == "gate_closed"
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=False,
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)

    request = AgentRequest(
        session_id="sess-team-followup-timeout",
        request_id="req-team-followup-timeout",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "还在收尾"},
        object(),
    ):
        chunks.append(chunk)

    # gate_closed is no longer silenced: the mapped error reaches the user
    # and the stream still ends with a terminal completion chunk.
    error_events = [
        chunk.payload
        for chunk in chunks
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.error"
    ]
    assert error_events, "gate_closed must surface as chat.error"
    assert error_events[0]["error"] == "Team is shutting down, please try again later"
    assert error_events[0]["detail_key"] == "teams.errors.interact.gateClosed"
    assert error_events[0]["reason"] == "gate_closed"
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_deliver_followup_interact_waits_out_round_teardown(monkeypatch):
    """A follow-up arriving in a teardown window waits instead of hammering.

    Core keeps the interact gate open until finalize finishes while the old
    leader is already stopped, so delivery attempts can only fail against a
    dead harness. After the teardown releases the hold, the message must go
    to the resume/new-round path without a single interact attempt.
    """
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    released = asyncio.Event()

    async def fake_wait_for_stop(session_id: str) -> None:
        assert session_id == "sess-team-drain"
        await released.wait()

    monkeypatch.setattr(manager, "is_request_stop_pending", lambda session_id: True)
    monkeypatch.setattr(manager, "wait_for_request_stop", fake_wait_for_stop)
    monkeypatch.setattr(manager, "is_runtime_active", lambda session_id: False)
    monkeypatch.setattr(manager, "is_runtime_pending", lambda session_id: False)
    monkeypatch.setattr(manager, "has_stream_task", lambda session_id, generation=None: True)

    async def fail_interact(*args, **kwargs):
        raise AssertionError("must not deliver while the round is draining")

    monkeypatch.setattr(team_helpers, "_interact_with_team_context", fail_interact)

    async def finish_teardown() -> None:
        await asyncio.sleep(0.01)
        monkeypatch.setattr(manager, "is_request_stop_pending", lambda session_id: False)
        monkeypatch.setattr(manager, "has_stream_task", lambda session_id, generation=None: False)
        released.set()

    finisher = asyncio.create_task(finish_teardown())
    try:
        result = await team_helpers._deliver_followup_interact_across_boundary(
            manager,
            "sess-team-drain",
            "next question",
            poll_interval_sec=0.01,
        )
    finally:
        released.set()
        await asyncio.gather(finisher, return_exceptions=True)

    assert result.success is False
    assert result.first_request_ready is True


@pytest.mark.anyio
async def test_deliver_followup_interact_teardown_wait_times_out(monkeypatch):
    """A teardown that outlives its budget surfaces as an explicit failure."""
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()

    async def never_stop_waiting(session_id: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "is_request_stop_pending", lambda session_id: True)
    monkeypatch.setattr(manager, "wait_for_request_stop", never_stop_waiting)
    monkeypatch.setattr(manager, "is_runtime_active", lambda session_id: True)
    monkeypatch.setattr(manager, "is_runtime_pending", lambda session_id: False)
    monkeypatch.setattr(manager, "has_stream_task", lambda session_id, generation=None: True)
    monkeypatch.setattr(team_helpers, "_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC", 0.05)

    async def fail_interact(*args, **kwargs):
        raise AssertionError("must not deliver while the round is draining")

    monkeypatch.setattr(team_helpers, "_interact_with_team_context", fail_interact)

    result = await team_helpers._deliver_followup_interact_across_boundary(
        manager,
        "sess-team-drain-stuck",
        "next question",
    )

    assert result.success is False
    assert result.reason == "gate_closed"
    assert result.first_request_ready is False


@pytest.mark.anyio
async def test_deliver_followup_interact_waits_out_pause_tail_after_runtime_markers_clear(monkeypatch):
    """A pause clears runtime markers before its drain and push finish.

    The boundary delivery must wait on the still-pending pause hold instead
    of returning first_request_ready=True on the presence check, or the
    reclassified message would start a new round inside the pause tail.
    """
    from jiuwenswarm.agents.harness.team import TeamManager

    manager = TeamManager()
    released = asyncio.Event()

    async def fake_wait_for_stop(session_id: str) -> None:
        await released.wait()

    monkeypatch.setattr(manager, "is_request_stop_pending", lambda session_id: True)
    monkeypatch.setattr(manager, "wait_for_request_stop", fake_wait_for_stop)
    # The pause already cleared the runtime markers; only its hold remains.
    monkeypatch.setattr(manager, "is_runtime_active", lambda session_id: False)
    monkeypatch.setattr(manager, "is_runtime_pending", lambda session_id: False)
    monkeypatch.setattr(manager, "has_stream_task", lambda session_id, generation=None: False)

    async def fail_interact(*args, **kwargs):
        raise AssertionError("the pause tail must not deliver to a dead leader")

    monkeypatch.setattr(team_helpers, "_interact_with_team_context", fail_interact)

    arrived = asyncio.Event()
    proceed = asyncio.Event()

    probe = asyncio.create_task(
        team_helpers._deliver_followup_interact_across_boundary(
            manager,
            "sess-pause-tail",
            "next question",
        )
    )

    async def release_pause_tail() -> None:
        # Give the probe a scheduling turn to settle into its wait (or to
        # expose an early return), then park at the release point until the
        # main test has made its assertion.
        await asyncio.sleep(0.05)
        arrived.set()
        await proceed.wait()
        monkeypatch.setattr(manager, "is_request_stop_pending", lambda session_id: False)
        released.set()

    releaser = asyncio.create_task(release_pause_tail())
    try:
        await asyncio.wait_for(arrived.wait(), timeout=2)
        # Asserted in the main test so a failure actually fails the case:
        # with the old presence-first order the probe is already done here.
        assert not probe.done(), "boundary returned while the pause hold was still pending"
        proceed.set()
        result = await asyncio.wait_for(probe, timeout=2)
    finally:
        released.set()
        proceed.set()
        await asyncio.gather(releaser, return_exceptions=True)

    assert result.success is False
    assert result.first_request_ready is True


@pytest.mark.anyio
async def test_process_team_message_stream_entry_teardown_wait_times_out(monkeypatch):
    """Input blocked by a hanging teardown gets an explicit error, not a hang."""
    monkeypatch.setattr(team_helpers, "_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC", 0.05)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        async def wait_for_request_stop(session_id: str) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = AgentRequest(
        session_id="sess-team-entry-wait",
        request_id="req-team-entry-wait",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "hi"},
        object(),
    ):
        chunks.append(chunk)

    error_events = [
        chunk.payload
        for chunk in chunks
        if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.error"
    ]
    assert error_events
    assert error_events[0]["error"] == (
        "Team is finishing a previous round, please try again in a moment"
    )
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_rechecks_teardown_after_startup_lock(monkeypatch):
    """A gate appearing while the message queues on the startup lock holds it.

    The entry wait passes before a pause starts; without a recheck under the
    lock the message would choose and activate a runtime inside the teardown.
    """
    class _LockGateManager(_InactiveTeamRuntimeManagerMixin):
        def __init__(self) -> None:
            super().__init__()
            self.gate_open = False
            self.gate_entered = asyncio.Event()
            self.gate_cleared = asyncio.Event()
            self.spec_called = False
            self.prepared = False
            self.registered = False

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            _ = session_id, generation
            return False

        @staticmethod
        def is_session_initialized(session_id: str) -> bool:
            _ = session_id
            return False

        def is_request_stop_pending(self, session_id: str) -> bool:
            _ = session_id
            return self.gate_open

        async def wait_for_request_stop(self, session_id: str) -> None:
            _ = session_id
            if not self.gate_open:
                return
            self.gate_entered.set()
            await self.gate_cleared.wait()

        async def get_swarm_enriched_team_spec(self, **kwargs):
            self.spec_called = True
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        async def prepare_runtime_activation(self, session_id: str, team_name: str):
            _ = session_id, team_name
            self.prepared = True

        def register_stream_task(self, session_id, task, *, generation: int | None = None) -> None:
            _ = session_id, task, generation
            self.registered = True

        @staticmethod
        def resolve_team_agent(session_id):
            _ = session_id
            return None

        @staticmethod
        def get_workflow_handler(session_id):
            _ = session_id
            return None

    manager = _LockGateManager()
    consumed: dict[str, Any] = {}

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: object,
        **kwargs,
    ) -> None:
        _ = channel_id, session_id, kwargs
        consumed["spec"] = spec
        consumed["query"] = query

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query,
    )
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 9)

    request = AgentRequest(
        session_id="sess-lock-recheck",
        request_id="req-lock-recheck",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    async def _collect_chunks():
        collected = []
        async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "hi"},
            object(),
        ):
            collected.append(chunk)
        return collected

    # Hold the startup lock so the message queues on it, then let a teardown
    # gate appear while it waits: the reviewer's probe scenario.
    lock = manager.get_startup_lock("sess-lock-recheck")
    await lock.acquire()
    collector = asyncio.create_task(_collect_chunks())
    await asyncio.sleep(0.05)
    assert manager.spec_called is False

    manager.gate_open = True
    lock.release()

    await asyncio.wait_for(manager.gate_entered.wait(), timeout=2)
    # Under the lock and with the gate pending, the flow must not have
    # chosen a runtime yet.
    assert manager.spec_called is False

    manager.gate_open = False
    manager.gate_cleared.set()

    chunks = await asyncio.wait_for(collector, timeout=5)

    assert manager.spec_called is True
    assert manager.prepared is True
    assert manager.registered is True
    assert consumed["spec"] is not None
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_passes_interactive_input_to_followup(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-plan-followup"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = _runtime_followup_request("sess-team-plan-followup", "req-team-plan-followup", params={"mode": "team.plan"})
    inputs = {"query": approval_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-plan-followup", approval_input),
    ]
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_resumes_active_session_without_stream_task(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    ask_answer_input = InteractiveInput()
    ask_answer_input.update(
        "tool-ask-1",
        {
            "answers": {"你希望用什么技术实现？": "浏览器（HTML/CSS/JS）"},
            "original_request": "做一个斗地主游戏",
        },
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-ask-followup"
            return True

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-ask-followup"
            return False

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-ask-followup"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

        @staticmethod
        async def prepare_runtime_activation(*_args, **_kwargs):
            pytest.fail("active team sessions should not be recreated")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = AgentRequest(
        session_id="sess-team-ask-followup",
        request_id="req-team-ask-followup",
        channel_id="web",
        metadata=None,
        params={"mode": "team.plan", "source": "ask_user_interrupt"},
    )
    inputs = {"query": ask_answer_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-ask-followup", ask_answer_input),
    ]
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_routes_evolution_interrupt_to_active_runtime(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "team_skill_evolve_req1",
        {"answers": {"approve": True}},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return True

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return False

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            pytest.fail("active evolution interrupt resume should not recreate runtime")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task, *, generation: int | None = None) -> None:
            pytest.fail("active evolution interrupt resume should not start a stream task")

        @classmethod
        async def interact(cls, session_id: str, query: Any, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = _runtime_followup_request("sess-team-evolution-resume", "req-team-evolution-resume", params={"source": "evolution_interrupt"})

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": approval_input},
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-evolution-resume", approval_input),
    ]
    assert not any(
        chunk.payload
        and chunk.payload.get("error") == "Failed to send message, please try again later"
        for chunk in chunks
    )
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_resumes_structured_team_plan_confirm_after_runtime_recovery(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        runtime_ready = False
        interact_calls: list[tuple[str, Any]] = []

        @classmethod
        def is_runtime_active(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return cls.runtime_ready

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return False

        @classmethod
        async def session_has_runtime(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return cls.runtime_ready

        @classmethod
        async def wait_for_resumable_runtime(cls, session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-plan-resume"
            cls.runtime_ready = True
            return True

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-plan-resume"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: Any, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            raise AssertionError("prepare_runtime_activation should not run for resumed approval")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task, *, generation: int | None = None) -> None:
            raise AssertionError("register_stream_task should not run for resumed approval")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)

    request = AgentRequest(
        session_id="sess-team-plan-resume",
        request_id="req-team-plan-resume",
        channel_id="web",
        metadata=None,
        params={
            "mode": "team.plan",
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        },
    )
    inputs = {"query": approval_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    await asyncio.sleep(0)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-plan-resume", approval_input),
    ]
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_prepare_first_team_request_routes_orphaned_ask_user_to_cold_resume(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    ask_answer_input = InteractiveInput()
    ask_answer_input.update(
        "tool-ask-1",
        {
            "answers": {"你希望用什么技术实现？": "浏览器（HTML/CSS/JS）"},
            "original_request": "做一个斗地主游戏",
        },
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        async def wait_for_resumable_runtime(session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-orphan-answer"
            return False

    preparation = await team_helpers._prepare_first_team_request(
        team_manager=_FakeManager(),
        session_id="sess-team-orphan-answer",
        channel_id="web",
        request_id="req-team-orphan-answer",
        query=ask_answer_input,
        allow_cold_ask_user_resume=True,
    )

    assert preparation.error_chunks is None
    assert preparation.recovered_runtime is False
    assert preparation.query == ""
    assert preparation.interrupt_input is ask_answer_input


@pytest.mark.anyio
async def test_prepare_first_team_request_rejects_non_ask_user_interactive_input():
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        async def wait_for_resumable_runtime(session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-orphan-approval"
            return False

    preparation = await team_helpers._prepare_first_team_request(
        team_manager=_FakeManager(),
        session_id="sess-team-orphan-approval",
        channel_id="web",
        request_id="req-team-orphan-approval",
        query=approval_input,
    )

    assert preparation.interrupt_input is None
    assert preparation.error_chunks is not None
    assert preparation.error_chunks[0].payload == {
        "event_type": "chat.error",
        "error": "Team runtime is not active, please restart the task",
    }


@pytest.mark.anyio
async def test_process_team_message_stream_recovers_paused_runtime_for_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        runtime_ready = False
        interact_calls: list[tuple[str, Any]] = []

        @classmethod
        def is_runtime_active(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return cls.runtime_ready

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return False

        @classmethod
        async def session_has_runtime(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return cls.runtime_ready

        @classmethod
        async def wait_for_resumable_runtime(cls, session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-plan-recover"
            cls.runtime_ready = True
            return True

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-plan-recover"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = _runtime_followup_request("sess-team-plan-recover", "req-team-plan-recover", params={"mode": "team.plan", "source": "confirm_interrupt"})

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": approval_input},
        object(),
    ):
        chunks.append(chunk)

    assert _delivered(_FakeManager.interact_calls) == [
        ("sess-team-plan-recover", approval_input),
    ]
    # follow-up short stream emits chat.processing_status_deferred
    # so the Gateway does not auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-plan-recover",
    }
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_treats_plain_query_as_first_request_after_round_end(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return True

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            captured["registered"] = session_id

        @staticmethod
        async def interact(*_args, **_kwargs):
            raise AssertionError("plain text query after round end should start a new team round")

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: str,
        *,
        generation=None,
        round_request_id=None,
        cross_session_marker=None,
        run_context=None,
        interrupt_input=None,
        round_id: int,
        envs: dict | None = None,
        config_base=None,
    ) -> None:
        _ = channel_id, spec, envs
        captured["consumed"] = (session_id, query, round_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = _runtime_followup_request("sess-team-new-round", "req-team-new-round")

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        {"query": "你好"},
        object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert captured["prepared"] == ("sess-team-new-round", "unit-team")
    assert captured["registered"] == "sess-team-new-round"
    consumed_session, consumed_query, consumed_round = captured["consumed"]
    assert (consumed_session, _delivered_content(consumed_query), consumed_round) == (
        "sess-team-new-round",
        "你好",
        1,
    )
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_converts_a2ui_followup_event(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_A2UI_ENABLED", "true")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            assert session_id == "sess-team-a2ui"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str, *, run_context=None):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = _runtime_followup_request("sess-team-a2ui", "req-team-a2ui")
    inputs = {
        "query": {
            "type": "a2ui.client_event",
            "protocolVersion": "0.8",
            "event": {
                "userAction": {
                    "name": "submitDietForm",
                    "surfaceId": "diet-preferences",
                    "sourceComponentId": "submit-btn",
                    "context": {"name": "Codex", "dietType": ["balanced"]},
                },
            },
        },
    }

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
        request,
        inputs,
        object(),
    ):
        chunks.append(chunk)

    assert len(_FakeManager.interact_calls) == 1
    session_id, prompt = _FakeManager.interact_calls[0]
    assert session_id == "sess-team-a2ui"
    assert isinstance(prompt, str)
    assert "A2UI" in prompt
    assert "submitDietForm" in prompt
    assert "dietType" in prompt
    # follow-up short stream emits chat.processing_status_deferred
    # so the Gateway does not auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-a2ui",
    }
    assert chunks[1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_defers_first_evolve_until_team_runtime_exists(monkeypatch, tmp_path):
    captured_queries: list[str] = []
    user_intent = "没有特殊要求时格式尽量简洁，如果使用颜色也需要保持美观"
    _write_team_skill(tmp_path, "xlsx")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @classmethod
        def has_stream_task(cls, session_id, *, generation: int | None = None) -> bool:
            return False

        @classmethod
        async def get_swarm_enriched_team_spec(cls, **kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            return None

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: str,
        *,
        generation=None,
        round_request_id=None,
        cross_session_marker=None,
        run_context=None,
        interrupt_input=None,
        round_id: int,
        envs: dict | None = None,
        config_base=None,
    ) -> None:
        captured_queries.append(query)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = _runtime_followup_request("sess-first-evolve", "req-first-evolve")
    inputs = {"query": f"/evolve xlsx {user_intent}"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(request, inputs, object()):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert len(captured_queries) == 1
    assert "prepare_skill_evolution" in captured_queries[0]
    assert user_intent in captured_queries[0]
    assert not any(
        chunk.payload
        and chunk.payload.get("event_type") == "chat.error"
        and "TeamSkillEvolutionRail" in str(chunk.payload.get("error", ""))
        for chunk in chunks
    )


@pytest.mark.anyio
async def test_process_team_message_stream_runs_evolve_followup_without_rail(monkeypatch, tmp_path):
    captured_queries: list[str] = []
    _write_team_skill(tmp_path, "demo-skill")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)

    async def _fake_consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        spec: object,
        query: str,
        *,
        generation=None,
        round_request_id=None,
        cross_session_marker=None,
        run_context=None,
        interrupt_input=None,
        round_id: int,
        envs: dict | None = None,
        config_base=None,
    ) -> None:
        captured_queries.append(query)

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = _runtime_followup_request("sess-team-evolve", "req-team-evolve")
    inputs = {"query": "/evolve demo-skill improve review flow"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    await asyncio.sleep(0)
    assert captured_queries
    assert "prepare_skill_evolution" in captured_queries[0]
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_does_not_emit_evolution_status_for_no_evolve_records(monkeypatch, tmp_path):
    _write_team_skill(tmp_path, "demo-skill")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object, *, generation: int | None = None) -> None:
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)

    async def _fake_consume_stream_with_query(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = AgentRequest(
        session_id="sess-team-evolve-noop",
        request_id="req-team-evolve-noop",
        channel_id="web",
        metadata=None,
    )
    inputs = {"query": "/evolve demo-skill improve review flow"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert [chunk.payload["event_type"] for chunk in chunks if chunk.payload] == []
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_npc_team_stream_only_exposes_final_speech_and_turn_status(monkeypatch):
    events = (
        {"event_type": "chat.delta", "content": "partial"},
        {"event_type": "chat.reasoning", "content": "private reasoning"},
        {"event_type": "team.message", "content": "internal coordination"},
        {"event_type": "chat.final", "member_name": "analyst", "content": "My own answer"},
        {"event_type": "chat.processing_status", "is_processing": False},
    )

    async def stream(*_args):
        for event in events:
            yield SimpleNamespace(payload=event, request_id="", channel_id="")

    monkeypatch.setattr(team_helpers, "_process_team_message_stream_locked", stream)
    request = SimpleNamespace(
        session_id="sess-npc-stream",
        params={},
        trusted_runtime_binding={"app_role_team": True},
    )
    chunks = [chunk.payload async for chunk in team_helpers.process_team_message_stream(request, {}, None)]
    assert chunks == list(events[-2:])


@pytest.mark.anyio
@pytest.mark.parametrize("npc_team", [False, True])
@pytest.mark.parametrize(
    "scenario,notice_type,request_prefix",
    [
        ("requested_team_size", "requested_team_size", "team-size-"),
        ("team_quota", "team_quota", "team-quota-"),
    ],
)
async def test_enterprise_team_notice_history_skips_pipeline_duplicates_and_keeps_npc_team(
    monkeypatch, _record_unattended_team_history, npc_team, scenario, notice_type, request_prefix,
):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_smart_permission_session(session_id):
            return None

    async def _prepare(**kwargs):
        return team_helpers._FirstTeamRequestPreparation(
            recovered_runtime=False, query=kwargs["query"], hide_dm=False, debug=False,
        )

    async def _fake_run_team_store(_func, *_args):
        return ("团队配额已满", None)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_prepare_first_team_request", _prepare)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr("jiuwenswarm.common.team_runtime_registry.get_existing_team_manager", lambda: None)
    monkeypatch.setattr("jiuwenswarm.infrastructure.db.team_store_actor.run_team_store", _fake_run_team_store)
    if scenario == "requested_team_size":
        monkeypatch.setattr(
            team_helpers, "_explicit_team_size_refusal",
            lambda *_a, **_kw: ("请求人数超限", {"kind": "requested_team_size"}),
        )
    else:
        monkeypatch.setattr(team_helpers, "_explicit_team_size_refusal", lambda *_a, **_kw: None)
    request = AgentRequest(
        session_id="sess-team-notice-history",
        request_id="req-team-notice",
        channel_id="cli",
        metadata={},
        params={"mode": "team"},
        trusted_runtime_binding={"app_role_team": True} if npc_team else None,
    )
    chunks = [
        chunk.payload
        async for chunk in team_helpers.process_team_message_stream(request, {"query": "创建团队"}, object())
    ]
    notices = [payload for payload in chunks if payload and payload.get("event_type") == "chat.notice"]
    if npc_team:
        assert not notices
        assert len(_record_unattended_team_history) == 1
        record = _record_unattended_team_history[0]
        assert record["request_id"] == f"{request_prefix}req-team-notice"
        assert record["event_type"] == "chat.notice"
        assert record["extra"]["notice_type"] == notice_type
    else:
        assert len(notices) == 1 and notices[0]["notice_type"] == notice_type
        assert _record_unattended_team_history == []


@pytest.mark.anyio
@pytest.mark.parametrize("npc_team", [False, True])
async def test_consume_stream_with_query_broadcasts_leader_and_teammate_outputs(monkeypatch, tmp_path, npc_team):
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.server.runtime.session.session_token_usage import SessionTokenUsageLedger

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    ledger = SessionTokenUsageLedger(tmp_path / "sess-leader-only", "sess-leader-only")
    ledger.record("call-leader", "main", 100, 20)
    ledger.record("call-member", "others", 50, 10)
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )
        if not npc_team:
            for kind, content in (
                ("llm_output", "flowchart TD"),
                ("llm_call_start", ""),
                ("llm_output", "leader answer"),
            ):
                yield SimpleNamespace(type=kind, payload={"content": content}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "leader answer"}, "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="llm_reasoning",
            payload={"content": "teammate private reasoning"},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "teammate answer"}, "result_type": "answer"},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "human answer"}, "result_type": "answer"},
            role=SimpleNamespace(value=TeamRole.HUMAN_AGENT.value),
            source_member="human_agent",
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            ready_calls.append((session_id, team_name))

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str,
                session_id: str,
                channel_id: str,
        ) -> None:
            pass

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-leader-only",
        SimpleNamespace(
            team_name="demo-team",
            metadata={"app_role_team": npc_team},
            leader=SimpleNamespace(member_name="team_leader", display_name="Chief"),
            predefined_members=[SimpleNamespace(member_name="analyst", display_name="Analyst")],
        ),
        "hello",
    )

    assert ready_calls == [("sess-leader-only", "demo-team")]
    for event in broadcasted:
        if event["event_type"] == "chat.final":
            assert event["session_usage"]["main"]["input_tokens"] == 100
            assert event["session_usage"]["others"]["output_tokens"] == 10
    # Leader finals are content events, not Team round terminals.  The runtime
    # may emit several of them before team.completed; only the framework
    # terminal or a terminal-less stream close produces
    # processing_status(False).  Once team.completed has ended the round, the
    # finally block must not emit a second terminal that could be delivered to
    # the next round's waiter.
    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "team.runtime_ready",
        *([] if npc_team else ["chat.delta", "chat.llm_call_start", "chat.delta"]),
        *(["chat.final"] * (2 if npc_team else 3)),
        "chat.processing_status",
    ]
    if npc_team:
        assert [
            (event["member_name"], event["display_name"], event["content"])
            for event in broadcasted if event["event_type"] == "chat.final"
        ] == [
            ("team_leader", "Chief", "leader answer"),
            ("analyst", "Analyst", "teammate answer"),
        ]
        assert broadcasted[-1]["npc_missing_members"] == []
    else:
        from agent_gateway.channel_manager.web.web_connect import WebChannel
        from e2a.gateway_normalize import e2a_response_from_agent_chunk, e2a_response_to_agent_chunk

        from jiuwenswarm.common.schema.agent import AgentResponseChunk
        from jiuwenswarm.common.schema.message import Message

        diagram, boundary, summary, final = broadcasted[2:6]
        assert diagram["team_output_segment_id"] == boundary["team_output_segment_id"]
        assert summary["team_output_segment_id"] == final["team_output_segment_id"]
        assert diagram["team_output_segment_id"] != summary["team_output_segment_id"]
        build_web_payload = getattr(WebChannel, "_build_event_payload")
        web_payloads = []
        for sequence, event in enumerate((diagram, boundary, summary, final), start=1):
            chunk = AgentResponseChunk(request_id="turn-1", channel_id="web", payload=event, is_complete=False)
            wire = e2a_response_from_agent_chunk(chunk, response_id=chunk.request_id, sequence=sequence)
            restored = e2a_response_to_agent_chunk(wire)
            message = Message(
                id=restored.request_id, type="event", channel_id="web", session_id="sess-leader-only",
                params={}, timestamp=1, ok=True, payload=restored.payload,
            )
            web_payloads.append(build_web_payload(message, event["event_type"]))

        first_id = f'team-leader-segment-{diagram["team_output_segment_id"]}'
        second_id = f'team-leader-segment-{summary["team_output_segment_id"]}'
        assert [payload.get("segment_id", payload.get("output_phase_id")) for payload in web_payloads] == [
            first_id, first_id, second_id, second_id,
        ]
    # Round-start processing_status
    assert broadcasted[0]["is_processing"] is True
    assert broadcasted[0]["is_complete"] is False
    # Round-end processing_status (from team.completed conversion)
    assert broadcasted[-1]["is_processing"] is False
    assert broadcasted[-1]["is_complete"] is True
    assert all(
        not (
            event.get("event_type") == "chat.processing_status"
            and event.get("is_processing") is False
        )
        for event in broadcasted[2:-1]
    )


class _DeliverOk:
    ok = True

    def __bool__(self) -> bool:
        return True


class _DeliverFail:
    ok = False
    reason = "unsupported_interactive_input"

    def __bool__(self) -> bool:
        return False


def _resume_fake_manager(ready_calls: list) -> object:
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            ready_calls.append((session_id, team_name))

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str,
                session_id: str,
                channel_id: str,
        ) -> None:
            pass

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            pass

    return _FakeManager()


def _patch_resume_env(monkeypatch, fake_runner, fake_mgr, broadcasted: list) -> None:
    monkeypatch.setattr(team_helpers, "Runner", fake_runner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)


@pytest.mark.anyio
async def test_hide_teammate_still_forwards_permission_card(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "teammate answer"}, "result_type": "answer"},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "source": "ask_user_interrupt",
                "request_id": "ask-1",
                "questions": [{"question": "ordinary"}],
            },
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "source": "permission_interrupt",
                "request_id": "perm-1",
                "questions": [{"question": "allow bash?"}],
            },
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    monkeypatch.setenv("JIUWENSWARM_TEAM_HIDE_TEAMMATE", "true")
    _patch_resume_env(monkeypatch, _FakeRunner, _resume_fake_manager(ready_calls), broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-hide-teammate",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    questions = [event for event in broadcasted if event.get("event_type") == "chat.ask_user_question"]
    assert [event.get("source") for event in questions] == ["permission_interrupt"]
    assert questions[0].get("member_name") == "analyst"
    assert not any(event.get("content") == "teammate answer" for event in broadcasted)


@pytest.mark.anyio
async def test_consume_stream_with_query_cold_interrupt_resume_submits_after_recovered(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    start_calls: list[dict] = []
    run_calls: list[dict] = []
    interact_calls: list[tuple] = []
    interrupt_input = object()

    async def _fake_start_stream(**kwargs):
        start_calls.append(kwargs)
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "cold_recover",
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.recovered"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "leader answer"}, "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def run_agent_team_streaming(**kwargs):
            run_calls.append(kwargs)
            return
            yield  # pragma: no cover - keeps this an async generator

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return _DeliverOk()

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    remaining = []

    async def wait_for_member(team, session, answer, deadline):
        remaining.append(deadline - team_helpers.time.monotonic())
        return remaining[-1] > 6

    monkeypatch.setattr(team_helpers, "_wait_for_approval_owner", wait_for_member)
    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-cold-resume",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=interrupt_input,
    )

    # The no-input runtime start entry is used, never the normal run entry.
    assert len(remaining) == 1
    assert 6 < remaining[0] <= team_helpers._TEAM_RESUME_TOTAL_TIMEOUT_SECONDS
    assert len(start_calls) == 1
    assert "inputs" not in start_calls[0]
    assert run_calls == []
    # The interrupt answer is submitted exactly once, after team.recovered.
    assert len(interact_calls) == 1
    payload, team_name, session_id, run_context = interact_calls[0]
    assert payload is interrupt_input
    assert team_name == "demo-team"
    assert session_id == "sess-cold-resume"
    assert run_context is None
    # No error surfaced; the round ends with the terminal processing status.
    assert not any(event.get("event_type") == "chat.error" for event in broadcasted)
    assert broadcasted[-1]["event_type"] == "chat.processing_status"
    assert broadcasted[-1]["is_complete"] is True


@pytest.mark.anyio
async def test_consume_stream_with_query_reports_rejected_interrupt_resume_delivery(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    interact_calls: list[tuple] = []
    interrupt_input = object()

    async def _fake_start_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.recovered"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return _DeliverFail()

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-resume-rejected",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=interrupt_input,
    )

    assert len(interact_calls) == 1
    error_events = [event for event in broadcasted if event.get("event_type") == "chat.error"]
    assert len(error_events) == 1
    assert error_events[0].get("reason") == "unsupported_interactive_input"
    # The terminal processing status still closes the round for the frontend.
    assert broadcasted[-1]["event_type"] == "chat.processing_status"
    assert broadcasted[-1]["is_complete"] is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reason",
    ["interrupt_resume_busy", "interrupt_resume_unavailable"],
)
async def test_consume_stream_with_query_busy_resume_still_reports_retryable_error(
    monkeypatch,
    reason,
):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    interact_calls: list[tuple] = []

    async def _fake_start_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.recovered"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _Busy:
        ok = False

        def __bool__(self) -> bool:
            return False

    receipt = _Busy()
    receipt.reason = reason

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return receipt

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-resume-busy",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=object(),
    )

    assert len(interact_calls) == 1
    error_events = [event for event in broadcasted if event.get("event_type") == "chat.error"]
    assert len(error_events) == 1
    assert error_events[0].get("reason") == reason
    assert error_events[0].get("error") == "Failed to resume the pending question"
    complete = [
        event for event in broadcasted
        if event.get("event_type") == "chat.processing_status" and event.get("is_complete") is True
    ]
    assert complete


@pytest.mark.anyio
async def test_consume_stream_with_query_interrupt_resume_total_timeout(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    interact_calls: list[tuple] = []

    async def _fake_start_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.runtime_ready"},
            role=TeamRole.LEADER,
        )
        # Never emits team.recovered: the total recovery budget must fire.
        await asyncio.Event().wait()
        yield  # pragma: no cover

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return _DeliverOk()

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)
    monkeypatch.setattr(team_helpers, "_TEAM_RESUME_TOTAL_TIMEOUT_SECONDS", 0.05)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-resume-timeout",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=object(),
    )

    # The runtime never signalled recovery, so the answer must not be sent.
    assert interact_calls == []
    error_events = [event for event in broadcasted if event.get("event_type") == "chat.error"]
    assert len(error_events) == 1
    assert "timed out" in str(error_events[0].get("error"))
    assert broadcasted[-1]["event_type"] == "chat.processing_status"
    assert broadcasted[-1]["is_complete"] is True


@pytest.mark.anyio
async def test_consume_stream_with_query_interrupt_resume_stream_ended_before_recovered(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    interact_calls: list[tuple] = []

    async def _fake_start_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.runtime_ready"},
            role=TeamRole.LEADER,
        )
        # Ends quietly without the recovered marker.

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return _DeliverOk()

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-resume-ended",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=object(),
    )

    assert interact_calls == []
    error_events = [event for event in broadcasted if event.get("event_type") == "chat.error"]
    assert len(error_events) == 1
    assert "ended before the runtime was recovered" in str(error_events[0].get("error"))
    assert broadcasted[-1]["event_type"] == "chat.processing_status"
    assert broadcasted[-1]["is_complete"] is True


@pytest.mark.anyio
async def test_consume_stream_with_query_resume_wait_keeps_one_execution_context(monkeypatch):
    # Regression: the resume wait must not drive the runner stream inside
    # asyncio.wait_for's ephemeral task. The agent generator binds an
    # execution-subject contextvar around the whole stream; entering that
    # scope in one task context and leaving it in another raises
    # "Token was created in a different Context".
    from contextvars import ContextVar

    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []
    interact_calls: list[tuple] = []
    subject_var: ContextVar[str | None] = ContextVar("test_exec_subject", default=None)

    async def _fake_start_stream(**kwargs):
        token = subject_var.set("leader")
        try:
            yield SimpleNamespace(
                type="message",
                payload={"event_type": "team.recovered"},
                role=TeamRole.LEADER,
            )
            yield SimpleNamespace(
                type="team.completed",
                payload={"event_type": "team.completed"},
                role=TeamRole.LEADER,
            )
        finally:
            subject_var.reset(token)

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

        @staticmethod
        async def interact_agent_team(payload, *, team_name=None, session_id=None, run_context=None):
            interact_calls.append((payload, team_name, session_id, run_context))
            return _DeliverOk()

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    fake_mgr = _resume_fake_manager(ready_calls)
    _patch_resume_env(monkeypatch, _FakeRunner, fake_mgr, broadcasted)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-resume-context",
        SimpleNamespace(team_name="demo-team"),
        "",
        interrupt_input=object(),
    )

    assert len(interact_calls) == 1
    assert not any(event.get("event_type") == "chat.error" for event in broadcasted)
    assert broadcasted[-1]["event_type"] == "chat.processing_status"
    assert broadcasted[-1]["is_complete"] is True
    # The scope was left cleanly; the contextvar is back to its default.
    assert subject_var.get() is None


@pytest.mark.anyio
async def test_finalize_org_bound_team_after_idle_calls_finalize(monkeypatch):
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    finalize_calls: list[tuple[str, str]] = []

    class _Pool:
        async def get(self, team_name: str):
            assert team_name == "owner-team"
            return SimpleNamespace(
                current_session_id="sess-org",
                state=RuntimeState.RUNNING,
                agent=SimpleNamespace(
                    team_backend=SimpleNamespace(org_task_manager=object()),
                ),
            )

    class _Runtime:
        pool = _Pool()

        async def finalize(self, *, team_name: str, session_id: str) -> None:
            finalize_calls.append((team_name, session_id))

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_mod

    monkeypatch.setattr(
        team_manager_mod,
        "_runner_team_runtime_manager",
        lambda runner: _Runtime(),
    )

    await team_helpers._finalize_org_bound_team_after_idle(
        session_id="sess-org",
        team_name="owner-team",
    )
    assert finalize_calls == [("owner-team", "sess-org")]


@pytest.mark.anyio
async def test_finalize_org_bound_team_after_idle_skips_non_org(monkeypatch):
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    finalize_calls: list[tuple[str, str]] = []

    class _Pool:
        async def get(self, team_name: str):
            return SimpleNamespace(
                current_session_id="sess-plain",
                state=RuntimeState.RUNNING,
                agent=SimpleNamespace(team_backend=SimpleNamespace(org_task_manager=None)),
            )

    class _Runtime:
        pool = _Pool()

        async def finalize(self, *, team_name: str, session_id: str) -> None:
            finalize_calls.append((team_name, session_id))

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_mod

    monkeypatch.setattr(
        team_manager_mod,
        "_runner_team_runtime_manager",
        lambda runner: _Runtime(),
    )

    await team_helpers._finalize_org_bound_team_after_idle(
        session_id="sess-plain",
        team_name="plain-team",
    )
    assert finalize_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("silent_close", [False, True])
@pytest.mark.parametrize("snapshot_failure", [None, "json", "lifecycle"])
async def test_consume_stream_with_query_reports_team_idle_as_round_end(
    monkeypatch, silent_close, snapshot_failure,
):
    """A team.idle marker ends the round for clients, just like team.completed."""
    broadcasted: list[dict] = []
    finalize_calls: list[tuple[str, str]] = []
    from jiuwenswarm.server.runtime import team_recovery

    observed = []
    released = []

    def snapshot(sid):
        if snapshot_failure == "json":
            raise json.JSONDecodeError("invalid lifecycle data", "", 0)
        if snapshot_failure == "lifecycle":
            from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError

            raise LifecycleError("OPERATION_IN_PROGRESS", "session is being deleted")
        return {"state": "running"}

    def observe(sid, token, event):
        observed.append(event["event_type"])
        return False

    monkeypatch.setattr(team_recovery, "observe", observe)
    monkeypatch.setattr(team_recovery, "snapshot", snapshot)

    async def _fake_finalize(*, session_id: str, team_name: str) -> None:
        finalize_calls.append((session_id, team_name))

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "leader answer"}, "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        if silent_close:
            return
        yield SimpleNamespace(
            type="message",
            payload={
                "event_type": "team.idle",
                "member_count": 3,
                "members": {"leader": "ready", "analyst": "ready", "writer": "paused"},
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            released.append(session_id)

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_finalize)

    await team_helpers._consume_stream_with_query(
        "web",
        "sess-team-idle",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
        recovery_token="test-generation",
    )

    assert released == ["sess-team-idle"]
    if snapshot_failure is None or not silent_close:
        assert "team.idle" in observed
    if silent_close:
        assert broadcasted[-1]["is_complete"] is True
        assert broadcasted[-1]["is_processing"] is False
        return

    # The marker never reaches clients on its own — it is translated into the
    # same round-end signal team.completed produces.
    assert "team.idle" not in [event["event_type"] for event in broadcasted]
    idle_status = [
        event
        for event in broadcasted
        if event["event_type"] == "chat.processing_status" and event.get("member_count") == 3
    ]
    assert len(idle_status) == 1
    assert idle_status[0]["is_processing"] is False
    assert idle_status[0]["is_complete"] is True
    assert idle_status[0]["rid"] == 1
    assert sum(
        event["event_type"] == "chat.processing_status"
        and event.get("is_processing") is False
        for event in broadcasted
    ) == 1
    # An idle marker must not finalize a non-organization Team.
    assert finalize_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("enterprise", [True, False])
@pytest.mark.parametrize("armed", [True, False])
async def test_consume_stream_with_query_team_idle_releases_round_for_enterprise(
    monkeypatch, enterprise, armed,
):
    """#9035: team.idle must release the finished round so the persistent owner parks.

    The leader stream deliberately stays open after idle, so the stream-end
    release alone never runs while the session sits idle and the page stays
    stuck on "executing". Enterprise therefore releases an armed round right at
    the idle close-up; an unarmed follow-up round must not be released by a
    late idle marker. The personal edition keeps its legacy behavior and only
    releases the round at stream end.
    """
    from jiuwenswarm.server.runtime import team_recovery

    broadcasted: list[dict] = []
    released_rounds: list[tuple[str, bool]] = []

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: enterprise)
    monkeypatch.setattr(team_recovery, "observe", lambda *a, **k: False)
    monkeypatch.setattr(team_recovery, "snapshot", lambda sid: {"state": "running"})

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={
                "event_type": "team.idle",
                "member_count": 1,
                "members": {"leader": "ready"},
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name, session_id, hide_dm=False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        def __init__(self):
            super().__init__()
            self._test_armed: dict[str, bool] = {}

        @staticmethod
        def clear_pending_runtime(session_id):
            pass

        @staticmethod
        def pop_stream_task(session_id, *, generation=None):
            pass

        @staticmethod
        def get_monitor(session_id):
            return None

        @staticmethod
        def resolve_team_agent(session_id):
            return None

        @staticmethod
        def get_workflow_handler(session_id):
            return None

        @staticmethod
        def register_workflow_handler(session_id, handler):
            pass

        def begin_round(self, session_id, request_id, *, terminal_armed=False, **kwargs):
            self._test_armed[session_id] = terminal_armed
            super().begin_round(session_id, request_id, **kwargs)

        def capture_idle_release_candidate(self, session_id):
            if not self._test_armed.get(session_id, False):
                return None
            return self._test_rounds.get(session_id)

        async def release_idle_round(self, session_id, *, expected_request_id=None):
            if not self._test_armed.get(session_id, False):
                return False
            rid = self._test_rounds.get(session_id)
            if rid is None or (
                expected_request_id is not None and rid != expected_request_id
            ):
                return False
            was_active = self.is_round_active(session_id)
            released_rounds.append((session_id, was_active))
            return await self.release_round(session_id, rid)

        async def release_current_round(self, session_id):
            was_active = self.is_round_active(session_id)
            released_rounds.append((session_id, was_active))
            rid = self._test_rounds.get(session_id)
            if rid is None:
                return False
            return await self.release_round(session_id, rid)

    async def _fake_finalize(*, session_id, team_name):
        pass

    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, fake_mgr))
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **k: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_finalize)

    # Guarantee an admitted round is active when the idle close-up arrives.
    fake_mgr.begin_round(
        "sess-idle-converge", "req-1", generation=1, terminal_armed=armed
    )

    await team_helpers._consume_stream_with_query(
        "web",
        "sess-idle-converge",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
        recovery_token="test-generation",
    )

    if enterprise and armed:
        # Idle close-up releases the armed active round; the later stream-end
        # release then finds it already gone.
        assert released_rounds == [
            ("sess-idle-converge", True),
            ("sess-idle-converge", False),
        ]
    else:
        # Unarmed follow-up or personal edition: no idle release; only the
        # stream-end release runs.
        assert released_rounds == [("sess-idle-converge", True)]
    assert not fake_mgr.is_round_active("sess-idle-converge")


@pytest.mark.anyio
async def test_consume_stream_with_query_idle_release_failure_keeps_stream_alive(monkeypatch):
    """A failing idle release must not tear down the persistent leader stream."""
    broadcasted: list[dict] = []
    release_attempts: list[str] = []

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={
                "event_type": "team.idle",
                "member_count": 1,
                "members": {"leader": "ready"},
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "after idle"}, "result_type": "answer"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name, session_id, hide_dm=False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id):
            pass

        @staticmethod
        def pop_stream_task(session_id, *, generation=None):
            pass

        @staticmethod
        def get_monitor(session_id):
            return None

        @staticmethod
        def resolve_team_agent(session_id):
            return None

        @staticmethod
        def get_workflow_handler(session_id):
            return None

        @staticmethod
        def register_workflow_handler(session_id, handler):
            pass

        def capture_idle_release_candidate(self, session_id):
            return self._test_rounds.get(session_id)

        async def release_idle_round(self, session_id, *, expected_request_id=None):
            release_attempts.append(session_id)
            raise RuntimeError("idle release exploded")

        async def release_current_round(self, session_id):
            rid = self._test_rounds.get(session_id)
            if rid is None:
                return False
            return await self.release_round(session_id, rid)

    async def _fake_finalize(*, session_id, team_name):
        pass

    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, fake_mgr))
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **k: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_finalize)

    fake_mgr.begin_round(
        "sess-idle-release-error", "req-1", generation=1, terminal_armed=True
    )

    await team_helpers._consume_stream_with_query(
        "web",
        "sess-idle-release-error",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
    )

    assert release_attempts == ["sess-idle-release-error"]
    assert not any(event.get("event_type") == "chat.error" for event in broadcasted)
    assert any(
        event.get("event_type") == "chat.final" and event.get("content") == "after idle"
        for event in broadcasted
    )
    assert not fake_mgr.is_round_active("sess-idle-release-error")


@pytest.mark.anyio
async def test_team_manager_release_idle_round_requires_armed_round():
    """A late team.idle must not release an unarmed follow-up round."""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-idle-armed"
    manager.begin_round(session_id, "req-unarmed", generation=1, terminal_armed=False)
    assert await manager.release_idle_round(session_id) is False
    assert manager.is_round_active(session_id)
    assert await manager.release_round(session_id, "req-unarmed", generation=1)

    manager.begin_round(session_id, "req-armed", generation=1, terminal_armed=True)
    assert manager.capture_idle_release_candidate(session_id) == "req-armed"
    assert await manager.release_idle_round(
        session_id, expected_request_id="req-other"
    ) is False
    assert manager.is_round_active(session_id)
    assert await manager.release_idle_round(
        session_id, expected_request_id="req-armed"
    ) is True
    assert not manager.is_round_active(session_id)


@pytest.mark.anyio
async def test_team_manager_release_idle_round_skips_deferred_bounded_round():
    """An idle close-up must not release a bounded round that defers release.

    Cron/heartbeat/design rounds begin armed but defer terminal release to their
    completion observer/grace window; finish_round excludes them, so the idle
    release path must too (issue #9035 review).
    """
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-idle-bounded"
    manager.begin_round(
        session_id,
        "req-bounded",
        generation=1,
        terminal_armed=True,
        defer_terminal_release=True,
    )
    assert manager.capture_idle_release_candidate(session_id) is None
    assert await manager.release_idle_round(session_id) is False
    assert (
        await manager.release_idle_round(
            session_id, expected_request_id="req-bounded"
        )
        is False
    )
    assert manager.is_round_active(session_id)
    # finish_round likewise leaves a deferred round to its own completion path.
    await manager.finish_round(session_id)
    assert manager.is_round_active(session_id)
    # The bounded round still releases through its explicit admission path.
    assert await manager.release_round(session_id, "req-bounded", generation=1)
    assert not manager.is_round_active(session_id)



@pytest.mark.anyio
async def test_consume_stream_stale_idle_snapshot_does_not_release_unarmed_follow_up(
    monkeypatch,
):
    """A stale idle close-up must not release an unarmed follow-up round (#9035).

    The convergence snapshot broadcasts non-terminal team.member frames through
    the real TeamManager.broadcast_event, which arms the active round. The
    release candidate must be captured before that broadcast.
    """
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.server.runtime import team_recovery

    session_id = "sess-stale-idle-follow-up"

    class _RealIdleManager(TeamManager):
        def __init__(self):
            super().__init__()
            self.broadcast_events: list[dict] = []
            self.idle_release_calls: list[tuple[str | None, bool]] = []

        async def broadcast_event(self, session_id, event, *, channel_id=None):
            self.broadcast_events.append(dict(event))
            return await super().broadcast_event(
                session_id, event, channel_id=channel_id
            )

        async def release_idle_round(self, session_id, *, expected_request_id=None):
            released = await super().release_idle_round(
                session_id, expected_request_id=expected_request_id
            )
            self.idle_release_calls.append((expected_request_id, released))
            return released

        async def release_current_round(self, session_id):
            # The persistent leader stream stays open after idle; only the
            # idle-release path would release the active follow-up round here.
            return False

    manager = _RealIdleManager()

    async def _fake_stream(**kwargs):
        # The follow-up round is admitted while the persistent stream is still
        # draining the previous round's late team.idle marker.
        manager.begin_round(
            session_id, "req-follow-up", generation=1, terminal_armed=False
        )
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.idle", "member_count": 1},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name, session_id, hide_dm=False):
            return None

    async def _fake_members(team_name):
        return [
            {
                "member_id": "team-leader",
                "execution_status": next(iter(team_helpers._EXECUTION_BACKSTOP_STATUSES)),
            }
        ]

    async def _fake_finalize(*, session_id, team_name):
        pass

    manager.begin_round(session_id, "req-old", generation=1, terminal_armed=True)
    assert await manager.release_round(session_id, "req-old", generation=1)

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(team_recovery, "observe", lambda *a, **k: False)
    monkeypatch.setattr(team_recovery, "snapshot", lambda sid: {"state": "running"})
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        team_helpers.TeamMonitorHandler,
        "get_member_list_from_db",
        staticmethod(_fake_members),
    )
    monkeypatch.setattr(
        team_helpers, "_persist_team_history_event", lambda *a, **k: None
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *a, **k: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **k: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_finalize)

    await team_helpers._consume_stream_with_query(
        "web",
        session_id,
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
        recovery_token="test-generation",
    )

    assert any(
        event.get("event_type") == "team.member"
        and event.get("event", {}).get("type") == "team.member.execution_changed"
        for event in manager.broadcast_events
    )
    assert manager.idle_release_calls == []
    assert manager.is_round_active(session_id)
    assert manager.active_round_request_id(session_id) == "req-follow-up"


@pytest.mark.anyio
async def test_consume_stream_with_query_skips_idle_release_for_stale_epoch(monkeypatch):
    """An epoch accepted while the close-up broadcasts must fence the idle release."""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    session_id = "sess-stale-idle-release"
    tm = TeamManager()
    broadcasted: list[dict] = []
    release_calls: list[str] = []
    original_release_idle_round = tm.release_idle_round

    async def _spy_release_idle_round(
        target_session_id: str, *, expected_request_id=None
    ) -> bool:
        release_calls.append(target_session_id)
        return await original_release_idle_round(
            target_session_id, expected_request_id=expected_request_id
        )

    async def _fake_broadcast(
        target_session_id: str,
        event: dict,
        *,
        channel_id: str | None = None,
    ) -> bool:
        broadcasted.append(dict(event))
        if (
            event.get("event_type") == "chat.processing_status"
            and event.get("is_processing") is False
        ):
            tm.record_accepted_activity_epoch(target_session_id, "stream-x", 2)
        return True

    async def _fake_snapshot(channel_id: str, target_session_id: str, team_name: str) -> None:
        pass

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={
                "event_type": "team.idle",
                "member_count": 1,
                "members": {"team-leader": "ready"},
                "stream_id": "stream-x",
                "activity_epoch": 1,
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, target_session_id: str, hide_dm: bool = False):
            return None

    async def _fake_finalize(*, session_id: str, team_name: str) -> None:
        pass

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(tm, "broadcast_event", _fake_broadcast)
    monkeypatch.setattr(tm, "release_idle_round", _spy_release_idle_round)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: tm)
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "_broadcast_member_execution_snapshot", _fake_snapshot)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda target_session_id, **k: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **k: None)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _fake_finalize)

    tm.begin_round(session_id, "req-1", generation=1, terminal_armed=True)
    tm.record_accepted_activity_epoch(session_id, "stream-x", 1)

    await team_helpers._consume_stream_with_query(
        "web",
        session_id,
        SimpleNamespace(
            team_name="team-stale",
            language="cn",
            leader=SimpleNamespace(member_name="team-leader"),
        ),
        "hello",
        round_id=1,
    )

    assert release_calls == []
    assert any(
        event.get("event_type") == "chat.processing_status"
        and event.get("is_processing") is False
        for event in broadcasted
    )


@pytest.mark.anyio
async def test_team_leader_usage_pairs_provider_calls_at_each_round_boundary(monkeypatch):
    from openjiuwen.agent_teams.schema.stream import TeamOutputSchema
    from openjiuwen.core.foundation.llm.schema.message import UsageMetadata

    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.extensions_v2.event_types.context_usage import TEAM_LEADER_MODEL_USAGE_FIELD
    from jiuwenswarm.server.runtime.session import session_token_usage

    session_id = "sess-team-leader-usage"
    leader = "team-leader"
    manager = TeamManager()
    published = Mock()
    broadcasted = []

    def context(call_id, *, role=TeamRole.LEADER, member=leader, occupancy_rate=0.25, **changes):
        return TeamOutputSchema(
            type="context.usage", index=0, role=role, source_member=member,
            payload={
                "session_id": session_id, "member_name": member, "request_id": call_id,
                "phase": "post_call", "depth": 0, "model": "test-model",
                "context_window": {
                    "input_tokens": 25, "limit_tokens": 100, "occupancy_rate": occupancy_rate,
                },
                **changes,
            },
        )

    async def model_call(call_id, counts, *, role=TeamRole.LEADER, member=leader):
        rail = JiuSwarmStreamEventRail(role=role.value, member_name=member)
        write_stream = AsyncMock()
        await rail._emit_llm_call_signal(SimpleNamespace(
            session=SimpleNamespace(write_stream=write_stream),
            inputs=SimpleNamespace(
                context_usage_request_id=call_id,
                response=SimpleNamespace(usage_metadata=UsageMetadata(
                    input_tokens=counts[0], output_tokens=counts[1],
                    total_tokens=counts[2], cache_tokens=counts[3],
                )),
            ),
        ), "llm_call_end")
        event = write_stream.await_args.args[0]
        assert (TEAM_LEADER_MODEL_USAGE_FIELD in event.payload) is (role == TeamRole.LEADER)
        return TeamOutputSchema.from_output(event, source_member=member, role=role)

    def terminal(event_type):
        return TeamOutputSchema(type="message", index=0, payload={"event_type": event_type})

    async def fake_stream(**kwargs):
        first = await model_call("first", (5, 2, 7, 1))
        yield context("first").model_copy(update={"role": " LEADER "})
        yield first.model_copy(update={"role": " LEADER "})
        yield first
        second = await model_call("second", (10, 3, 13, 2))
        yield second.model_copy(update={"source_member": None})
        yield context("second", occupancy_rate=23.5).model_copy(update={"source_member": None})

        yield context("foreign", session_id="other-session")
        yield await model_call("foreign", (100, 0, 100, 0))
        yield context("wrong-source").model_copy(update={"source_member": "other-member"})
        yield await model_call("wrong-source", (100, 0, 100, 0))
        yield context("child", depth=1)
        yield await model_call("child", (100, 0, 100, 0))
        yield context("teammate", role=TeamRole.TEAMMATE, member="worker")
        yield await model_call("teammate", (100, 0, 100, 0), role=TeamRole.TEAMMATE, member="worker")
        yield context("context-only")
        yield await model_call("counts-only", (100, 0, 100, 0))

        contexts = team_helpers._ACTIVE_ROUND_HISTORY_CONTEXT
        active_round = contexts.pop(session_id)
        yield context("unknown-turn")
        yield await model_call("unknown-turn", (100, 0, 100, 0))
        yield terminal("team.idle")
        published.assert_not_called()

        contexts[session_id] = active_round
        yield terminal("team.idle")
        assert published.call_count == 1

        yield context("first")
        yield first
        yield terminal("team.idle")
        assert published.call_count == 1

        team_helpers._ACTIVE_ROUND_HISTORY_CONTEXT[session_id] = team_helpers._RoundHistoryContext("turn-2", None)
        yield context("counts-only")
        yield context("zero")
        yield await model_call("zero", (0, 0, 0, 0))
        yield terminal("team.completed")

    monkeypatch.setitem(
        team_helpers._ACTIVE_ROUND_HISTORY_CONTEXT, session_id, team_helpers._RoundHistoryContext("turn-1", None),
    )
    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", fake_stream)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "notify_context_usage", published)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    monkeypatch.setattr(team_helpers, "_broadcast_team_state_snapshot", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _noop_broadcast)
    monkeypatch.setattr(session_token_usage, "get_session_token_usage", lambda _session_id: {"revision": 0})

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", session_id, SimpleNamespace(team_name="usage-team", leader=SimpleNamespace(member_name=leader)),
        "hello", round_request_id="turn-1",
    )

    first, second = published.call_args_list
    assert first.args[0] == team_helpers.ContextUsageUpdate(
        session_id=session_id, request_id="turn-1", input_tokens=15, output_tokens=5,
        total_tokens=20, cache_tokens=3, context_window_tokens=100, usage_percent=23.5, model="test-model",
    )
    assert first.kwargs["team_leader"] is True
    assert first.kwargs["context_usage"]["request_id"] == "second"
    assert first.kwargs["context_usage"]["role"] == TeamRole.LEADER.value
    assert second.args[0].request_id == "turn-2"
    assert second.args[0].total_tokens == 0
    assert second.args[0].usage_percent == 25
    assert second.kwargs["context_usage"]["request_id"] == "zero"
    assert all(TEAM_LEADER_MODEL_USAGE_FIELD not in event for event in broadcasted)
    assert not any(event["event_type"] == "chat.error" for event in broadcasted)


@pytest.mark.anyio
async def test_cancelled_stream_does_not_block_on_full_waiter_queue(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    session_id = "sess-cancel-full-waiter"
    manager = TeamManager()
    waiter: asyncio.Queue = asyncio.Queue(maxsize=1)
    waiter.put_nowait({"event_type": "already.queued"})
    manager.add_waiter(session_id, "req-cancel", waiter)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    stream_task = asyncio.create_task(
        _TeamHelpersTestApi.consume_stream_with_query(
            "tui",
            session_id,
            SimpleNamespace(team_name="demo-team"),
            "hello",
        )
    )
    manager.register_stream_task(session_id, stream_task)
    released = AsyncMock()
    manager.begin_round(
        session_id,
        "req-cancel",
        release_admission=released,
    )
    await asyncio.sleep(0)
    assert stream_task.done() is False

    stream_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stream_task, timeout=0.5)
    assert manager.has_stream_task(session_id) is False
    assert manager.is_round_active(session_id) is False
    released.assert_awaited_once()


@pytest.mark.anyio
async def test_team_manager_exclusive_waiter_routes_heartbeat_round_once():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-heartbeat-exclusive"
    browser_queue: asyncio.Queue = asyncio.Queue()
    heartbeat_queue: asyncio.Queue = asyncio.Queue()
    manager.add_waiter(session_id, "req-browser", browser_queue)
    manager.add_waiter(
        session_id,
        "hb-run-1",
        heartbeat_queue,
        exclusive=True,
    )

    await manager.broadcast_event(session_id, {"event_type": "chat.final"})

    assert await heartbeat_queue.get() == {"event_type": "chat.final"}
    assert browser_queue.empty()

    manager.remove_waiter(session_id, "hb-run-1")
    await manager.broadcast_event(session_id, {"event_type": "chat.final", "content": "next"})
    assert await browser_queue.get() == {"event_type": "chat.final", "content": "next"}


@pytest.mark.anyio
async def test_team_manager_busy_tracks_round_not_persistent_stream():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-round-busy"
    persistent_task = asyncio.create_task(asyncio.Event().wait())
    manager.register_stream_task(session_id, persistent_task)
    try:
        assert manager.has_stream_task(session_id) is True
        assert manager.is_round_active(session_id) is False

        released = AsyncMock()
        manager.begin_round(
            session_id,
            "req-round",
            release_admission=released,
            terminal_armed=True,
        )

        await manager.broadcast_event(
            session_id,
            {
                "event_type": "chat.processing_status",
                "is_processing": True,
                "is_complete": False,
            },
        )
        assert manager.is_round_active(session_id) is True

        await manager.broadcast_event(
            session_id,
            {
                "event_type": "chat.processing_status",
                "is_processing": False,
                "is_complete": True,
            },
        )
        assert manager.has_stream_task(session_id) is True
        assert manager.is_round_active(session_id) is False
        released.assert_awaited_once()
    finally:
        persistent_task.cancel()
        await asyncio.gather(persistent_task, return_exceptions=True)


@pytest.mark.anyio
async def test_final_only_interactive_round_emits_terminal_and_releases(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    monkeypatch.setattr(
        team_manager_module,
        "_TEAM_ROUND_FINAL_GRACE_SECONDS",
        0.0,
    )
    manager = TeamManager()
    session_id = "sess-final-only-round"
    queue: asyncio.Queue = asyncio.Queue()
    released = AsyncMock()
    manager.add_waiter(session_id, "req-final-only", queue)
    manager.begin_round(
        session_id,
        "req-final-only",
        release_admission=released,
    )

    await manager.broadcast_event(
        session_id,
        {"event_type": "chat.final", "content": "done"},
    )

    assert (await asyncio.wait_for(queue.get(), timeout=1.0))["content"] == "done"
    terminal = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert terminal["event_type"] == "chat.processing_status"
    assert terminal["is_processing"] is False
    assert terminal["is_complete"] is True
    for _ in range(10):
        if not manager.is_round_active(session_id):
            break
        await asyncio.sleep(0)
    assert manager.is_round_active(session_id) is False
    released.assert_awaited_once()


@pytest.mark.anyio
async def test_delegation_event_cancels_pending_final_only_terminal(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    monkeypatch.setattr(
        team_manager_module,
        "_TEAM_ROUND_FINAL_GRACE_SECONDS",
        0.05,
    )
    manager = TeamManager()
    session_id = "sess-final-then-delegation"
    queue: asyncio.Queue = asyncio.Queue()
    released = AsyncMock()
    manager.add_waiter(session_id, "req-delegated", queue)
    manager.begin_round(
        session_id,
        "req-delegated",
        release_admission=released,
    )

    await manager.broadcast_event(
        session_id,
        {"event_type": "chat.final", "content": "interim"},
    )
    await manager.broadcast_event(
        session_id,
        {
            "event_type": "team.task",
            "event": {"type": "team.task.created", "task_id": "task-1"},
        },
    )
    await asyncio.sleep(0.06)

    assert manager.is_round_active(session_id) is True
    released.assert_not_awaited()
    assert all(
        event.get("event_type") != "chat.processing_status"
        for event in list(queue._queue)
    )

    await manager.broadcast_event(
        session_id,
        {
            "event_type": "team.task",
            "event": {"type": "team.task.completed", "task_id": "task-1"},
        },
    )
    await manager.broadcast_event(
        session_id,
        {"event_type": "chat.final", "content": "real final"},
    )
    while manager.is_round_active(session_id):
        await asyncio.sleep(0)

    released.assert_awaited_once()


@pytest.mark.anyio
async def test_bounded_team_round_keeps_admission_through_late_event_grace():
    from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import (
        SessionRunAdmission,
    )
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    admission = SessionRunAdmission()
    manager = TeamManager()
    session_id = "sess-bounded-grace"
    old_queue: asyncio.Queue = asyncio.Queue()

    await admission.begin_team_user(session_id)
    await admission.complete_team_user_submission(session_id, accepted=True)

    async def _release() -> None:
        await admission.end_team_user(session_id)

    manager.add_waiter(session_id, "cron-old", old_queue, exclusive=True)
    manager.begin_round(
        session_id,
        "cron-old",
        release_admission=_release,
        defer_terminal_release=True,
        terminal_armed=True,
    )
    await manager.broadcast_event(
        session_id,
        {
            "event_type": "chat.processing_status",
            "is_processing": False,
            "is_complete": True,
        },
    )

    # Runtime terminal alone does not open a cross-round window.  The bounded
    # observer still owns admission while it drains late delegation events.
    assert manager.is_round_active(session_id) is True
    assert admission.is_user_active(session_id) is True
    assert await admission.try_begin_heartbeat(session_id, "hb-next") is False

    await manager.broadcast_event(
        session_id,
        {"event_type": "team.task", "event": {"type": "team.task.created"}},
    )
    assert (await old_queue.get())["event_type"] == "chat.processing_status"
    assert (await old_queue.get())["event_type"] == "team.task"

    manager.remove_waiter(session_id, "cron-old")
    assert await manager.release_round(session_id, "cron-old") is True
    assert await admission.try_begin_heartbeat(session_id, "hb-next") is True
    await admission.end_heartbeat(session_id, "hb-next")


@pytest.mark.anyio
async def test_duplicate_terminal_cannot_release_next_team_round():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-terminal-generation"
    released_a = AsyncMock()
    released_b = AsyncMock()
    queue_b: asyncio.Queue = asyncio.Queue()

    manager.begin_round(
        session_id,
        "round-a",
        release_admission=released_a,
        terminal_armed=True,
    )
    terminal = {
        "event_type": "chat.processing_status",
        "is_processing": False,
        "is_complete": True,
    }
    await manager.broadcast_event(session_id, terminal)
    released_a.assert_awaited_once()

    manager.add_waiter(session_id, "round-b", queue_b, exclusive=True)
    manager.begin_round(
        session_id,
        "round-b",
        release_admission=released_b,
    )

    # A second terminal from A arrives after B has acquired admission.  B has
    # not produced any event yet, so the stale frame is neither routed nor
    # allowed to release B.
    await manager.broadcast_event(session_id, terminal)
    assert manager.is_round_owner(session_id, "round-b") is True
    assert queue_b.empty()
    released_b.assert_not_awaited()

    await manager.broadcast_event(
        session_id,
        {"event_type": "chat.final", "content": "round-b-result"},
    )
    await manager.broadcast_event(session_id, terminal)
    assert (await queue_b.get())["event_type"] == "chat.final"
    assert (await queue_b.get())["event_type"] == "chat.processing_status"
    assert manager.is_round_active(session_id) is False
    released_b.assert_awaited_once()


@pytest.mark.anyio
async def test_abort_heartbeat_team_round_stops_runner_before_release(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-heartbeat-abort"
    stream_task = asyncio.create_task(asyncio.Event().wait())
    manager.register_stream_task(session_id, stream_task)
    manager._active_team_names[session_id] = "unit-team"
    monitor_handler = AsyncMock()
    manager.register_monitor(session_id, monitor_handler)
    manager._runner_team_agents[session_id] = object()
    manager._initialized_sessions.add(session_id)
    released = AsyncMock()
    manager.begin_round(
        session_id,
        "hb-cancelled",
        release_admission=released,
        defer_terminal_release=True,
    )
    stop_runner = AsyncMock(return_value=True)
    monkeypatch.setattr(
        team_manager_module.Runner,
        "stop_agent_team",
        stop_runner,
    )

    assert await manager.abort_round(session_id, "hb-cancelled") is True

    stop_runner.assert_awaited_once_with(
        team_name="unit-team",
        session_id=session_id,
    )
    assert stream_task.done() is True
    monitor_handler.stop.assert_awaited_once()
    assert manager.get_monitor(session_id) is None
    assert session_id not in manager._runner_team_agents
    assert manager.is_session_initialized(session_id) is False
    assert manager.is_runtime_active(session_id) is False
    assert manager.is_round_active(session_id) is False
    released.assert_awaited_once()


@pytest.mark.anyio
async def test_abort_heartbeat_team_round_waits_for_session_lifecycle_lock(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-heartbeat-abort-serialized"
    manager._active_team_names[session_id] = "unit-team"
    manager.begin_round(
        session_id,
        "hb-cancelled",
        defer_terminal_release=True,
    )
    stop_runner = AsyncMock(return_value=True)
    monkeypatch.setattr(
        team_manager_module.Runner,
        "stop_agent_team",
        stop_runner,
    )
    lifecycle_lock = manager._get_lifecycle_lock(session_id)
    await lifecycle_lock.acquire()
    abort_task = asyncio.create_task(
        manager.abort_round(session_id, "hb-cancelled")
    )
    await asyncio.sleep(0)

    stop_runner.assert_not_awaited()
    assert manager.is_round_active(session_id) is True

    lifecycle_lock.release()
    assert await asyncio.wait_for(abort_task, timeout=1.0) is True
    stop_runner.assert_awaited_once()
    assert manager.is_round_active(session_id) is False


@pytest.mark.anyio
async def test_cancelled_team_round_cold_recovery_binds_a_fresh_monitor(monkeypatch):
    """A stopped TeamAgent must not leave its monitor attached to recovery."""
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-heartbeat-monitor-recovery"
    manager._active_team_names[session_id] = "unit-team"
    manager.begin_round(
        session_id,
        "hb-cancelled",
        defer_terminal_release=True,
    )
    old_handler = AsyncMock()
    manager.register_monitor(session_id, old_handler)

    class _RecoveredMonitor:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False

        async def start(self) -> None:
            self.started = True

        async def stop(self) -> None:
            self.stopped = True

        async def events(self):
            if False:
                yield None

    recovered_monitor = _RecoveredMonitor()
    stop_runner = AsyncMock(return_value=True)
    get_monitor = AsyncMock(return_value=recovered_monitor)
    monkeypatch.setattr(
        team_manager_module.Runner,
        "stop_agent_team",
        stop_runner,
    )
    monkeypatch.setattr(
        team_helpers.Runner,
        "get_agent_team_monitor",
        get_monitor,
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    async def _consume_noop(*_args) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_consume_monitor_events", _consume_noop)

    assert await manager.abort_round(session_id, "hb-cancelled") is True
    old_handler.stop.assert_awaited_once()
    assert manager.get_monitor(session_id) is None

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        "web",
        session_id,
        "unit-team",
    )

    rebound_handler = manager.get_monitor(session_id)
    assert rebound_handler is not None
    assert rebound_handler is not old_handler
    assert rebound_handler.is_running is True
    assert recovered_monitor.started is True
    get_monitor.assert_awaited_once_with(
        team_name="unit-team",
        session_id=session_id,
        hide_dm=False,
    )
    await rebound_handler.stop()


class _LeaderBoundMonitor:
    """TeamMonitor stand-in whose streams stay open until ``stop()``."""

    def __init__(self, team_agent: object) -> None:
        self.team_agent = team_agent
        self.started = False
        self.stopped = False
        self._closed = asyncio.Event()

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True
        self._closed.set()

    async def events(self):
        await self._closed.wait()
        if False:
            yield None

    async def workflow_events(self):
        await self._closed.wait()
        if False:
            yield None


def _patch_leader_pool(monkeypatch, manager, pool: dict[str, object]) -> list[_LeaderBoundMonitor]:
    """Serve a fresh monitor bound to ``pool["leader"]`` on every lookup."""
    created: list[_LeaderBoundMonitor] = []

    async def _get_monitor(**_kwargs):
        monitor = _LeaderBoundMonitor(pool["leader"])
        created.append(monitor)
        return monitor

    async def _consume_noop(*_args) -> None:
        return None

    monkeypatch.setattr(team_helpers.Runner, "get_agent_team_monitor", _get_monitor)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)
    monkeypatch.setattr(team_helpers, "_consume_monitor_events", _consume_noop)
    monkeypatch.setattr(team_helpers, "_consume_workflow_events", _consume_noop)
    return created


@pytest.mark.anyio
async def test_ensure_monitor_rebinds_when_pool_leader_is_replaced(monkeypatch):
    """A leader rebuilt inside core activate (model change) must get a fresh monitor."""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-leader-rebuilt"
    pool: dict[str, object] = {"leader": object()}
    created = _patch_leader_pool(monkeypatch, manager, pool)

    await team_helpers.ensure_monitor_handlers_for_active_runtime("web", session_id, "unit-team")
    old_handler = manager.get_monitor(session_id)
    assert old_handler is not None and old_handler.is_running is True
    old_leader = pool["leader"]
    assert old_handler.bound_team_agent is old_leader

    # The paused runtime is rebuilt with a new leader instance behind swarm's back.
    pool["leader"] = object()
    await team_helpers.ensure_monitor_handlers_for_active_runtime("web", session_id, "unit-team")

    new_handler = manager.get_monitor(session_id)
    assert new_handler is not old_handler
    assert new_handler.is_running is True
    assert new_handler.bound_team_agent is pool["leader"]
    assert old_handler.is_running is False
    assert created[0].stopped is True
    assert created[-1].started is True and created[-1].stopped is False
    await new_handler.stop()


@pytest.mark.anyio
async def test_ensure_monitor_keeps_handler_bound_to_current_leader(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-leader-unchanged"
    pool: dict[str, object] = {"leader": object()}
    created = _patch_leader_pool(monkeypatch, manager, pool)

    await team_helpers.ensure_monitor_handlers_for_active_runtime("web", session_id, "unit-team")
    handler = manager.get_monitor(session_id)
    await team_helpers.ensure_monitor_handlers_for_active_runtime("web", session_id, "unit-team")

    assert manager.get_monitor(session_id) is handler
    assert handler.is_running is True
    assert created[0].stopped is False
    # The probe monitor for the second lookup is never started.
    assert created[1].started is False
    await handler.stop()


@pytest.mark.anyio
async def test_ensure_monitor_rebinds_workflow_handler_and_keeps_runs(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    session_id = "sess-leader-rebuilt-wf"
    pool: dict[str, object] = {"leader": object()}
    _patch_leader_pool(monkeypatch, manager, pool)
    monkeypatch.setattr(team_helpers, "restore_workflow_runs", lambda _sid: {})

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        "web", session_id, "unit-team", enable_swarmflow=True,
    )
    old_wf = manager.get_workflow_handler(session_id)
    assert old_wf is not None and old_wf.is_running is True
    in_memory_runs = {"run-1": SimpleNamespace(run_id="run-1")}
    monkeypatch.setattr(old_wf, "get_run_states", lambda: dict(in_memory_runs))

    pool["leader"] = object()
    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        "web", session_id, "unit-team", enable_swarmflow=True,
    )

    new_wf = manager.get_workflow_handler(session_id)
    assert new_wf is not old_wf
    assert old_wf.is_running is False
    assert new_wf.is_running is True
    assert new_wf.bound_team_agent is pool["leader"]
    assert set(new_wf.get_run_states()) == {"run-1"}
    await new_wf.stop()
    await manager.get_monitor(session_id).stop()


@pytest.mark.anyio
async def test_failed_stream_cancel_does_not_reenter_full_waiter_queue(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    runner_failed = asyncio.Event()

    async def failing_stream(**_kwargs):
        runner_failed.set()
        if False:
            yield None
        raise RuntimeError("runner failed")

    class _FailingRunner:
        run_agent_team_streaming = staticmethod(failing_stream)

    session_id = "sess-failed-cancel-full-waiter"
    manager = TeamManager()
    waiter: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.add_waiter(session_id, "req-failed-cancel", waiter)
    monkeypatch.setattr(team_helpers, "Runner", _FailingRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    stream_task = asyncio.create_task(
        _TeamHelpersTestApi.consume_stream_with_query(
            "tui",
            session_id,
            SimpleNamespace(team_name="demo-team"),
            "hello",
        )
    )
    manager.register_stream_task(session_id, stream_task)
    await asyncio.wait_for(runner_failed.wait(), timeout=0.5)
    await asyncio.sleep(0)
    assert stream_task.done() is False

    stream_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stream_task, timeout=0.5)
    assert manager.has_stream_task(session_id) is False


@pytest.mark.anyio
async def test_consume_stream_with_query_broadcasts_leader_task_failed_detail_and_final(monkeypatch):
    broadcasted: list[dict] = []
    detail = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "BadRequestError: deepseek-v4-X is invalid, use deepseek-v4-pro or deepseek-v4-flash"
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-leader-error",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "chat.error",
        "chat.final",
        "chat.processing_status",
    ]
    assert "deepseek-v4-X" in broadcasted[1]["error"]
    assert "deepseek-v4-pro" in broadcasted[1]["error"]
    assert broadcasted[1]["rid"] == 1
    assert broadcasted[2] == {
        "event_type": "chat.final",
        "content": "",
        "session_id": "sess-leader-error",
        "rid": 1,
    }
    # The finally block now also broadcasts a terminal
    # chat.processing_status{is_processing:False} on the error path so
    # the frontend always gets an explicit terminal signal.
    assert any(
        event.get("event_type") == "chat.processing_status"
        and event.get("is_processing") is False
        for event in broadcasted
    )


@pytest.mark.anyio
async def test_consume_stream_with_query_does_not_final_teammate_task_failed(monkeypatch):
    broadcasted: list[dict] = []
    detail = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "BadRequestError: deepseek-v4-X is invalid, use deepseek-v4-pro or deepseek-v4-flash"
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-teammate-error",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "chat.error",
        "chat.processing_status",
    ]
    assert "deepseek-v4-X" in broadcasted[1]["error"]
    assert broadcasted[1]["role"] == TeamRole.TEAMMATE.value
    assert broadcasted[1]["member_name"] == "analyst"


def test_extract_query_directives_strips_hide_dm_prefix_and_flags():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives(
        "/hide_dm please summarize"
    )
    assert hide_dm is True
    assert debug is False
    assert cleaned == "please summarize"


@pytest.mark.anyio
async def test_consume_stream_with_query_deduplicates_ask_user_questions(monkeypatch):
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "request_id": "tool-ask-1",
                "questions": [{"question": "请选择", "header": "选择", "options": []}],
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "request_id": "tool-ask-1",
                "questions": [{"question": "请选择", "header": "选择", "options": []}],
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-ask-dedupe",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    ask_events = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.ask_user_question"
    ]
    assert len(ask_events) == 1
    assert ask_events[0]["request_id"] == "tool-ask-1"


@pytest.mark.anyio
async def test_held_permission_card_is_delivered_again_after_the_sibling_runs(monkeypatch):
    broadcasted: list[dict] = []
    permission_ask = {
        "request_id": "call-held",
        "source": "permission_interrupt",
        "interrupt_id": "intr-held",
        "questions": [{"question": "bash: curl", "header": "确认", "options": []}],
    }

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload=permission_ask,
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload=permission_ask,
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="tool_result",
            payload={"tool_call_id": "call-approved", "tool_name": "bash", "result": "ok"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload=permission_ask,
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-held-permission",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    ask_events = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.ask_user_question"
    ]
    assert [event["request_id"] for event in ask_events] == ["call-held", "call-held"]
    assert all(event["interrupt_id"] == "intr-held" for event in ask_events)


@pytest.mark.anyio
async def test_consume_stream_with_query_forwards_the_leader_pause_with_its_interrupt_id(monkeypatch):
    from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest

    broadcasted: list[dict] = []
    request = ToolCallInterruptRequest(
        tool_call_id="tool-ask-1",
        tool_name="ask_user",
        tool_args='{"query": "Which colour?"}',
        interrupt_id="intr_ask_1",
        interrupt_kind="ask_user",
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="__interaction__",
            payload=SimpleNamespace(id="tool-ask-1", value=request),
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-ask-pause",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    ask_events = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.ask_user_question"
    ]
    assert [(event["request_id"], event["interrupt_id"], event["kind"]) for event in ask_events] == [
        ("tool-ask-1", "intr_ask_1", "ask_user"),
    ]
    assert ask_events[0]["questions"][0]["question"] == "Which colour?"

def test_extract_query_directives_ignores_non_prefix():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives(
        "/hide_dmsomething else"
    )
    assert hide_dm is False
    assert debug is False
    assert cleaned == "/hide_dmsomething else"


def test_extract_query_directives_handles_bare_hide_dm():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives("/hide_dm")
    assert hide_dm is True
    assert debug is False
    assert cleaned == ""


@pytest.mark.anyio
async def test_consume_stream_with_query_propagates_hide_dm_to_monitor(monkeypatch):
    captured: dict[str, object] = {}

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            captured["team_name"] = team_name
            captured["session_id"] = session_id
            captured["hide_dm"] = hide_dm
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            pass

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str,
                session_id: str,
                channel_id: str,
        ) -> None:
            pass

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_broadcast_event", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-hide-dm",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
        envs={"hide_dm": True},
    )

    assert captured == {
        "team_name": "demo-team",
        "session_id": "sess-hide-dm",
        "hide_dm": True,
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_requires_skill_name_for_bare_evolve():
    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve",
    )

    assert result == {
        "output": "请补充 Skill 名称：`/evolve <skill_name> [user_query]`",
        "result_type": "error",
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_submits_evolve_request_without_intent(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "demo-skill"
    assert "prepare_skill_evolution" in result["followup_prompt"]
    assert 'subject={"kind": "swarm-skill", "name": "demo-skill"}' in result["followup_prompt"]
    assert 'user_intent=""' in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_submits_explicit_evolve_request(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "demo-skill"
    assert "prepare_skill_evolution" in result["followup_prompt"]
    assert 'subject={"kind": "swarm-skill", "name": "demo-skill"}' in result["followup_prompt"]
    assert "improve review flow" in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_uses_regular_skill_subject_kind(tmp_path):
    skills_dir = _write_regular_skill(tmp_path, "regular-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve regular-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "regular-skill"
    assert 'subject={"kind": "skill", "name": "regular-skill"}' in result["followup_prompt"]
    assert "swarm-skill" not in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_returns_agent_driven_followup_for_xlsx(tmp_path):
    user_intent = "没有特殊要求时格式尽量简洁，如果使用颜色也需要保持美观"
    skills_dir = _write_team_skill(tmp_path, "xlsx")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        f"/evolve xlsx {user_intent}",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "xlsx"
    assert result["result_type"] == "followup"
    assert user_intent in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_reports_missing_skill(tmp_path):
    skills_dir = str(tmp_path / "team-workspace" / "skills")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "error"
    assert "未找到 Skill 'demo-skill'" in result["output"]


@pytest.mark.anyio
async def test_handle_team_slash_command_simplify_reports_noop(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-simplify",
        "/evolve_simplify demo-skill",
        skills_dir=skills_dir,
    )

    assert result == {
        "output": "Skill 'demo-skill' 暂无演进经验，无需整理。",
        "result_type": "answer",
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_lists_regular_skill_records(tmp_path):
    skills_dir = _write_regular_skill(
        tmp_path,
        "regular-skill",
        records=[_evolution_record("Improve regular retry flow")],
    )

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve_list regular-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "answer"
    assert 'Skill "regular-skill"' in result["output"]
    assert "Improve regular retry flow" in result["output"]


# ---------------------------------------------------------------------------
# WorkflowMonitorHandler integration tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ensure_monitor_handlers_creates_workflow_handler_when_swarmflow_enabled(monkeypatch):
    """creates a WorkflowMonitorHandler and registers it when enable_swarmflow=True."""
    registered_handlers: dict[str, object] = {}
    channel_id = "web"
    session_id = "sess-wf-int"
    team_name = "demo-team"

    class _FakeMonitor:
        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def workflow_events(self):
            return
            yield

        async def events(self):
            return
            yield

    class _FakeRunner:
        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, **kwargs):
            return _FakeMonitor()

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_monitor(sid: str):
            return None

        @staticmethod
        def register_monitor(sid: str, handler: object) -> None:
            pass

        @staticmethod
        def get_workflow_handler(sid: str):
            return registered_handlers.get(sid)

        @staticmethod
        def register_workflow_handler(sid: str, handler: object) -> None:
            registered_handlers[sid] = handler

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())

    consume_calls: list[tuple] = []

    async def _fake_consume_wf(cid, sid, handler):
        consume_calls.append((cid, sid, handler))

    async def _fake_consume_monitor(cid, sid, handler):
        pass

    monkeypatch.setattr(team_helpers, "_consume_workflow_events", _fake_consume_wf)
    monkeypatch.setattr(team_helpers, "_consume_monitor_events", _fake_consume_monitor)

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        channel_id, session_id, team_name, enable_swarmflow=True,
    )

    wf_handler = registered_handlers.get(session_id)
    assert wf_handler is not None
    assert wf_handler.session_id == session_id
    assert wf_handler.is_running is True

    await asyncio.sleep(0)
    assert len(consume_calls) == 1
    assert consume_calls[0][0] == channel_id
    assert consume_calls[0][1] == session_id


@pytest.mark.anyio
async def test_ensure_monitor_handlers_skips_workflow_handler_when_swarmflow_disabled(monkeypatch):
    """not create WorkflowMonitorHandler when enable_swarmflow=False (the default)."""
    registered_wf_handlers: dict[str, object] = {}
    channel_id = "web"
    session_id = "sess-no-swarmflow"
    team_name = "demo-team"

    class _FakeMonitor:
        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def events(self):
            return
            yield

    class _FakeRunner:
        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, **kwargs):
            return _FakeMonitor()

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_monitor(sid: str):
            return None

        @staticmethod
        def register_monitor(sid: str, handler: object) -> None:
            pass

        @staticmethod
        def get_workflow_handler(sid: str):
            return registered_wf_handlers.get(sid)

        @staticmethod
        def register_workflow_handler(sid: str, handler: object) -> None:
            registered_wf_handlers[sid] = handler

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())
    monkeypatch.setattr(team_helpers, "_consume_monitor_events", lambda *a: None)

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        channel_id, session_id, team_name, enable_swarmflow=False,
    )

    assert registered_wf_handlers.get(session_id) is None


@pytest.mark.anyio
async def test_consume_workflow_events_broadcasts_raw_for_tui(monkeypatch):
    """On the TUI channel _consume_workflow_events broadcasts workflow.updated as-is."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-wf-consume",
        "workflow": {"name": "test-flow", "status": "running"},
    }

    class _FakeWorkflowHandler:
        is_running = True
        # The consumer owns the emission contract and reads these cross-class.
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()

        async def events(self):
            yield event

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    handler = _FakeWorkflowHandler()
    await _TeamHelpersTestApi.consume_workflow_events(
        "tui", "sess-wf-consume", handler,
    )

    assert broadcasted == [event]


@pytest.mark.anyio
async def test_consume_workflow_events_converts_to_team_events_for_web(monkeypatch):
    """On a web channel _consume_workflow_events converts workflow.updated into team events."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-wf-web",
        "workflow": {
            "id": "run-9",
            "name": "test-flow",
            "status": "running",
            "phases": [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [
                        {"id": "researcher-1", "name": "researcher", "status": "running"}
                    ],
                }
            ],
        },
    }

    class _FakeWorkflowHandler:
        is_running = True
        # The consumer owns the emission contract and reads these cross-class.
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()

        async def events(self):
            yield event

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    handler = _FakeWorkflowHandler()
    await _TeamHelpersTestApi.consume_workflow_events(
        "web", "sess-wf-web", handler,
    )

    # All channels receive the raw workflow.updated (web tree view); web
    # additionally receives converted team.* envelopes.
    assert broadcasted
    assert "workflow.updated" in [e["event_type"] for e in broadcasted]
    team_events = [e for e in broadcasted if e["event_type"] in ("team.member", "team.task")]
    assert team_events
    types = [e["event"]["type"] for e in team_events]
    assert "team.task.claimed" in types
    assert "team.member.spawned" in types


@pytest.mark.anyio
async def test_consume_workflow_events_human_popup_carries_run_executor(monkeypatch):
    """The human popup reads a phase delta, which omits attribution by
    convention; the run state supplies the executor for the popup meta."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-wf-human",
        "workflow": {
            "id": "run-human",
            "name": "probe-alice-human",
            "status": "running",
            "phases": [
                {
                    "id": "ask-1",
                    "name": "ask",
                    "status": "running",
                    "agents": [
                        {
                            "id": "agent-choice",
                            "name": "选色",
                            "status": "waiting_for_human",
                            "correlation_id": "ask:选色:0",
                            "human_prompt": "红还是蓝？",
                        }
                    ],
                }
            ],
        },
    }

    class _RunState:
        executor = "alice"

    class _FakeWorkflowHandler:
        is_running = True
        # The consumer owns the emission contract and reads these cross-class.
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()

        def get_run_states(self):
            return {"run-human": _RunState()}

        async def events(self):
            yield event

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    handler = _FakeWorkflowHandler()
    await _TeamHelpersTestApi.consume_workflow_events(
        "web", "sess-wf-human", handler,
    )

    popups = [e for e in broadcasted if e["event_type"] == "chat.ask_user_question"]
    assert popups
    meta = popups[0]["swarmflow_meta"]
    assert meta["executor"] == "alice"
    assert meta["workflow_name"] == "probe-alice-human"
    assert meta["run_id"] == "run-human"


@pytest.mark.anyio
async def test_consume_workflow_events_does_not_emit_budget_exhausted_chat_error(monkeypatch):
    """Budget exhaustion is conveyed by the workflow.updated frame's
    budget_exhausted_scope; the consumer must not emit a separate chat.error."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-budget",
        "workflow": {
            "id": "run-budget",
            "status": "stopped",
            "budget_exhausted_scope": "session",
            "budget": {"total": 1000, "spent": 1000, "remaining": 0, "exhausted": True},
        },
    }

    class _FakeWorkflowHandler:
        is_running = True
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()

        async def events(self):
            yield event

        @staticmethod
        def get_run_states():
            return {}

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    await _TeamHelpersTestApi.consume_workflow_events(
        "web", "sess-budget", _FakeWorkflowHandler(),
    )

    assert "workflow.updated" in [item.get("event_type") for item in broadcasted]
    assert not [item for item in broadcasted if item.get("event_type") == "chat.error"]


@pytest.mark.anyio
async def test_consume_workflow_events_dedup_survives_consumer_restart(monkeypatch):
    """A resume relaunch replays the whole event history (cached prefix):
    every already-completed phase's agents re-emit started+completed. The
    dedup state must live on the handler (session-scoped) — the consumer
    loop is cancelled on team pause and restarted on wake, and a fresh
    loop re-emitted the replayed events, double-counting finished work on
    the task board.
    """
    from jiuwenswarm.agents.harness.team.handlers.workflow_monitor_handler import (
        WorkflowMonitorHandler,
    )

    broadcasted: list[dict[str, object]] = []
    replay = {
        "event_type": "workflow.updated", "session_id": "s",
        "workflow": {"id": "r", "status": "running", "phases": [{
            "id": "p1", "name": "p1", "status": "completed",
            "agents": [{"id": "a1", "name": "w", "status": "completed"}],
        }]},
    }
    live = {
        "event_type": "workflow.updated", "session_id": "s",
        "workflow": {"id": "r", "status": "running", "phases": [{
            "id": "p2", "name": "p2", "status": "running",
            "agents": [{"id": "a2", "name": "w", "status": "running"}],
        }]},
    }

    class _Handler(WorkflowMonitorHandler):
        def __init__(self):
            # Bypass the real __init__ (it needs a TeamMonitor); keep the
            # session-scoped dedup state the consumer reads.
            self._runs = {}
            self.seen_phase = {}
            self.seen_agent = {}
            self.spawned_members = set()
            self.seen_activity = {}
            self.seen_human_waiting = set()

        is_running = True

        async def events(self):
            yield replay

    # First consumer pass sees the phase-1 events (counts them), then the
    # team pauses: the loop is cancelled, its local dedup dies.
    class _TM:
        def pop_held_idle(self, sid):
            return None

    handler = _Handler()
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _TM())
    await _TeamHelpersTestApi.consume_workflow_events("web", "s", handler)

    first_pass = [e for e in broadcasted if e.get("event_type") == "team.task"]
    assert any(e["event"]["task_id"].endswith("p1") for e in first_pass)

    # Second consumer pass (after wake): the engine replays the SAME phase-1
    # events plus the genuinely new phase-2 agent.
    async def events2():
        yield replay
        yield live

    handler.events = events2
    broadcasted.clear()  # second_pass must only see what THIS pass emits
    await _TeamHelpersTestApi.consume_workflow_events("web", "s", handler)

    second_pass = [e for e in broadcasted if e.get("event_type") == "team.task"]
    p1_events = [e for e in second_pass if e["event"]["task_id"].endswith("p1")]
    p2_events = [e for e in second_pass if e["event"]["task_id"].endswith("p2")]
    # replayed phase-1 events are deduped (no new claimed/completed);
    # the new phase-2 agent is announced.
    assert p1_events == []
    assert any(e["event"]["type"] == "team.task.claimed" for e in p2_events)


@pytest.mark.anyio
async def test_consume_workflow_events_releases_held_idle_when_last_run_leaves_active(monkeypatch):
    """team.idle is a one-shot marker. When the idle guard swallows it because
    a run is active, and a tree-view pause/stop later drains the active set
    with no leader activity in between, nothing re-emits idle and the lamp
    stays lit forever. The workflow consumer must release the held marker
    the moment every run has left the active set.
    """
    from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState

    broadcasted: list[dict[str, object]] = []
    paused = WorkflowRunState(id="r", status="paused")
    event = {"event_type": "workflow.updated", "session_id": "s", "workflow": {"id": "r", "status": "paused"}}

    class _Handler:
        is_running = True
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()
        async def events(self):
            yield event
        def get_run_states(self):
            return {"r": paused}

    class _TM:
        def __init__(self):
            self.held = {"rid": "req-1", "member_count": 1}
        def pop_held_idle(self, sid):
            h, self.held = self.held, None
            return h

    tm = _TM()
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: tm)

    await _TeamHelpersTestApi.consume_workflow_events("web", "s", _Handler())

    status = [e for e in broadcasted if e.get("event_type") == "chat.processing_status"]
    assert status == [{
        "event_type": "chat.processing_status", "session_id": "s", "rid": "req-1",
        "is_processing": False, "is_complete": True, "member_count": 1,
    }]
    assert tm.held is None


@pytest.mark.anyio
async def test_consume_workflow_events_keeps_held_idle_on_natural_completion(monkeypatch):
    """A run that completes on its own wakes the leader (completion injection),
    and the leader's own team.idle turns the lamp off after it reports.
    Releasing the held marker on the last agent_completed / workflow_completed
    turned the lamp off ~12ms before the leader woke, so it flickered off→on.
    Only pause / stop — terminal transitions that do NOT wake the leader —
    may release the held marker.
    """
    from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState

    broadcasted: list[dict[str, object]] = []
    done = WorkflowRunState(id="r", status="completed")
    events = [
        {"event_type": "workflow.updated", "session_id": "s", "workflow": {"id": "r", "status": "running"}},
        {"event_type": "workflow.updated", "session_id": "s", "workflow": {"id": "r", "status": "completed"}},
    ]

    class _Handler:
        is_running = True
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()
        async def events(self):
            for e in events:
                yield e
        def get_run_states(self):
            return {"r": done}

    class _TM:
        def __init__(self):
            self.held = {"rid": "req-1", "member_count": 1}
            self.pops = 0
        def pop_held_idle(self, sid):
            self.pops += 1
            h, self.held = self.held, None
            return h

    tm = _TM()
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: tm)

    await _TeamHelpersTestApi.consume_workflow_events("web", "s", _Handler())

    # The consumer's per-event try/except would swallow an assert inside the
    # fake, so the fake records and we assert here.
    assert tm.pops == 0 and tm.held is not None
    assert not [e for e in broadcasted if e.get("event_type") == "chat.processing_status"]


@pytest.mark.anyio
async def test_consume_workflow_events_keeps_held_idle_while_a_run_is_active(monkeypatch):
    from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState

    broadcasted: list[dict[str, object]] = []
    live = WorkflowRunState(id="r", status="running")
    live.phases = []
    event = {"event_type": "workflow.updated", "session_id": "s", "workflow": {"id": "r", "status": "running"}}

    class _Handler:
        is_running = True
        seen_phase: dict = {}
        seen_agent: dict = {}
        spawned_members: set = set()
        seen_activity: dict = {}
        seen_human_waiting: set = set()
        async def events(self):
            yield event
        def get_run_states(self):
            return {"r": live}

    class _TM:
        def __init__(self):
            self.pops = 0
        def pop_held_idle(self, sid):
            self.pops += 1
            return {"rid": "req-1", "member_count": 1}

    tm = _TM()
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    monkeypatch.setattr(team_helpers, "_run_lamp_active", lambda run: True)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: tm)

    await _TeamHelpersTestApi.consume_workflow_events("web", "s", _Handler())

    assert tm.pops == 0
    assert not [e for e in broadcasted if e.get("event_type") == "chat.processing_status"]


@pytest.mark.anyio
async def test_consume_stream_with_query_calls_ensure_workflow_handler_after_runtime_ready(monkeypatch):
    """After runtime_ready, calls ensure_workflow_handler_for_active_runtime if a team_agent is available."""
    calls: list[str] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    def _record_add_event_listener(cb):
        calls.append("add_event_listener")

    fake_team_agent = SimpleNamespace()
    fake_team_agent.add_event_listener = _record_add_event_listener

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            calls.append(f"commit:{session_id}:{team_name}")

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append("hooks")

        @staticmethod
        def resolve_team_agent(session_id: str):
            return fake_team_agent

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            calls.append("register_workflow_handler")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task, *, generation: int | None = None) -> None:
            calls.append("register_stream_task")

    async def _fake_monitor(*args, **kwargs):
        calls.append("ensure_monitor_handlers")

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())
    monkeypatch.setattr(team_helpers, "_broadcast_event", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kw: calls.append("sync"))
    monkeypatch.setattr(team_helpers, "ensure_monitor_handlers_for_active_runtime", _fake_monitor)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **kw: calls.append("watcher"))
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda sid: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_consume_workflow_events", lambda *a: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-wf-ready",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    # The merged function is called once for both monitor and workflow handler
    assert "ensure_monitor_handlers" in calls


class _CancellableStreamTask:
    """Minimal asyncio.Task stand-in: supports done/cancel/await like production code expects."""

    def __init__(self, *, cancelled: list[str], session_id: str) -> None:
        self._cancelled = cancelled
        self._session_id = session_id
        self._done = False

    def done(self) -> bool:
        return self._done

    def cancel(self) -> None:
        self._done = True

    def __await__(self):
        async def _finish() -> None:
            if self._done:
                self._cancelled.append(self._session_id)
                raise asyncio.CancelledError()
            await asyncio.Event().wait()

        return _finish().__await__()


def _make_cancellable_stream_task(*, cancelled: list[str], session_id: str) -> _CancellableStreamTask:
    return _CancellableStreamTask(cancelled=cancelled, session_id=session_id)


@pytest.mark.anyio
async def test_try_finish_cron_team_stream_cancels_background_task(monkeypatch):
    """Cron waiter should end the team stream once workflow completes and leader reports."""
    _CronFakeManager.reset()
    channel_id = "tui"
    session_id = "sess-cron-finish"
    waiter_key = (channel_id, session_id)

    cancelled: list[str] = []
    processing_done: list[dict[str, object]] = []

    _CronFakeManager._stream_tasks[session_id] = _make_cancellable_stream_task(
        cancelled=cancelled, session_id=session_id,
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _CronFakeManager)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(processing_done),
    )

    _TeamHelpersTestApi.seed_cron_team_waiter(waiter_key, "cron-job-1:123")

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "最终报告即将生成，请稍候。",
            "rid": 7,
        },
    )
    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "workflow.updated",
            "workflow": {"status": "completed"},
        },
    )
    await asyncio.sleep(0)
    assert cancelled == []

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "## 审查完成\n\n最终建议: approve",
            "rid": 7,
        },
    )
    await asyncio.sleep(0)

    assert cancelled == [session_id]
    assert processing_done[-1]["event_type"] == "chat.processing_status"
    assert processing_done[-1]["is_processing"] is False
    _TeamHelpersTestApi.clear_cron_team_waiter(waiter_key)


@pytest.mark.anyio
async def test_try_finish_cron_team_stream_on_leader_final_without_team_completed(monkeypatch):
    """Harness teams may emit chat.final without team.completed."""
    _CronFakeManager.reset()
    channel_id = "tui"
    session_id = "sess-cron-final-only"
    waiter_key = (channel_id, session_id)

    cancelled: list[str] = []
    processing_done: list[dict[str, object]] = []

    _CronFakeManager._stream_tasks[session_id] = _make_cancellable_stream_task(
        cancelled=cancelled, session_id=session_id,
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _CronFakeManager)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(processing_done),
    )
    monkeypatch.setattr(team_helpers, "_CRON_DELEGATION_GRACE_SECONDS", 0.0)

    _TeamHelpersTestApi.seed_cron_team_waiter(waiter_key, "cron-job-2:456")

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "## GLM vs DeepSeek\n\n对比汇总完成。",
            "rid": 3,
        },
    )
    await asyncio.sleep(0.05)

    assert cancelled == [session_id]
    assert processing_done[-1]["event_type"] == "chat.processing_status"
    assert processing_done[-1]["is_processing"] is False
    _TeamHelpersTestApi.clear_cron_team_waiter(waiter_key)


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_broadcasts_member_and_task_status(monkeypatch):
    broadcast_events: list[dict] = []

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            return {
                "team_id": "team-snapshot-test",
                "members": [
                    {"member_id": "agent1", "status": "ready"},
                    {"member_id": "agent2", "status": "busy"},
                ],
                "tasks": [
                    {"task_id": "task-1", "status": "completed", "assignee": "agent1"},
                    {"task_id": "task-2", "status": "in_progress", "assignee": "agent2"},
                ],
            }

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    # Verify member snapshots
    member_events = [e for e in broadcast_events if e.get("event_type") == "team.member"]
    assert len(member_events) == 2
    assert member_events[0]["event"]["member_id"] == "agent1"
    assert member_events[0]["event"]["new_status"] == "ready"
    assert member_events[1]["event"]["member_id"] == "agent2"
    assert member_events[1]["event"]["new_status"] == "busy"

    # Verify task snapshots
    task_events = [e for e in broadcast_events if e.get("event_type") == "team.task"]
    assert len(task_events) == 2
    assert task_events[0]["event"]["task_id"] == "task-1"
    assert task_events[0]["event"]["status"] == "completed"
    assert task_events[1]["event"]["task_id"] == "task-2"
    assert task_events[1]["event"]["status"] == "in_progress"


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_replay_dedupes_agent_ids_across_phases(monkeypatch):
    """Iterative loops reuse an agent id across phases; the replay emits it once.

    The live path keeps a session-wide ``spawned_members`` set; without the
    replay-side dedup a run whose phases repeat an agent id would emit (and
    persist) duplicate spawned events and history rows.
    """
    broadcast_events: list[dict] = []
    loop_run = WorkflowRunState(
        id="run-loop",
        name="flow-loop",
        status="running",
        phases=[
            WorkflowPhaseState(
                id=f"p{n}",
                name=f"phase-{n}",
                status="completed",
                agents=[
                    WorkflowAgentState(
                        id="same-agent", name="coder", status="completed",
                        kind="agent", agent_type="codex",
                    )
                ],
            )
            for n in (1, 2)
        ],
    )

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            return {"team_id": "team-snapshot-test", "members": [], "tasks": []}

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_workflow_handler(session_id: str):
            return SimpleNamespace(get_run_states=lambda: {"run-loop": loop_run})

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    spawned = [e for e in broadcast_events if e["event"]["type"] == "team.member.spawned"]
    assert len(spawned) == 1
    assert spawned[0]["event"]["member_id"] == "run-loop:same-agent"


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_replays_mirrored_workflow_members(monkeypatch):
    """A page refresh restores mirrored workflow members from checkpointed runs.

    Mirrored members have no DB row — they exist only as broadcast events, so a
    full page reload loses them (finished runs permanently). The snapshot replay
    re-emits the same spawned events the live path produces, grouped by
    ``workflow_run_id``, including members of already-finished runs, with the
    same ``cli_agent`` / ``role`` identity fields and a status mapped onto the
    member busy/idle convention.
    """
    broadcast_events: list[dict] = []
    running_run = WorkflowRunState(
        id="run-running",
        name="flow-running",
        status="running",
        phases=[
            WorkflowPhaseState(
                id="p1",
                name="phase",
                status="running",
                agents=[
                    WorkflowAgentState(
                        id="a-claude", name="c", status="running",
                        kind="agent", agent_type="claude",
                    ),
                    WorkflowAgentState(
                        id="a-human", name="h", status="running",
                        kind="human", node_type="human",
                    ),
                ],
            )
        ],
    )
    finished_run = WorkflowRunState(
        id="run-finished",
        name="flow-finished",
        status="completed",
        phases=[
            WorkflowPhaseState(
                id="p2",
                name="phase",
                status="completed",
                agents=[
                    WorkflowAgentState(
                        id="b-claude", name="c", status="completed",
                        kind="agent", agent_type="claude",
                    ),
                    WorkflowAgentState(
                        id="b-human", name="h", status="completed",
                        kind="human", node_type="human",
                    ),
                ],
            )
        ],
    )

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            return {
                "team_id": "team-snapshot-test",
                "members": [{"member_id": "agent1", "status": "ready"}],
                "tasks": [],
            }

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_workflow_handler(session_id: str):
            return SimpleNamespace(
                get_run_states=lambda: {
                    "run-running": running_run,
                    "run-finished": finished_run,
                }
            )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    spawned = [e for e in broadcast_events if e["event"]["type"] == "team.member.spawned"]
    assert len(spawned) == 4
    by_id = {e["event"]["member_id"]: e["event"] for e in spawned}
    claude = by_id["run-running:a-claude"]
    assert claude["workflow_run_id"] == "run-running"
    assert claude["name"] == "c"
    assert claude["team_id"] == "team-snapshot-test"
    assert claude["cli_agent"] == "claude"
    assert "role" not in claude
    assert claude["status"] == "busy"
    human = by_id["run-running:a-human"]
    assert human["workflow_run_id"] == "run-running"
    assert human["role"] == "human_agent"
    assert "mode" not in human
    assert "cli_agent" not in human
    # finished run: member_id carries its own run id, terminal node maps to idle
    assert by_id["run-finished:b-claude"]["workflow_run_id"] == "run-finished"
    assert by_id["run-finished:b-claude"]["status"] == "idle"
    assert by_id["run-finished:b-human"]["workflow_run_id"] == "run-finished"


@pytest.mark.anyio
@pytest.mark.parametrize("colliding_field", ["members", "departed_members"])
async def test_broadcast_team_state_snapshot_skips_run_member_colliding_with_db(monkeypatch, colliding_field):
    """A DB member already covering a run member id is not emitted twice.

    A departed DB member still owns its id, so it blocks the replay too.
    """
    broadcast_events: list[dict] = []
    run = WorkflowRunState(
        id="run-1",
        name="flow-1",
        status="running",
        phases=[
            WorkflowPhaseState(
                id="p1",
                name="phase",
                status="running",
                agents=[
                    WorkflowAgentState(
                        id="a-claude", name="c", status="running",
                        kind="agent", agent_type="claude",
                    ),
                    WorkflowAgentState(
                        id="a-human", name="h", status="running",
                        kind="human", node_type="human",
                    ),
                ],
            )
        ],
    )

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            snapshot = {
                "team_id": "team-snapshot-test",
                "members": [{"member_id": "agent1", "status": "ready"}],
                "departed_members": [],
                "tasks": [],
            }
            snapshot[colliding_field].append({"member_id": "run-1:a-claude", "status": "busy"})
            return snapshot

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_workflow_handler(session_id: str):
            return SimpleNamespace(get_run_states=lambda: {"run-1": run})

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    spawned = [e for e in broadcast_events if e["event"]["type"] == "team.member.spawned"]
    assert [e["event"]["member_id"] for e in spawned] == ["run-1:a-human"]


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_no_workflow_handler_adds_nothing(monkeypatch):
    """Without a workflow handler / run states the snapshot broadcast is unchanged."""
    broadcast_events: list[dict] = []

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            return {
                "team_id": "team-snapshot-test",
                "members": [{"member_id": "agent1", "status": "ready"}],
                "tasks": [],
            }

    class _FakeManagerNoHandler:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda channel_id: _FakeManagerNoHandler()
    )
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    assert [e["event"]["type"] for e in broadcast_events] == ["team.member.status_changed"]

    # Empty _runs on an existing handler likewise adds nothing.
    broadcast_events.clear()

    class _FakeManagerEmptyRuns:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_workflow_handler(session_id: str):
            return SimpleNamespace(get_run_states=lambda: {})

    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda channel_id: _FakeManagerEmptyRuns()
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    assert [e["event"]["type"] for e in broadcast_events] == ["team.member.status_changed"]


@pytest.mark.anyio
async def test_announce_team_roster_broadcasts_created_members_once(monkeypatch):
    """Active roster members are announced once while shutdown members stay hidden."""
    broadcast_events: list[dict] = []

    class _FakeMonitorHandler:
        @staticmethod
        async def get_member_list():
            return [
                {
                    "member_id": "analyst",
                    "name": "Analyst",
                    "status": "unstarted",
                    "execution_status": "idle",
                    "mode": "build_mode",
                    "role": "teammate",
                },
                {
                    "member_id": "reviewer",
                    "name": "Reviewer",
                    "status": "unstarted",
                    "execution_status": "idle",
                    "mode": "build_mode",
                    "role": "human_agent",
                },
                {
                    "member_id": "retired-member",
                    "name": "Retired member",
                    "status": MemberStatus.SHUTDOWN.value,
                    "execution_status": "idle",
                    "mode": "build_mode",
                    "role": "teammate",
                },
            ]

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    announced: set[str] = set()
    await team_helpers._announce_team_roster("web", "sess-roster", "demo-team", announced)

    assert [e["event"]["member_id"] for e in broadcast_events] == ["analyst", "reviewer"]
    assert all(e["event_type"] == "team.member" for e in broadcast_events)
    assert all(e["event"]["type"] == "team.member.registered" for e in broadcast_events)
    assert broadcast_events[0]["event"]["status"] == "unstarted"
    assert broadcast_events[0]["event"]["team_id"] == "demo-team"
    # ``mode`` follows the monitor's spawned-event convention: human avatars are
    # flagged as "human", everything else carries its role.
    assert broadcast_events[0]["event"]["mode"] == "teammate"
    assert broadcast_events[1]["event"]["mode"] == "human"
    assert announced == {"analyst", "reviewer"}

    # Second pass over the same roster adds nothing.
    broadcast_events.clear()
    await team_helpers._announce_team_roster("web", "sess-roster", "demo-team", announced)
    assert broadcast_events == []


@pytest.mark.anyio
@pytest.mark.parametrize("tool_name", ["spawn_teammate", "spawn_expert"])
async def test_consume_stream_with_query_announces_roster_after_member_tool(monkeypatch, tool_name):
    """A roster-mutating leader tool triggers a roster announcement."""
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="tool_result",
            payload={"tool_result": {"tool_name": tool_name, "result": "ok"}},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    class _FakeMonitorHandler:
        @staticmethod
        async def get_member_list():
            return [
                {
                    "member_id": "analyst",
                    "name": "Analyst",
                    "status": "unstarted",
                    "execution_status": "idle",
                    "mode": "build_mode",
                    "role": "teammate",
                },
            ]

        @staticmethod
        async def get_team_snapshot():
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-roster-tool",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    # The tool result still reaches clients, followed by the roster.
    tool_results = [e for e in broadcasted if e.get("event_type") == "chat.tool_result"]
    assert len(tool_results) == 1
    assert tool_results[0]["tool_name"] == tool_name
    member_events = [e for e in broadcasted if e.get("event_type") == "team.member"]
    assert len(member_events) == 1
    assert member_events[0]["event"]["type"] == "team.member.registered"
    assert member_events[0]["event"]["member_id"] == "analyst"
    assert member_events[0]["event"]["status"] == "unstarted"
    assert broadcasted.index(tool_results[0]) < broadcasted.index(member_events[0])


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_noop_when_no_monitor(monkeypatch):
    broadcast_events: list[dict] = []

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-no-monitor")
    assert broadcast_events == []


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_task_event_carries_title_content_and_flags(monkeypatch):
    """The ``team.task.status_snapshot`` event must carry title/content and, when
    the snapshot task dict carries truncation flags (added by
    ``get_team_snapshot`` in T2.1), pass them through via ``t.get(...)`` so they
    are present ONLY when the field was actually truncated (absent otherwise)."""
    broadcast_events: list[dict] = []

    long_title = "T" * 542  # > 512 → truncated
    short_content = "do the research"  # ≤ 512 → not truncated

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            # Mirror the shape produced by TeamMonitorHandler.get_team_snapshot
            # after T2.1: title truncated + flags, content plain (no flags).
            return {
                "team_id": "team-snap-trunc",
                "members": [],
                "tasks": [
                    {
                        "task_id": "task-trunc",
                        "team_name": "team-snap-trunc",
                        "title": "T" * 512 + "…(truncated, total 542 chars)",
                        "title_truncated": True,
                        "title_original_size": 542,
                        "content": short_content,
                        "status": "in_progress",
                        "assignee": "agent1",
                        "updated_at": None,
                    },
                    {
                        "task_id": "task-plain",
                        "team_name": "team-snap-trunc",
                        "title": "plain title",
                        "content": "plain content",
                        "status": "completed",
                        "assignee": None,
                        "updated_at": None,
                    },
                ],
            }

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )
    # _persist_team_history_event hits a real DB path; stub it to a no-op so
    # the test stays isolated (production call unchanged).
    monkeypatch.setattr(team_helpers, "_persist_team_history_event", lambda *args, **kwargs: None)

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snap-trunc")

    task_events = [e for e in broadcast_events if e.get("event_type") == "team.task"]
    assert len(task_events) == 2

    # Truncated task: title/content ride along, flags ride along (present).
    trunc_evt = task_events[0]["event"]
    assert trunc_evt["type"] == "team.task.status_snapshot"
    assert trunc_evt["task_id"] == "task-trunc"
    assert trunc_evt["title"] == "T" * 512 + "…(truncated, total 542 chars)"
    assert trunc_evt["content"] == short_content
    assert trunc_evt["title_truncated"] is True
    assert trunc_evt["title_original_size"] == 542
    # content was NOT truncated in the source dict, so the source has no
    # content_* flag keys. The broadcast uses ``t.get(...)`` (per spec) so
    # the event carries them as ``None`` (falsy) — the frontend treats them
    # as optional/truthy, so None is equivalent to "not truncated".
    assert trunc_evt["content_truncated"] is None
    assert trunc_evt["content_original_size"] is None
    # Non-body fields still present.
    assert trunc_evt["status"] == "in_progress"
    assert trunc_evt["assignee"] == "agent1"

    # Plain task: title/content ride along; flag keys present as None (t.get
    # on a source dict that omits them). Frontend reads truthiness → falsy.
    plain_evt = task_events[1]["event"]
    assert plain_evt["task_id"] == "task-plain"
    assert plain_evt["title"] == "plain title"
    assert plain_evt["content"] == "plain content"
    assert plain_evt["title_truncated"] is None
    assert plain_evt["title_original_size"] is None
    assert plain_evt["content_truncated"] is None
    assert plain_evt["content_original_size"] is None


# ---------------------------------------------------------------------------
# swarmflow workflow.updated -> web team.member / team.task conversion
# ---------------------------------------------------------------------------


def _wf_event(phases: list[dict], *, run_id: str = "run-1", name: str = "wf") -> dict:
    return {
        "event_type": "workflow.updated",
        "session_id": "sess-wf",
        "workflow": {"id": run_id, "name": name, "phases": phases},
    }


def test_workflow_updated_to_team_events_ignores_non_workflow_events():
    out = team_helpers._workflow_updated_to_team_events(
        {"event_type": "team.member", "event": {}}, "sess-wf", team_helpers._WorkflowMirrorDedup({}, {}, set())
    )
    assert out == []


def test_workflow_updated_to_team_events_planned_phase_creates_task():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "planning-1", "name": "planning", "status": "planned"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    assert len(out) == 1
    ev = out[0]
    assert ev["event_type"] == "team.task"
    assert ev["session_id"] == "sess-wf"
    assert ev["event"]["type"] == "team.task.created"
    assert ev["event"]["task_id"] == "run-1:planning-1"
    assert ev["event"]["title"] == "planning"
    assert ev["event"]["team_id"] == "wf"
    # Emission time rides on the inner event: the frontend dedups identical
    # payloads within 1.5s, so a legitimately repeated status must differ.
    assert isinstance(ev["event"]["timestamp"], int)


def test_workflow_updated_to_team_events_repeated_status_carries_distinct_timestamps(monkeypatch):
    """A phase status that repeats must not be dropped as a redelivery.

    The frontend's payload-identity dedup used to eat the second
    ``team.task.completed`` of a flapping card (identical payload), sticking
    the task on the preceding ``claimed``. Distinct emissions carry distinct
    timestamps so only true redeliveries collapse.
    """
    ticks = iter(range(1, 100))
    monkeypatch.setattr(team_helpers.time, "time", lambda: 1000.0 + next(ticks) * 0.001)
    seen_phase, seen_agent, spawned = {}, {}, set()
    out1 = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "ph-1", "name": "impl", "status": "completed"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    # Phase re-entered (status running) then completed again.
    out2 = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "ph-1", "name": "impl", "status": "running"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    out3 = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "ph-1", "name": "impl", "status": "completed"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    completed = [
        ev["event"] for ev in (out1 + out3)
        if ev["event"].get("type") == "team.task.completed"
    ]
    assert len(completed) == 2
    stamps = [ev["timestamp"] for ev in completed]
    assert stamps[0] != stamps[1]  # distinct payloads → distinct dedup keys
    assert out2[0]["event"]["type"] == "team.task.claimed"


def test_workflow_updated_to_team_events_paused_phase_freezes_task_then_resume_thaws():
    """A paused phase must freeze the board's visual progress, not reset it.

    The board eases in_progress tasks toward 85% on wall-clock alone, so a
    paused phase left untouched keeps creeping; mapping it to blocked (0%)
    made the bar snap to zero instead. Keep the task in_progress (same
    column, same start time) and carry progress_frozen so the easing clock
    stops; running after a pause thaws it.
    """
    seen_phase, seen_agent, spawned = {}, {}, set()
    team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "p1", "name": "p", "status": "running"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "p1", "name": "p", "status": "paused"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    assert [(e["event"]["type"], e["event"]["status"], e["event"]["progress_frozen"]) for e in out] == [
        ("team.task.paused", "in_progress", True),
    ]
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "p1", "name": "p", "status": "running"}]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    assert [(e["event"]["type"], e["event"]["status"], e["event"]["progress_frozen"]) for e in out] == [
        ("team.task.claimed", "in_progress", False),
    ]


def test_workflow_updated_to_team_events_running_agent_spawns_member_and_claims_task():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [
                        {"id": "researcher-1", "name": "researcher", "status": "running"}
                    ],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    types = [e["event"]["type"] for e in out]
    assert "team.task.claimed" in types
    assert "team.member.spawned" in types
    member = next(e for e in out if e["event"]["type"] == "team.member.spawned")
    assert member["event"]["member_id"] == "run-1:researcher-1"
    assert member["event"]["name"] == "researcher"
    # running agent should not also emit a status_changed
    assert "team.member.status_changed" not in types


def test_workflow_updated_to_team_events_spawned_member_carries_node_identity():
    """The roster mirror must resolve to the same avatar as the workflow tree:
    third-party nodes carry ``cli_agent``, human nodes carry the human role."""
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "impl-1",
                    "name": "impl",
                    "status": "running",
                    "agents": [
                        {"id": "a-codex", "name": "impl:codex", "status": "running",
                         "agent_type": "codex", "kind": "agent"},
                        {"id": "a-gate", "name": "gate", "status": "running",
                         "kind": "human", "node_type": "human"},
                        {"id": "a-native", "name": "impl:native", "status": "running",
                         "kind": "agent"},
                    ],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    spawned_events = {e["event"]["member_id"]: e["event"] for e in out if e["event"]["type"] == "team.member.spawned"}
    codex = spawned_events["run-1:a-codex"]
    assert codex["cli_agent"] == "codex"
    assert "role" not in codex
    gate = spawned_events["run-1:a-gate"]
    assert gate["role"] == "human_agent"
    # ``mode`` must stay absent: the frontend opens the "invite a human" card
    # on mode == "human", and a workflow human node is an inline question to
    # the session user, not an invitable roster member.
    assert "mode" not in gate
    assert "cli_agent" not in gate
    native = spawned_events["run-1:a-native"]
    assert "cli_agent" not in native and "role" not in native


def test_workflow_updated_to_team_events_dedups_repeated_running_delta():
    seen_phase, seen_agent, spawned = {}, {}, set()
    phases = [
        {
            "id": "planning-1",
            "name": "planning",
            "status": "running",
            "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
        }
    ]
    first = team_helpers._workflow_updated_to_team_events(
        _wf_event(phases), "sess-wf", team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned)
    )
    assert first  # first delta emits events
    # Same delta again (e.g. another agent_started re-includes the running phase)
    second = team_helpers._workflow_updated_to_team_events(
        _wf_event(phases), "sess-wf", team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned)
    )
    assert second == []  # no status change -> nothing re-emitted


def test_workflow_updated_to_team_events_agent_completed_changes_member_status():
    seen_phase, seen_agent, spawned = {}, {}, set()
    # First: agent running
    team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    # Then: agent completed, phase completed
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "completed",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "completed"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    types = [e["event"]["type"] for e in out]
    assert "team.task.completed" in types
    status_changed = next(e for e in out if e["event"]["type"] == "team.member.status_changed")
    assert status_changed["event"]["member_id"] == "run-1:researcher-1"
    assert status_changed["event"]["new_status"] == "idle"
    assert status_changed["event"]["old_status"] == "busy"
    # already spawned -> no second spawn
    assert "team.member.spawned" not in types


def test_workflow_updated_to_team_events_paused_agent_stays_busy_then_resume_keeps_busy():
    """A paused swarmflow agent stays busy (suspended, not idle) and resuming
    back to running does not emit a redundant status_changed (issue #7956).

    The pause state is conveyed by the task event (progress_frozen), not the
    member status: the member remains ``busy`` throughout because its work is
    suspended, not finished. Only a transition that changes the mapped member
    status (e.g. completed → idle) emits a status_changed.
    """
    seen_phase, seen_agent, spawned = {}, {}, set()
    # Phase running, agent running → spawn as busy, no status_changed
    out0 = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    spawned_event = next(e for e in out0 if e["event"]["type"] == "team.member.spawned")
    assert spawned_event["event"]["status"] == "busy"
    assert not any(e["event"]["type"] == "team.member.status_changed" for e in out0)

    # Phase paused, agent paused → no member status_changed (busy→busy),
    # only a task.paused event with progress_frozen=True.
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "paused",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "paused"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    member_events = [e for e in out if e["event_type"] == "team.member"]
    assert not any(
        e["event"]["type"] == "team.member.status_changed" for e in member_events
    ), "paused agent should not emit a member status_changed (stays busy)"
    task_events = [e for e in out if e["event_type"] == "team.task"]
    assert task_events, "paused phase should emit a team.task event"
    assert task_events[0]["event"]["type"] == "team.task.paused"
    assert task_events[0]["event"]["status"] == "in_progress"
    assert task_events[0]["event"]["progress_frozen"] is True

    # Phase running again, agent running → no member status_changed (busy→busy),
    # task thaws (progress_frozen=False).
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    assert not any(
        e["event"]["type"] == "team.member.status_changed" for e in out
    ), "resumed agent should not emit a member status_changed (stays busy)"
    resume_task_events = [e for e in out if e["event_type"] == "team.task"]
    assert resume_task_events, "resumed phase should emit a team.task event"
    assert resume_task_events[0]["event"]["type"] == "team.task.claimed"
    assert resume_task_events[0]["event"]["status"] == "in_progress"
    assert resume_task_events[0]["event"]["progress_frozen"] is False


def test_workflow_updated_to_team_events_failed_agent_maps_to_error():
    """A failed swarmflow agent maps to member status ``error`` so the roster
    shows a red dot, not ``idle`` (issue #7956 review)."""
    seen_phase, seen_agent, spawned = {}, {}, set()
    # Spawn as running first.
    team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "exec-1",
                    "name": "execution",
                    "status": "running",
                    "agents": [{"id": "coder-1", "name": "coder", "status": "running"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    # Agent fails → status_changed with new_status="error".
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "exec-1",
                    "name": "execution",
                    "status": "failed",
                    "agents": [{"id": "coder-1", "name": "coder", "status": "failed"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    status_changed = next(
        e for e in out if e["event"]["type"] == "team.member.status_changed"
    )
    assert status_changed["event"]["new_status"] == "error"
    assert status_changed["event"]["old_status"] == "busy"


def test_workflow_updated_to_team_events_first_sight_terminal_spawns_then_status():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "exec-1",
                    "name": "execution",
                    "status": "failed",
                    "agents": [{"id": "coder-1", "name": "coder", "status": "failed"}],
                }
            ]
        ),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned),
    )
    member_types = [e["event"]["type"] for e in out if e["event_type"] == "team.member"]
    assert member_types == ["team.member.spawned", "team.member.status_changed"]
    task = next(e for e in out if e["event_type"] == "team.task")
    assert task["event"]["type"] == "team.task.cancelled"


def test_persist_team_file_monitor_roots_replaces_stale_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """_persist_team_file_monitor_roots 应替换旧 root,而非累积合并。"""
    written: list[dict[str, Any]] = []
    write_kwargs: list[dict[str, Any]] = []

    def _fake_read_metadata(session_id: str, cache_bust: bool = False) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "team_file_monitor_roots": ["/old/stale/workspace"],
        }

    def _fake_enqueue_write(
        session_id: str, metadata: dict[str, Any], **kwargs: Any
    ) -> None:
        written.append(metadata)
        write_kwargs.append(kwargs)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._read_metadata",
        _fake_read_metadata,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        _fake_enqueue_write,
    )
    fake_home = Path("/team/home/unit-team")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.team_home",
        lambda name: fake_home,
    )
    # independent_member_workspace 内部调用 openjiuwen 的 get_openjiuwen_home(),
    # 无法被 team_home patch 覆盖,这里显式 patch 以保持测试路径稳定。
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.independent_member_workspace",
        lambda name: fake_home / f"{name}_workspace",
    )

    team_spec = SimpleNamespace(
        team_name="unit-team",
        workspace=SimpleNamespace(root_path="/team/home/unit-team/team-workspace"),
        agents={
            "worker": SimpleNamespace(
                workspace=SimpleNamespace(root_path="/team/home/unit-team/workspaces/worker_workspace"),
            ),
        },
    )
    team_helpers._persist_team_file_monitor_roots("sess-1", team_spec)

    assert len(written) == 1
    persisted_roots = written[0]["team_file_monitor_roots"]
    # 旧 root 应被清除
    assert "/old/stale/workspace" not in persisted_roots
    # 新 root 应包含 team-workspace 和 member workspace(路径经 resolve 归一化)
    home = fake_home.resolve()
    assert str(home / "team-workspace") in persisted_roots
    assert str(home / "workspaces") in persisted_roots
    # session_id 经 _safe_segment sanitize(此处 "sess-1" 无特殊字符,保持原样)
    assert str(home / "sessions" / "sess-1" / "worktrees") in persisted_roots
    assert str(home / "workspaces" / "worker_workspace") in persisted_roots
    # 漏洞4修复: independent_member_workspace 路径也应被收集
    assert str(home / "worker_workspace") in persisted_roots
    assert write_kwargs[0]["sync_write"] is True
    assert write_kwargs[0]["preserve_pin_fields"] is True


def test_persist_team_file_monitor_roots_noop_when_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """当 roots 未变化时不应触发写盘。"""
    written: list[dict[str, Any]] = []
    fake_home = Path("/team/home/unit-team")

    expected_roots = [
        str(fake_home.resolve() / "team-workspace"),
        str(fake_home.resolve() / "workspaces"),
        str(fake_home.resolve() / "sessions" / "sess-1" / "worktrees"),
        str(fake_home.resolve() / "workspaces" / "worker_workspace"),
        # 漏洞4修复: independent_member_workspace 路径
        str(fake_home.resolve() / "worker_workspace"),
    ]

    def _fake_read_metadata(session_id: str, cache_bust: bool = False) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "team_file_monitor_roots": list(expected_roots),
        }

    def _fake_enqueue_write(
        session_id: str, metadata: dict[str, Any], **kwargs: Any
    ) -> None:
        written.append(metadata)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._read_metadata",
        _fake_read_metadata,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        _fake_enqueue_write,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.team_home",
        lambda name: fake_home,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.independent_member_workspace",
        lambda name: fake_home / f"{name}_workspace",
    )

    team_spec = SimpleNamespace(
        team_name="unit-team",
        workspace=SimpleNamespace(root_path="/team/home/unit-team/team-workspace"),
        agents={
            "worker": SimpleNamespace(
                workspace=SimpleNamespace(root_path="/team/home/unit-team/workspaces/worker_workspace"),
            ),
        },
    )
    team_helpers._persist_team_file_monitor_roots("sess-1", team_spec)

    assert len(written) == 0


def test_get_background_task_controller_returns_controller() -> None:
    controller = team_helpers.get_background_task_controller("sess_bgctl_one")

    assert isinstance(controller, BackgroundTaskController)


def test_get_background_task_controller_is_idempotent() -> None:
    controller_a = team_helpers.get_background_task_controller("sess_bgctl_same")
    controller_b = team_helpers.get_background_task_controller("sess_bgctl_same")

    assert controller_a is controller_b


def test_get_background_task_controller_distinct_sessions_differ() -> None:
    controller_a = team_helpers.get_background_task_controller("sess_bgctl_x")
    controller_b = team_helpers.get_background_task_controller("sess_bgctl_y")

    assert controller_a is not controller_b


async def test_consume_stream_passes_session_scoped_background_task_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Runner streaming call forwards the session's BackgroundTaskController."""
    captured: dict[str, Any] = {}

    async def _fake_stream(**kwargs: Any):
        captured.update(kwargs)
        if False:  # pragma: no cover - make this an async generator
            yield None

    monkeypatch.setattr(
        team_helpers.Runner,
        "run_agent_team_streaming",
        _fake_stream,
    )
    monkeypatch.setattr(team_helpers, "_broadcast_event", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "_broadcast_team_state_snapshot", _noop_broadcast)

    session_id = "sess_bgctl_stream"
    await team_helpers._consume_stream_with_query(
        "web",
        session_id,
        SimpleNamespace(team_name="unit-team", enable_swarmflow=True),
        "hello",
        round_id=1,
    )

    assert isinstance(
        captured.get("background_task_controller"),
        BackgroundTaskController,
    )
    assert captured["background_task_controller"] is team_helpers.get_background_task_controller(
        session_id
    )


def test_persist_and_restore_session_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """session budget round-trips through session metadata (session_budget key)."""
    from jiuwenswarm.server.runtime.session import session_metadata

    store: dict[str, Any] = {"session_id": "sess-budget", "title": "t"}
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: dict(store),
    )
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        session_metadata,
        "_enqueue_write",
        lambda session_id, metadata, **kwargs: written.append((session_id, dict(metadata))),
    )

    snapshot = {"total": 500000, "spent": 280000, "remaining": 220000, "scope": "session", "exhausted": False}
    team_helpers.persist_session_budget("sess-budget", snapshot)

    assert written == [("sess-budget", {**store, "session_budget": snapshot})]
    # restore reads it back
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: {**store, "session_budget": snapshot},
    )
    assert team_helpers.restore_session_budget("sess-budget") == snapshot


def test_restore_session_budget_absent_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: {"session_id": "sess-budget"},
    )
    assert team_helpers.restore_session_budget("sess-budget") is None


def test_persist_and_restore_session_swarmflow_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """persist/restore session-level swarmflow config round-trips through metadata."""
    from jiuwenswarm.server.runtime.session import session_metadata

    store: dict[str, Any] = {"session_id": "sess-swarmflow-cfg", "title": "t"}
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: dict(store),
    )
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        session_metadata,
        "_enqueue_write",
        lambda session_id, metadata, **kwargs: written.append((session_id, dict(metadata))),
    )

    config = {"enable_swarmflow": True, "swarmflow_budget": 50000}
    team_helpers.persist_session_swarmflow_config("sess-swarmflow-cfg", config)

    assert written == [("sess-swarmflow-cfg", {**store, "session_swarmflow_config": config})]
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: {**store, "session_swarmflow_config": config},
    )
    assert team_helpers.restore_session_swarmflow_config("sess-swarmflow-cfg") == config


def test_persist_session_swarmflow_config_survives_agent_group_sync_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """First build of an AgentGroup session persists the swarmflow config and then, right
    after, the agent_group binding with ``cache_bust=True, sync_write=True``. That writer
    reads disk, so a config that only sits in the async write queue is clobbered and the
    swarmflow toggle vanishes on the next session switch."""
    from jiuwenswarm.server.runtime.session import session_metadata

    sessions_root = tmp_path / "sessions"
    for target in (
        "jiuwenswarm.server.runtime.session.session_metadata.get_agent_sessions_dir",
        "jiuwenswarm.common.paths.get_agent_sessions_dir",
    ):
        monkeypatch.setattr(target, lambda: sessions_root)
    # Freeze the async worker: the queued write must not race the test.
    monkeypatch.setattr(session_metadata, "_ensure_worker_started", lambda: None)
    session_id = "sess-swarmflow-race"
    session_metadata.init_session_metadata(session_id=session_id, channel_id="web", title="t", mode="team")

    config = {"enable_swarmflow": True, "swarmflow_budget": None, "swarmflow_worktree": None}
    team_helpers.persist_session_swarmflow_config(session_id, config)
    session_metadata.update_session_metadata(
        session_id=session_id,
        agent_group_name="designer",
        touch_last_message_at=False,
        cache_bust=True,
        sync_write=True,
    )

    on_disk = json.loads((sessions_root / session_id / "metadata.json").read_text(encoding="utf-8"))
    assert on_disk["agent_group_name"] == "designer"
    assert on_disk["session_swarmflow_config"] == config


def test_persist_workflow_runs_survives_turn_metadata_sync_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """``workflow_completed`` lands in the async queue; the end-of-turn metadata sync then
    reads disk (cache_bust) and replaces the whole file. If the checkpoint is still queued,
    the completed run is rolled back to its pre-terminal state (restores as 'running 19/19')."""
    from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState
    from jiuwenswarm.server.runtime.session import session_metadata

    sessions_root = tmp_path / "sessions"
    for target in (
        "jiuwenswarm.server.runtime.session.session_metadata.get_agent_sessions_dir",
        "jiuwenswarm.common.paths.get_agent_sessions_dir",
    ):
        monkeypatch.setattr(target, lambda: sessions_root)
    monkeypatch.setattr(session_metadata, "_ensure_worker_started", lambda: None)
    session_id = "sess-wf-persist-race"
    session_metadata.init_session_metadata(session_id=session_id, channel_id="web", title="t", mode="team")

    run = WorkflowRunState(id="wf_1", name="n", status="completed")
    team_helpers.persist_workflow_runs({"wf_1": run}, session_id, session_budget={"spent": 7})
    session_metadata.sync_session_request_metadata(
        session_id=session_id, channel_id="web", mode="team", model=None, last_user_message_at=1.0,
    )

    on_disk = json.loads((sessions_root / session_id / "metadata.json").read_text(encoding="utf-8"))
    assert on_disk["workflow_runs"]["wf_1"]["status"] == "completed"
    assert on_disk["session_budget"] == {"spent": 7}


def test_restore_session_swarmflow_config_absent_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: {"session_id": "sess-swarmflow-cfg"},
    )
    assert team_helpers.restore_session_swarmflow_config("sess-swarmflow-cfg") is None


def test_resolve_session_swarmflow_config_request_overrides_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """request params override config.yaml values."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _resolve_session_swarmflow_config,
    )

    params = {"enable_swarmflow": True, "swarmflow_budget": 50000}
    config_base = {
        "modes": {"team": {"jiuwen_team": {"enable_swarmflow": False, "swarmflow_budget": 200000}}}
    }
    # 无企业策略：门禁放行（allowed 默认 True），并发键不注入（spec 沿用 yaml 底座），
    # 生效值与用户意图一致（无门禁/封顶施加）。
    assert _resolve_session_swarmflow_config(params, config_base, session_id="s1") == {
        "enable_swarmflow": True,
        "swarmflow_user_enable": True,
        "swarmflow_budget": 50000,
        "swarmflow_user_budget": 50000,
        "swarmflow_budget_cap": None,
        "swarmflow_worktree": False,
        "swarmflow_allowed": True,
    }


def test_resolve_session_swarmflow_config_falls_back_to_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """without request params, config.yaml values are used."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _resolve_session_swarmflow_config,
    )

    params: dict[str, Any] = {}
    config_base = {
        "modes": {"team": {"jiuwen_team": {"enable_swarmflow": True, "swarmflow_budget": 200000}}}
    }
    assert _resolve_session_swarmflow_config(params, config_base, session_id="s1") == {
        "enable_swarmflow": True,
        "swarmflow_user_enable": True,
        "swarmflow_budget": 200000,
        "swarmflow_user_budget": 200000,
        "swarmflow_budget_cap": None,
        "swarmflow_worktree": False,
        "swarmflow_allowed": True,
    }


def test_resolve_session_swarmflow_config_falls_back_to_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """without request params, persisted metadata is used (config disabled)."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _resolve_session_swarmflow_config,
        persist_session_swarmflow_config,
    )
    from jiuwenswarm.server.runtime.session import session_metadata

    store: dict[str, Any] = {"session_id": "sess-resolve-meta"}
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: dict(store),
    )
    monkeypatch.setattr(
        session_metadata,
        "_enqueue_write",
        lambda session_id, metadata, **kwargs: written.append((session_id, dict(metadata))),
    )

    config = {"enable_swarmflow": True, "swarmflow_budget": 30000}
    persist_session_swarmflow_config("sess-resolve-meta", config)
    # restore reads the written metadata
    store = {"session_id": "sess-resolve-meta", "session_swarmflow_config": config}
    monkeypatch.setattr(
        session_metadata,
        "_read_metadata",
        lambda session_id, cache_bust=True: dict(store),
    )

    config_base = {"modes": {"team": {"jiuwen_team": {"enable_swarmflow": False}}}}
    assert _resolve_session_swarmflow_config({}, config_base, session_id="sess-resolve-meta") == {
        "enable_swarmflow": True,
        "swarmflow_user_enable": True,
        "swarmflow_budget": 30000,
        "swarmflow_user_budget": 30000,
        "swarmflow_budget_cap": None,
        "swarmflow_worktree": False,
        "swarmflow_allowed": True,
    }


def test_resolve_session_swarmflow_config_worktree_follows_project_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worktree follows the project directory: selected → True, absent → False."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _resolve_session_swarmflow_config,
    )

    params = {"enable_swarmflow": True}
    config_base = {"modes": {"team": {"jiuwen_team": {"enable_swarmflow": False}}}}

    result = _resolve_session_swarmflow_config(
        params, config_base, session_id="s1", project_dir="/repo/project-a",
    )
    assert result["swarmflow_worktree"] is True

    result = _resolve_session_swarmflow_config(
        params, config_base, session_id="s1", project_dir=None,
    )
    assert result["swarmflow_worktree"] is False

    result = _resolve_session_swarmflow_config(
        params, config_base, session_id="s1", project_dir="   ",
    )
    assert result["swarmflow_worktree"] is False


def test_resolve_session_swarmflow_config_worktree_ignores_persisted_and_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stale persisted/param worktree values are ignored — only project_dir decides."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _resolve_session_swarmflow_config,
    )

    monkeypatch.setattr(
        team_helpers,
        "restore_session_swarmflow_config",
        lambda session_id: {"enable_swarmflow": True, "swarmflow_worktree": True},
    )

    params = {"enable_swarmflow": True, "swarmflow_worktree": True}
    config_base = {"modes": {"team": {"jiuwen_team": {"enable_swarmflow": False}}}}
    result = _resolve_session_swarmflow_config(params, config_base, session_id="s1")
    assert result["swarmflow_worktree"] is False


def _wf_run_with_agents(*agent_statuses: str) -> WorkflowRunState:
    """Build a running single-phase run whose agents carry the given statuses."""
    return WorkflowRunState(
        status="running",
        phases=[
            WorkflowPhaseState(
                id="phase-1",
                name="Phase 1",
                agents=[
                    WorkflowAgentState(id=f"agent-{i}", name=f"agent-{i}", status=status)
                    for i, status in enumerate(agent_statuses)
                ],
            )
        ],
    )


def test_run_lamp_active_terminal_run_does_not_hold_lamp() -> None:
    run = WorkflowRunState(status="completed", phases=[_wf_run_with_agents("running").phases[0]])

    assert team_helpers._run_lamp_active(run) is False


def test_run_lamp_active_paused_run_does_not_hold_lamp() -> None:
    run = WorkflowRunState(status="paused", phases=[_wf_run_with_agents("running").phases[0]])

    assert team_helpers._run_lamp_active(run) is False


def test_run_lamp_active_running_agent_holds_lamp() -> None:
    run = _wf_run_with_agents("completed", "running")

    assert team_helpers._run_lamp_active(run) is True


def test_run_lamp_active_waiting_for_human_holds_lamp() -> None:
    run = _wf_run_with_agents("waiting_for_human")

    assert team_helpers._run_lamp_active(run) is True


def test_run_lamp_active_all_completed_agents_do_not_hold_lamp() -> None:
    run = _wf_run_with_agents("completed", "failed")

    assert team_helpers._run_lamp_active(run) is False


# ---------------------------------------------------------------------------
# _normalize_recovered_runs — park disk-restored zombies on cold start
# ---------------------------------------------------------------------------

def test_normalize_recovered_runs_parks_running_and_marks_recovered(monkeypatch):
    """A crash-left running run is parked to paused and marked recovered.

    A restored running run has no live controller (registries are empty after a
    restart), so parking it keeps the idle lamp honest while recovered=True
    greys its control buttons until the leader relaunches it.
    """
    persist_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        team_helpers,
        "persist_workflow_runs",
        lambda runs, session_id, **kwargs: persist_calls.append((session_id, runs)),
    )

    runs = {
        "running": WorkflowRunState(status="running"),
        "paused": WorkflowRunState(status="paused"),
        "done": WorkflowRunState(status="completed"),
    }
    result = team_helpers._normalize_recovered_runs(runs, session_id="sess-cold")

    assert result is runs
    # crash zombie: running -> paused (non-terminal, resumable via relaunch) + recovered
    assert runs["running"].status == "paused"
    assert runs["running"].recovered is True
    # already parked: status untouched, recovered marker added
    assert runs["paused"].status == "paused"
    assert runs["paused"].recovered is True
    # terminal run: neither parked nor marked — it truly finished
    assert runs["done"].status == "completed"
    assert runs["done"].recovered is False
    # a change was persisted exactly once
    assert persist_calls == [("sess-cold", runs)]


def test_normalize_recovered_runs_only_terminal_no_persist(monkeypatch):
    """All-terminal runs need no normalization — nothing written to disk."""
    persist_calls: list = []
    monkeypatch.setattr(
        team_helpers,
        "persist_workflow_runs",
        lambda *args, **kwargs: persist_calls.append(args),
    )

    runs = {
        "done": WorkflowRunState(status="completed"),
        "failed": WorkflowRunState(status="failed"),
    }
    team_helpers._normalize_recovered_runs(runs, session_id="sess-noop")
    assert runs["done"].recovered is False
    assert runs["failed"].recovered is False
    assert persist_calls == []


def test_normalize_recovered_runs_empty_and_none_returned_unchanged(monkeypatch):
    """Empty dict / None have nothing to normalize — returned as-is, no persist."""
    persist_calls: list = []
    monkeypatch.setattr(
        team_helpers,
        "persist_workflow_runs",
        lambda *args, **kwargs: persist_calls.append(args),
    )

    assert team_helpers._normalize_recovered_runs({}, "sess-empty") == {}
    assert team_helpers._normalize_recovered_runs(None, "sess-empty") is None
    assert persist_calls == []


def test_normalize_recovered_runs_parks_running_phase_with_run(monkeypatch):
    """Parking a zombie run must carry its live phase, not just the run status.

    The engine's persistent-team park unwinds the run without a
    WORKFLOW_PAUSED event, so the disk snapshot legitimately holds
    phase=running under run=running; a normalize that parks only the
    run-level status strands that phase spinning under a paused run card
    (the mixed run=paused / phase=running / agent=terminal state).
    """
    persist_calls: list = []
    monkeypatch.setattr(
        team_helpers,
        "persist_workflow_runs",
        lambda runs, session_id, **kwargs: persist_calls.append((session_id, runs)),
    )

    run = WorkflowRunState(
        id="wf_zombie", status="running",
        phases=[WorkflowPhaseState(
            id="p1", name="prep", status="running",
            agents=[WorkflowAgentState(id="k1", name="prep", status="running")],
        )],
    )
    team_helpers._normalize_recovered_runs({"wf_zombie": run}, session_id="sess-mixed")

    assert run.status == "paused"
    assert run.recovered is True
    assert run.phases[0].status == "paused"
    assert run.phases[0].agents[0].status == "paused"
    assert persist_calls == [("sess-mixed", {"wf_zombie": run})]


def test_normalize_recovered_runs_heals_legacy_run_level_park(monkeypatch):
    """A restored snapshot parked at run level only gets its phase healed.

    A legacy snapshot parks the run card without flipping its phases; the
    re-scan in pause_if_running heals the stray phase on the next restore.
    """
    persist_calls: list = []
    monkeypatch.setattr(
        team_helpers,
        "persist_workflow_runs",
        lambda runs, session_id, **kwargs: persist_calls.append((session_id, runs)),
    )

    run = WorkflowRunState(
        id="wf_legacy", status="paused", recovered=True,
        phases=[WorkflowPhaseState(id="p1", name="prep", status="running")],
    )
    team_helpers._normalize_recovered_runs({"wf_legacy": run}, session_id="sess-legacy")

    assert run.status == "paused"
    assert run.phases[0].status == "paused"
    assert persist_calls == [("sess-legacy", {"wf_legacy": run})]


# ---------------------------------------------------------------------------
# _inject_swarmflow_context — resume-advisory text prefix
# ---------------------------------------------------------------------------

def _advisory_turn(text: object, language: str = "zh") -> Any:
    """Build a minimal UserTurn so _inject_swarmflow_context has a .text/.with_text."""
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

    return UserTurn(text=text, channel="web", language=language, files={})


class _Tickets:
    """Fake controller: which run_ids still hold a pause ticket in-process."""

    def __init__(self, *run_ids: str) -> None:
        self._ids = set(run_ids)

    def is_paused(self, run_id: str | None = None) -> bool:
        return bool(self._ids) if run_id is None else run_id in self._ids


def test_inject_swarmflow_context_cold_start_lists_non_terminal_runs() -> None:
    turn = _advisory_turn("继续生成财务报表")
    runs = {
        "run-running": WorkflowRunState(
            id="run-running", status="running", script_path="/abs/wf.py"
        ),
        "run-done": WorkflowRunState(id="run-done", status="completed"),
    }

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=True, controller=_Tickets(),
    )

    assert isinstance(injected, team_helpers.UserTurn)
    assert injected is not turn
    assert isinstance(injected.text, str)
    assert injected.text.startswith("[swarmflow-advisory]")
    assert "[/swarmflow-advisory]" in injected.text
    assert "已暂停状态" in injected.text
    assert "run-running" in injected.text
    assert "/abs/wf.py" in injected.text
    assert 'swarmflow(resume_id="run-running", script_path="/abs/wf.py")' in injected.text
    assert "run-done" not in injected.text
    assert injected.text.endswith("\n\n继续生成财务报表")
    # frozen turn untouched: original text preserved on the source object
    assert turn.text == "继续生成财务报表"


def test_inject_swarmflow_context_followup_lists_only_paused_runs() -> None:
    turn = _advisory_turn("hi")
    runs = {
        "run-paused": WorkflowRunState(
            id="run-paused", status="paused", script_path="/abs/w2.py"
        ),
        "run-running": WorkflowRunState(id="run-running", status="running"),
        "run-done": WorkflowRunState(id="run-done", status="completed"),
    }

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("run-paused"),
    )

    assert isinstance(injected.text, str)
    assert "run-paused" in injected.text
    assert "/abs/w2.py" in injected.text
    assert "run-running" not in injected.text
    assert "run-done" not in injected.text
    # In-round the controller still holds the ticket: the leader must use the
    # control plane, not the launch plane (which would start a brand-new run).
    assert 'swarmflow(resume_id="run-paused", action="resume")' in injected.text
    assert "script_path=" not in injected.text


def test_inject_swarmflow_context_no_eligible_runs_returns_same_turn() -> None:
    turn = _advisory_turn("hi")
    all_terminal = {
        "a": WorkflowRunState(id="a", status="completed"),
        "b": WorkflowRunState(id="b", status="stopped"),
    }

    ctl = _Tickets()
    assert team_helpers._inject_swarmflow_context(turn, all_terminal, cold_start=True, controller=ctl) is turn
    assert team_helpers._inject_swarmflow_context(turn, {}, cold_start=True, controller=ctl) is turn
    assert team_helpers._inject_swarmflow_context(turn, {}, cold_start=False, controller=ctl) is turn


def test_inject_swarmflow_context_non_string_text_returns_same_turn() -> None:
    turn = _advisory_turn({"type": "a2ui_event"})
    runs = {
        "run-paused": WorkflowRunState(
            id="run-paused", status="paused", script_path="/abs/wf.py"
        )
    }

    assert team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("run-paused"),
    ) is turn


def test_inject_swarmflow_context_cold_start_run_without_script_path_has_no_resume_line() -> None:
    """Cold start needs the launch plane, which needs script_path; without it only the listing remains."""
    turn = _advisory_turn("hi")
    runs = {"legacy": WorkflowRunState(id="legacy-run", status="paused", script="wf.legacy")}

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=True, controller=_Tickets(),
    )

    assert isinstance(injected.text, str)
    assert "legacy-run" in injected.text
    assert "wf.legacy" in injected.text
    # the handling rules mention 恢复调用 in prose, so anchor on the per-run
    # resume-call line (indented, colon + tool signature)
    assert "恢复调用: swarmflow(" not in injected.text


def test_inject_swarmflow_context_followup_resume_needs_no_script_path() -> None:
    """In-round the ticket carries the inputs, so the control plane works without script_path."""
    turn = _advisory_turn("hi")
    runs = {"legacy": WorkflowRunState(id="legacy-run", status="paused", script="wf.legacy")}

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("legacy-run"),
    )

    assert 'swarmflow(resume_id="legacy-run", action="resume")' in injected.text


def test_inject_swarmflow_context_first_request_after_pause_uses_ticket_plane() -> None:
    """A team pause pops the workflow handler, so the next chat.send is a
    'first request' — but the controller still holds the pause ticket in this
    process. The template must follow the ticket (action="resume"), not the
    request shape: the launch plane would start a brand-new run here.
    """
    turn = _advisory_turn("继续那个工作流")
    runs = {"r": WorkflowRunState(id="r", status="paused", script_path="/abs/wf.py")}

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=True, controller=_Tickets("r"),
    )

    assert 'swarmflow(resume_id="r", action="resume")' in injected.text
    assert "script_path=" not in injected.text


def test_advisory_run_lines_carry_executor_for_member_runs_only() -> None:
    """Member-hosted runs name their executor on the listing line (the leader
    must know whose work it is resuming); runs without team context stay
    unannotated — same contract as the frontend badge (no badge without
    executor)."""
    turn = _advisory_turn("继续")
    runs = {
        "r-mate": WorkflowRunState(
            id="r-mate", status="paused", script_path="/abs/a.py", executor="alice"
        ),
        "r-lead": WorkflowRunState(id="r-lead", status="paused", script_path="/abs/b.py"),
    }

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("r-mate", "r-lead"),
    )
    text = injected.text

    assert isinstance(text, str)
    assert "- run_id: r-mate  脚本: /abs/a.py  最近执行者: alice\n" in text
    assert "- run_id: r-lead  脚本: /abs/b.py\n" in text
    # exactly one executor annotation: the unannotated run carries none
    assert text.count("最近执行者:") == 1


def test_advisory_rules_hand_off_teammate_run_to_online_member() -> None:
    """A paused run whose executor is a member must be handed back to that
    member: the leader forwards run_id + resume call via send_message instead
    of resuming itself (whoever executes the resume receives the narration
    and the completion). No per-run outcome note anymore — the branch lives
    in the handling rules once, not per run."""
    turn = _advisory_turn("继续")
    runs = {
        "r-mate": WorkflowRunState(
            id="r-mate", status="paused", script_path="/abs/a.py", executor="alice"
        ),
        "r-lead": WorkflowRunState(id="r-lead", status="paused", script_path="/abs/b.py"),
    }

    for cold_start in (True, False):
        injected = team_helpers._inject_swarmflow_context(
            turn, runs, cold_start=cold_start, controller=_Tickets("r-mate", "r-lead"),
        )
        text = injected.text

        assert isinstance(text, str)
        # the hand-off branch: forward to the executor, do not resume yourself
        assert "最近执行者是当前在线的团队成员" in text
        assert "不要自己调用 swarmflow" in text
        assert "send_message" in text
        assert "由它自己恢复" in text
        # the direct branch stays for leader-hosted / departed-executor runs
        assert "最近执行者是你自己，或该成员已不在团队" in text
        assert "直接执行该 run 的恢复调用" in text
        # the per-run resume call is what the leader forwards to the member
        assert 'swarmflow(resume_id="r-mate", action="resume")' in text
        # the old per-run outcome notes are gone
        assert "恢复后:" not in text


def test_advisory_rules_every_branch_resumes_or_hands_off() -> None:
    """Both planes of a teammate run keep a forwardable resume call, so the
    hand-off message always has concrete parameters to carry."""
    turn = _advisory_turn("继续")
    ticket_run = WorkflowRunState(
        id="r-ticket", status="paused", script_path="/abs/a.py", executor="alice"
    )
    launch_run = WorkflowRunState(
        id="r-launch", status="paused", script_path="/abs/b.py", executor="bob"
    )

    injected = team_helpers._inject_swarmflow_context(
        turn, {"r-ticket": ticket_run, "r-launch": launch_run},
        cold_start=True, controller=_Tickets("r-ticket"),
    )
    text = injected.text

    assert isinstance(text, str)
    assert 'swarmflow(resume_id="r-ticket", action="resume")' in text
    assert 'swarmflow(resume_id="r-launch", script_path="/abs/b.py")' in text


def test_advisory_runs_falls_back_to_snapshot_when_handler_is_gone(monkeypatch) -> None:
    """After a team pause the handler is popped; the persisted snapshot is the
    only ledger left and must still feed the advisory (else the leader gets a
    bare query and guesses).
    """
    snapshot = {"r": WorkflowRunState(id="r", status="paused")}
    monkeypatch.setattr(team_helpers, "restore_workflow_runs", lambda sid: snapshot)
    tm = SimpleNamespace(get_workflow_handler=lambda sid: None)
    assert team_helpers._advisory_runs(tm, "sess") is snapshot

    live = {"live": WorkflowRunState(id="live", status="running")}
    tm = SimpleNamespace(get_workflow_handler=lambda sid: SimpleNamespace(get_run_states=lambda: live))
    assert team_helpers._advisory_runs(tm, "sess") == live


def test_inject_swarmflow_context_follows_english_turn_language() -> None:
    """英文回合必须拿到英文 advisory；标记本身保持原样（历史过滤依赖它）。"""
    turn = _advisory_turn("please resume it", language="en")
    runs = {
        "r1": WorkflowRunState(
            id="r1", status="paused", script_path="/abs/a.py", executor="alice"
        ),
    }

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("r1"),
    )
    text = injected.text

    assert isinstance(text, str)
    # 锚点不翻译
    assert text.startswith("[swarmflow-advisory]")
    assert text.endswith("[/swarmflow-advisory]\n\nplease resume it")
    # 人读部分全英文
    assert "workflow(s) are paused:" in text
    assert "script: /abs/a.py" in text
    assert "last executor: alice" in text
    assert "Handling rules:" in text
    assert "Resume all / Stop all / Not now" in text
    assert "send_message" in text
    # 工具调用参数必须保持可执行原样
    assert 'swarmflow(resume_id="r1", action="resume")' in text
    assert 'swarmflow(resume_id="r1", action="stop")' in text
    # 不得混入中文
    assert "已暂停" not in text
    assert "处理规则" not in text
    assert "最近执行者" not in text


def test_inject_swarmflow_context_zh_default_unchanged() -> None:
    """未指定语言时保持中文（既有行为）。"""
    turn = _advisory_turn("继续")
    runs = {"r1": WorkflowRunState(id="r1", status="paused", script_path="/abs/a.py")}

    injected = team_helpers._inject_swarmflow_context(
        turn, runs, cold_start=False, controller=_Tickets("r1"),
    )
    text = injected.text

    assert isinstance(text, str)
    assert "当前有 1 个 swarmflow 工作流处于已暂停状态：" in text
    assert "处理规则：" in text
    assert "workflow(s) are paused:" not in text


# ---------------------------------------------------------------------------
# advisory: act on explicit requests, otherwise ask
# ---------------------------------------------------------------------------


def test_inject_swarmflow_context_explicit_request_acts_else_asks() -> None:
    """The tree-view buttons are greyed while the team sleeps, so the leader is
    the only control path. The advisory must (a) let an explicit user request
    (resume/stop a named run or all runs) act directly, while a bare「继续」
    is NOT explicit and still goes through the popup, and (b) route the
    decision through one ask_user question (全部恢复 / 全部停止 / 暂不处理)."""
    turn = _advisory_turn("hi")
    runs = {
        "r1": WorkflowRunState(id="r1", status="paused", script_path="/abs/a.py"),
        "r2": WorkflowRunState(id="r2", status="paused", script_path="/abs/b.py"),
    }

    for cold_start in (True, False):
        injected = team_helpers._inject_swarmflow_context(
            turn, runs, cold_start=cold_start, controller=_Tickets("r1"),
        )
        text = injected.text
        assert isinstance(text, str)
        # (a) explicit request → act, no question; a bare「继续」is not explicit
        assert "明确要求" in text and "直接执行" in text
        assert "「继续」这类泛泛表述不算明确要求" in text
        # (b) otherwise one ask_user question, three options
        assert "ask_user" in text
        assert "已暂停的工作流如何处理" in text
        for opt in ("全部恢复", "全部停止", "暂不处理"):
            assert opt in text
        assert "逐个选择" not in text
        assert "不要自行恢复" in text
        # every listed run carries a stop call so "停止" is actionable
        assert 'swarmflow(resume_id="r1", action="stop")' in text
        assert 'swarmflow(resume_id="r2", action="stop")' in text


def test_team_tool_result_truncation_covers_rendered_result():
    limit = team_helpers._TEAM_TOOL_RESULT_TEXT_LIMIT
    event = {
        "event_type": "chat.tool_result",
        "result": "r" * 10,
        "rendered_result": "x" * (limit + 5),
    }

    trimmed = team_helpers._truncate_team_tool_result_event(event)

    assert trimmed["rendered_result"] == "x" * limit
    assert trimmed["result"] == "r" * 10
    assert trimmed["truncated"] is True


# ---------------------------------------------------------------------------
# swarmflow activity mirror — agent_activity deltas -> chat.tool_call/result frames
# ---------------------------------------------------------------------------


def _activity_agent(
    activity: list[dict],
    *,
    agent_id: str = "coder-1",
    status: str = "running",
) -> dict:
    return {
        "id": agent_id, "name": agent_id, "status": status,
        "activity": activity,
    }


def _activity_event(agents: list[dict]) -> dict:
    return _wf_event([{"id": "impl-1", "name": "impl", "status": "running", "agents": agents}])


def test_workflow_updated_to_team_events_activity_emits_tool_frames():
    """Activity rows mirror as chat.tool_call / chat.tool_result frames.

    A tool_call row emits a chat.tool_call frame; a paired ``tool_result_preview``
    emits a matching chat.tool_result frame with the same tool_call_id so the
    frontend's existing call/result pairing links them. An orphan result row
    emits a lone chat.tool_result frame. Every frame carries role=teammate +
    member_name so the frontend gates it into the hidden-teammate execution-event
    chain (the same gate real teammate frames use). The worker is also spawned
    on first sight.
    """
    seen_phase, seen_agent, spawned = {}, {}, set()
    seen_activity: dict[str, set[str]] = {}
    out = team_helpers._workflow_updated_to_team_events(
        _activity_event([
            _activity_agent([
                {"timestamp": "ts", "type": "tool_call", "content": "ls",
                 "tool_name": "bash", "tool_call_id": "t1"},
                {"timestamp": "ts", "type": "tool_call", "content": "ls",
                 "tool_name": "bash", "tool_call_id": "t2",
                 "tool_result_preview": "file1 file2"},
                {"timestamp": "ts", "type": "tool_result", "content": "orphan",
                 "tool_name": "bash", "tool_call_id": "t3"},
            ]),
        ]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )

    spawned_events = [
        e for e in out
        if e["event_type"] == "team.member" and e["event"]["type"] == "team.member.spawned"
    ]
    assert len(spawned_events) == 1
    assert spawned_events[0]["event"]["member_id"] == "run-1:coder-1"

    calls = [e for e in out if e["event_type"] == "chat.tool_call"]
    results = [e for e in out if e["event_type"] == "chat.tool_result"]
    assert len(calls) == 2
    assert len(results) == 2
    frames = calls + results
    # every frame is a broadcast-frame sibling of the team.member envelopes, gated
    # into the hidden-teammate chain by role + member_name
    assert all(f["session_id"] == "sess-wf" for f in frames)
    assert all(f["role"] == "teammate" for f in frames)
    assert all(f["member_name"] == "run-1:coder-1" for f in frames)

    by_call: dict[str, list[dict]] = {}
    for frame in frames:
        by_call.setdefault(
            frame.get("tool_call_id")
            or (frame.get("tool_call") or {}).get("id"),
            [],
        ).append(frame)
    assert by_call["t1"][0]["event_type"] == "chat.tool_call"
    assert by_call["t1"][0]["tool_call"]["name"] == "bash"
    assert by_call["t1"][0]["tool_call"]["description"] == "ls"
    assert by_call["t1"][0]["tool_call"]["id"] == "t1"
    assert len(by_call["t1"]) == 1
    # the paired preview rides a chat.tool_result frame with the same tool_call_id
    assert [f["event_type"] for f in by_call["t2"]] == ["chat.tool_call", "chat.tool_result"]
    assert by_call["t2"][0]["tool_call"]["description"] == "ls"
    assert by_call["t2"][1]["tool_call_id"] == "t2"
    assert by_call["t2"][1]["result"] == "file1 file2"
    assert by_call["t2"][1]["tool_name"] == "bash"
    # the orphan result is its own chat.tool_result frame
    assert by_call["t3"][0]["event_type"] == "chat.tool_result"
    assert by_call["t3"][0]["result"] == "orphan"
    assert by_call["t3"][0]["tool_call_id"] == "t3"
    assert len(by_call["t3"]) == 1


def test_workflow_updated_to_team_events_activity_dedup_across_deltas():
    """Repeated deltas re-include the full node — only NEW activity mirrors."""
    seen_phase, seen_agent, spawned = {}, {}, set()
    seen_activity: dict[str, set[str]] = {}
    t1 = {"timestamp": "ts", "type": "tool_call", "content": "ls",
          "tool_name": "bash", "tool_call_id": "t1"}
    t2 = {"timestamp": "ts", "type": "tool_call", "content": "cat",
          "tool_name": "bash", "tool_call_id": "t2",
          "tool_result_preview": "text"}

    first = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([t1])]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )
    assert len([e for e in first if e["event_type"] == "chat.tool_call"]) == 1

    # Same delta re-broadcast (activity buffered then flushed) — no duplicates.
    again = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([t1])]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )
    assert [e["event_type"] for e in again if e["event_type"] != "team.member"] == []

    # A later delta carries t1 (already seen) + t2 (new) — only t2 mirrors.
    third = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([t1, t2])]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )
    t2_frames = [
        e for e in third if e["event_type"] in {"chat.tool_call", "chat.tool_result"}
        and ((e.get("tool_call") or {}).get("id") == "t2" or e.get("tool_call_id") == "t2")
    ]
    assert [f["event_type"] for f in t2_frames] == ["chat.tool_call", "chat.tool_result"]


def test_workflow_updated_to_team_events_late_preview_emits_tool_result():
    """A result paired after its call row was mirrored (the call outlived the
    activity batch window) still produces exactly one chat.tool_result frame."""
    dedup = team_helpers._WorkflowMirrorDedup()
    call = {"timestamp": "ts", "type": "tool_call", "content": "ls",
            "tool_name": "bash", "tool_call_id": "t1"}
    paired = {**call, "tool_result_preview": "file1 file2"}

    first = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([call])]), "sess-wf", dedup,
    )
    assert [e["event_type"] for e in first if e["event_type"].startswith("chat.")] == ["chat.tool_call"]

    second = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([paired])]), "sess-wf", dedup,
    )
    results = [e for e in second if e["event_type"].startswith("chat.")]
    assert [e["event_type"] for e in results] == ["chat.tool_result"]
    assert results[0]["tool_call_id"] == "t1"
    assert results[0]["tool_name"] == "bash"
    assert results[0]["result"] == "file1 file2"

    third = team_helpers._workflow_updated_to_team_events(
        _activity_event([_activity_agent([paired])]), "sess-wf", dedup,
    )
    assert [e for e in third if e["event_type"].startswith("chat.")] == []


def test_workflow_updated_to_team_events_non_activity_delta_unchanged():
    """A status delta without activity mirrors no tool frames."""
    seen_phase, seen_agent, spawned = {}, {}, set()
    seen_activity: dict[str, set[str]] = {}
    team_helpers._workflow_updated_to_team_events(
        _wf_event([
            {"id": "impl-1", "name": "impl", "status": "running",
             "agents": [{"id": "coder-1", "name": "coder", "status": "running"}]},
        ]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event([
            {"id": "impl-1", "name": "impl", "status": "completed",
             "agents": [{"id": "coder-1", "name": "coder", "status": "completed"}]},
        ]),
        "sess-wf",
        team_helpers._WorkflowMirrorDedup(seen_phase, seen_agent, spawned, seen_activity),
    )
    assert [e["event"]["type"] for e in out] == ["team.task.completed", "team.member.status_changed"]
    assert not [e for e in out if e["event_type"] in {"chat.tool_call", "chat.tool_result"}]


def test_wf_spawned_member_event_carries_expert_identity():
    """An expert node mirrors under its script label like any worker, carrying the expert identity alongside."""
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _wf_spawned_member_event

    expert = _wf_spawned_member_event(
        "run-1", "team-1",
        {"id": "a1", "name": "clip_3", "agent_template": "clip", "display_name": "视频镜头师"},
        status="busy",
    )
    assert expert["name"] == "clip_3"
    assert expert["agent_template"] == "clip" and expert["display_name"] == "视频镜头师"
    assert "cli_agent" not in expert and "role" not in expert

    plain = _wf_spawned_member_event("run-1", "team-1", {"id": "a2", "name": "free"}, status="busy")
    assert plain["name"] == "free"
    assert "agent_template" not in plain and "display_name" not in plain


@pytest.mark.asyncio
@pytest.mark.parametrize("request_scoped", [False, True])
async def test_cold_start_preserves_request_waiter_with_attached_page(monkeypatch, request_scoped):
    """A page subscription must not consume a bounded task's result ownership."""
    import jiuwenswarm.agents.harness.team.team_manager as manager_module

    manager = SimpleNamespace(
        prepare_runtime_activation=AsyncMock(),
        has_interactive_waiter=Mock(return_value=True),
    )
    add_waiter = Mock()
    running = []

    async def consume(*args, **kwargs):
        return None

    monkeypatch.setattr(manager_module, "sync_team_observability", lambda: None)
    monkeypatch.setattr(team_helpers, "_add_team_waiter", add_waiter)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", consume)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda sid: 1)
    monkeypatch.setattr(team_helpers, "_register_team_stream_task",
                        lambda manager, sid, task, **kwargs: running.append(task))
    queue = await team_helpers._start_team_stream_round(
        channel_id="video_tool", session_id="design-cold", request_id="voice-round",
        team_manager=manager, team_name="design", team_spec={}, query="edit image",
        request_scoped_waiter=request_scoped,
    )
    await asyncio.gather(*running)
    assert (queue is not None) is request_scoped
    assert add_waiter.call_count == int(request_scoped)
    if request_scoped:
        assert add_waiter.call_args.args[2:4] == ("voice-round", queue)


def test_group_input_restores_persisted_type_without_per_message_type(monkeypatch):
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *args, **kwargs: {"type": "group_chat"})
    request = SimpleNamespace(
        request_id="request", session_id="saved-group",
        params={"query": "Hello", "mentions": ["advisor"]},
    )
    payload = team_helpers._group_chat_input(request, "Hello")
    assert payload["type"] == "group_chat" and payload["mentions"] == ["advisor"]
    request.params["type"] = "chat"
    with pytest.raises(ValueError, match="requires group_chat"):
        team_helpers._group_chat_input(request, "Hello")


@pytest.mark.anyio
@pytest.mark.parametrize("attempt_limit", [False, True])
async def test_leader_goal_blocked_ends_request_without_ending_resident_stream(
    monkeypatch: pytest.MonkeyPatch,
    attempt_limit: bool,
) -> None:
    broadcasted: list[dict] = []
    terminal = asyncio.Event()
    keep_open = asyncio.Event()
    goal = {
        "goal_id": "leader-goal",
        "status": "blocked",
        "attempt_count": 2,
        "effective_max_attempts": 2,
        "last_stop_reason": "attempt_limit_exhausted",
    }
    reason = "team.goal.attempt_limit_exhausted" if attempt_limit else "team.goal.blocked"
    active = {**goal, "status": "active", "attempt_count": 1, "last_stop_reason": None}
    extended = {**active, "attempt_count": 2, "effective_max_attempts": 4}
    completed = {**extended, "status": "completed", "attempt_count": 4}

    async def stream(
        *, agent_team: Any, inputs: dict, session: Any, envs: dict,
        stream_logger: Any, background_task_controller: Any,
    ):
        if attempt_limit:
            yield SimpleNamespace(type="message", role=TeamRole.LEADER, payload={
                "event_type": "goal.updated", "goal": active,
            })
            yield SimpleNamespace(type="message", role=TeamRole.LEADER, payload={"event_type": "team.idle"})
            yield SimpleNamespace(type="message", role=TeamRole.LEADER, payload={
                "event_type": "goal.updated", "goal": goal,
            })
        for _ in range(2 if attempt_limit else 1):
            yield SimpleNamespace(
                type="message", role=TeamRole.LEADER,
                payload={
                    "event_type": "team.goal.blocked",
                    "reason": "attempt limit reached",
                    **({"goal": goal} if attempt_limit else {}),
                },
            )
        if attempt_limit:
            for payload in (
                {"event_type": "goal.updated", "goal": extended},
                {"event_type": "team.idle"},
                {"event_type": "goal.updated", "goal": completed},
                {"event_type": "team.completed", "member_count": 1, "task_count": 0},
            ):
                yield SimpleNamespace(type="message", role=TeamRole.LEADER, payload=payload)
        await keep_open.wait()

    class FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str, *, generation: int | None = None) -> None:
            pass

    manager = FakeManager()
    manager.get_team_agent = lambda session_id: None
    reported: list[bool] = []
    manager.report_round_state = lambda session_id, generation, *, running: reported.append(running)
    record = _broadcast_recorder(broadcasted, manager)

    async def broadcast(channel_id: str, session_id: str, payload: dict) -> None:
        await record(channel_id, session_id, payload)
        if payload.get("reason") == reason and not attempt_limit:
            terminal.set()
        elif payload.get("is_processing") is False and payload.get("member_count") == 1:
            terminal.set()

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", stream)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", broadcast)
    persist = AsyncMock()
    monkeypatch.setattr(team_helpers, "_persist_goal_attempt_limit_notice", persist)
    persist_completion = AsyncMock()
    monkeypatch.setattr(team_helpers, "_persist_goal_completed_card", persist_completion)
    monkeypatch.setattr(team_helpers, "_broadcast_member_execution_snapshot", AsyncMock())
    task = asyncio.create_task(_TeamHelpersTestApi.consume_stream_with_query(
        "web", "goal-blocked-session", SimpleNamespace(team_name="goal-team"), "ship it",
    ))
    try:
        await asyncio.wait_for(terminal.wait(), timeout=2)
        assert not task.done()
        if attempt_limit:
            notices = [event for event in broadcasted if event["event_type"] == "chat.notice"]
            assert [event["message_id"] for event in notices] == ["goal-limit-leader-goal-2"]
            persist.assert_awaited_once()
            # The broadcast stub reports no attached waiter.
            persist_completion.assert_awaited_once_with("web", "goal-blocked-session", completed)
            assert any(event.get("event_type") == "goal.updated" and event.get("goal") == goal for event in broadcasted)
            assert not any(event["event_type"] == "chat.error" for event in broadcasted)
            statuses = [event for event in broadcasted if event.get("is_processing") is False]
            assert [event.get("reason") for event in statuses] == [reason, None]
            assert reported == [True, False]
        else:
            persist_completion.assert_not_awaited()
            error = next(event for event in broadcasted if event.get("code") == "TEAM_GOAL_BLOCKED")
            assert error["error"] == "attempt limit reached"
        assert any(event.get("is_processing") is False for event in broadcasted)
        assert not any(event["event_type"] == "team.completed" for event in broadcasted)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_public_group_ready_skips_enterprise_occupancy_and_quota_reconciliation(monkeypatch):
    from jiuwenswarm.enterprise.team import member_limits

    backend = SimpleNamespace(conversation_mode="group_chat")
    leader = SimpleNamespace(team_backend=backend)
    monkeypatch.setattr(team_helpers, "_current_pool_team_agent", AsyncMock(return_value=leader))
    occupancy = Mock()
    detach = Mock()
    actor = AsyncMock()
    monkeypatch.setattr(team_helpers, "_record_session_team_occupancy", occupancy)
    monkeypatch.setattr(member_limits, "detach_teammate_limit_guard", detach)
    monkeypatch.setattr("jiuwenswarm.infrastructure.db.team_store_actor.run_team_store", actor)
    await team_helpers._apply_enterprise_runtime_ready_hooks(
        channel_id="web", session_id="group", runtime_team_name="group-team", parsed={},
    )
    detach.assert_called_once_with(leader)
    occupancy.assert_not_called()
    actor.assert_not_awaited()


@pytest.mark.asyncio
async def test_quota_notice_language_follows_current_stream_request_not_ready_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same Team guard after runtime_ready must track a later chat.send ui_language."""
    from jiuwenswarm.enterprise.team import member_limits

    backend = SimpleNamespace(conversation_mode="pair")
    leader = SimpleNamespace(role=TeamRole.LEADER, team_backend=backend)
    captured: dict[str, Any] = {}
    emitted: list[dict[str, Any]] = []

    def capture_attach(_agent: Any, **kwargs: Any) -> bool:
        captured["on_quota_exceeded"] = kwargs.get("on_quota_exceeded")
        return True

    def capture_emit(
        _channel_id: str | None,
        _session_id: str,
        *,
        used: int,
        limit: int,
        member_name: str = "",
        language: str | None = None,
        **_kwargs: Any,
    ) -> None:
        emitted.append({"language": language, "used": used, "limit": limit})

    monkeypatch.setattr(team_helpers, "_current_pool_team_agent", AsyncMock(return_value=leader))
    monkeypatch.setattr(team_helpers, "_record_session_team_occupancy", Mock())
    monkeypatch.setattr(
        "jiuwenswarm.infrastructure.db.team_store_actor.run_team_store",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(member_limits, "attach_teammate_limit_guard", capture_attach)
    monkeypatch.setattr(team_helpers, "_emit_teammate_quota_notice", capture_emit)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)

    ready_request = SimpleNamespace(params={"ui_language": "zh"})
    await team_helpers._apply_enterprise_runtime_ready_hooks(
        channel_id="web",
        session_id="reuse-runtime",
        runtime_team_name="reuse-team",
        parsed={},
        request=ready_request,
    )
    on_quota_exceeded = captured.get("on_quota_exceeded")
    assert callable(on_quota_exceeded)

    later = SimpleNamespace(params={"ui_language": "en"})
    token = team_helpers._TEAM_STREAM_REQUEST.set(later)
    try:
        on_quota_exceeded(used=3, limit=3, member_name="blocked")
    finally:
        team_helpers._TEAM_STREAM_REQUEST.reset(token)

    assert emitted == [{"language": "en", "used": 3, "limit": 3}]


# ---------------------------------------------------------------------------
# _resolve_request_language：会话语言跟随 query（界面语言只控制界面）
# ---------------------------------------------------------------------------


def test_resolve_request_language_follows_query_over_ui_language():
    """ui_language 不再参与会话语言决策：中文 query → zh，即使 ui_language=en。"""
    from types import SimpleNamespace

    request = SimpleNamespace(
        params={"ui_language": "en", "content": "请立即执行演示。"},
        metadata={},
    )
    assert team_helpers._resolve_request_language(request) == "zh"


def test_resolve_request_language_english_query_over_zh_metadata():
    from types import SimpleNamespace

    request = SimpleNamespace(
        params={"content": "Please run the demo now."},
        metadata={"preferred_language": "zh"},
    )
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_model_preference_wins():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import (
        RequestLanguageContext,
        bind_turn_language,
    )

    request = SimpleNamespace(params={"content": "hello"}, metadata={})
    context = RequestLanguageContext(
        turn_language="en",
        session_lock=None,
        preference_language="en",
        model_response_language="zh",
    )
    with bind_turn_language(user_id=None, context=context):
        assert team_helpers._resolve_request_language(request) == "zh"


def test_resolve_request_language_undetectable_falls_back_to_preference_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    request = SimpleNamespace(params={"content": "911"}, metadata={})
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_answer_turn_matches_build_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Interrupt-resume answers are not detected; the lead-in equals ``_resolved_turn``."""
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.agent_adapter import interface

    monkeypatch.setattr(
        interface,
        "is_interrupt_resume_payload",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    request = SimpleNamespace(
        params={"mode": "team.work.normal", "content": "请确认"},
        metadata={},
    )

    resolved = interface._resolved_turn(request, "en")

    assert resolved.language == "en"
    assert team_helpers._resolve_request_language(request) == resolved.language


@pytest.mark.parametrize(
    "tool_name",
    [
        "spawn_teammate",
        "mcp__openjiuwen-team__spawn_teammate",
        "mcp__openjiuwen_team.spawn_teammate",
    ],
)
def test_roster_tool_is_recognized_under_an_mcp_namespace(tool_name):
    """A third-party harness leader calls the roster tools by their MCP-qualified name."""
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _ROSTER_MUTATING_TOOLS, _bare_tool_name

    assert _bare_tool_name(tool_name) in _ROSTER_MUTATING_TOOLS


def test_bare_tool_name_keeps_non_mcp_names():
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _bare_tool_name

    assert _bare_tool_name("team.spawn_teammate") == "team.spawn_teammate"


@pytest.fixture(params=["team.work.normal", "team.code.normal"])
def saved_team_session(monkeypatch, tmp_path, request):
    """A Team session whose metadata and binding both saved the configured ``glm-5``."""
    from jiuwenswarm.common import model_selection_store as common_selection_store
    from jiuwenswarm.server.runtime import team_binding_store
    from jiuwenswarm.server.runtime.session import lifecycle, session_metadata

    sessions = tmp_path / "sessions"
    for module in (session_metadata, lifecycle, common_selection_store):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: sessions)
    session_id = "sess-team-login"
    path = sessions / session_id / "metadata.json"
    path.parent.mkdir(parents=True)
    selection = {"type": "model", "id": "mdl-paid"}
    path.write_text(
        json.dumps({
            "session_id": session_id, "channel_id": "web", "mode": "team", "title": "t",
            "team_name": "research", "model": "glm-5", "model_selection": selection,
            "permission_selection": {"profile": "default", "revision": 1, "bound_team_name": "research"},
        }),
        encoding="utf-8",
    )
    store = team_binding_store.TeamBindingStore(tmp_path / "bindings.json")
    store.create(team_name="research", template_id="default")
    store.bind_session(team_name="research", session_id=session_id)
    store.set_team_selection(team_name="research", selection=selection)
    monkeypatch.setattr(team_binding_store, "get_team_binding_store", lambda: store)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_default_models",
        lambda _config=None: [{"model_id": "mdl-paid", "alias": "my-glm", "model_client_config": {"model_name": "glm-5"}}],
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.model_routing_registry.ModelSelectionResolver.restore",
        lambda _self, value: value,
    )
    mode = request.param
    permission_reads = Mock(wraps=team_helpers.raw_metadata)
    monkeypatch.setattr(team_helpers, "raw_metadata", permission_reads)
    built: list[dict] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id, *, generation: int | None = None) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            built.append(kwargs)
            return SimpleNamespace(
                team_name="research", workspace=SimpleNamespace(root_path=str(tmp_path / "workspace")),
            )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: _FakeManager())

    async def send(**params):
        permission_reads.reset_mock()
        request = AgentRequest(
            request_id="req", session_id=session_id, channel_id="web", params={"mode": mode, **params},
        )
        # A slash command ends the turn right after the Team spec was accepted.
        async for _ in team_helpers.process_team_message_stream(
            request, {"query": "/evolve_list demo-skill"}, object(),
        ):
            pass
        permission_reads.assert_called_once_with(session_id)
        return built[-1]

    return SimpleNamespace(
        send=send, store=store, selection=selection,
        metadata=lambda: json.loads(path.read_text(encoding="utf-8")),
    )


_LOGIN_AUTH = {
    "_model_auth": {"api_base": "https://apig.example.com/v1", "api_key": "token", "credential_ref": "a" * 32},
}


@pytest.mark.anyio
async def test_switching_a_team_to_the_login_namesake_drops_the_saved_selection(saved_team_session) -> None:
    from jiuwenswarm.runtime.request import _restore_login_model_name

    spec_kwargs = await saved_team_session.send(model_name="glm-5#login", **_LOGIN_AUTH)

    assert spec_kwargs["model_selection"] is None
    metadata = saved_team_session.metadata()
    assert metadata["model_selection"] is None
    assert metadata["model"] == "glm-5#login"
    assert saved_team_session.store.get_team_selection("research") is None
    binding = saved_team_session.store.get("research")
    assert (binding.template_id, binding.session_ids) == ("default", ("sess-team-login",))

    # An IM follow-up only carries the bare name the Gateway filled in.
    follow_up = {"model_name": "glm-5", **_LOGIN_AUTH}
    _restore_login_model_name(follow_up, metadata)
    assert follow_up["model_name"] == "glm-5#login"

    # Choosing the configured model again saves it in both places.
    await saved_team_session.send(model_selection=saved_team_session.selection)
    assert saved_team_session.metadata()["model_selection"]["id"] == "mdl-paid"
    assert saved_team_session.store.get_team_selection("research") == saved_team_session.selection


@pytest.mark.anyio
async def test_switching_a_team_to_another_login_model_drops_the_saved_selection(saved_team_session) -> None:
    spec_kwargs = await saved_team_session.send(model_name="kimi", **_LOGIN_AUTH)

    assert spec_kwargs["model_selection"] is None
    assert spec_kwargs["login_model_entry"]["model_client_config"]["model_name"] == "kimi"
    metadata = saved_team_session.metadata()
    assert (metadata["model"], metadata["model_selection"]) == ("kimi", None)
    assert saved_team_session.store.get_team_selection("research") is None

    # Back to the configured model: later turns without a model stay on it.
    await saved_team_session.send(model_selection=saved_team_session.selection)
    spec_kwargs = await saved_team_session.send()
    assert spec_kwargs["model_selection"]["id"] == "mdl-paid"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"model_name": "glm-5"},
        {"model_name": "kimi"},
        # The Gateway matches by name, so configured names can carry credentials too.
        {"model_name": "glm-5", **_LOGIN_AUTH},
        {"model_name": "my-glm", **_LOGIN_AUTH},
        {"model_name": "glm-5#0", **_LOGIN_AUTH},
    ],
    ids=["no-model", "configured", "no-credentials", "configured-auth", "alias-auth", "index-auth"],
)
async def test_other_team_turns_keep_the_saved_selection(saved_team_session, params) -> None:
    spec_kwargs = await saved_team_session.send(**params)

    assert spec_kwargs["model_selection"]["id"] == "mdl-paid"
    assert saved_team_session.metadata()["model_selection"]["id"] == "mdl-paid"
    assert saved_team_session.store.get_team_selection("research") == saved_team_session.selection


@pytest.mark.anyio
async def test_login_namesake_without_credentials_clears_nothing(saved_team_session) -> None:
    await saved_team_session.send(model_name="glm-5#login")

    assert saved_team_session.metadata()["model_selection"]["id"] == "mdl-paid"
    assert saved_team_session.store.get_team_selection("research") == saved_team_session.selection


@pytest.mark.asyncio
async def test_consume_stream_drops_stale_team_idle_before_and_after_snapshot(monkeypatch):
    """_consume_stream_with_query drops team.idle frames whose activity_epoch < last_accepted_epoch."""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    broadcasted: list[dict] = []

    async def _fake_broadcast(session_id: str, event: dict, *, channel_id: str | None = None) -> bool:
        broadcasted.append(dict(event))
        return True

    monkeypatch.setattr(tm, "broadcast_event", _fake_broadcast)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: tm)

    # First idle has epoch=0 while accepted_epoch is already 1 -> dropped before snapshot.
    # Second idle has epoch=1; during _broadcast_member_execution_snapshot accepted_epoch
    # advances to 2 -> dropped after snapshot!
    # Third idle has epoch=2 -> delivered and settles last_idle_epoch=2.
    tm.record_accepted_activity_epoch("sess-stale", "stream-x", 1)

    snapshot_calls = 0

    async def _fake_snapshot(channel_id: str, session_id: str, team_name: str) -> None:
        nonlocal snapshot_calls
        snapshot_calls += 1
        if snapshot_calls == 1:
            # Simulates a follow-up interact accepted during the 43ms snapshot await.
            tm.record_accepted_activity_epoch(session_id, "stream-x", 2)

    async def _fake_stream(**kwargs):
        for epoch in (0, 1, 2):
            yield SimpleNamespace(
                type="message",
                payload={
                    "event_type": "team.idle",
                    "member_count": 1,
                    "members": {"team-leader": "ready"},
                    "stream_id": "stream-x",
                    "activity_epoch": epoch,
                },
                role=TeamRole.LEADER,
            )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "_broadcast_member_execution_snapshot", _fake_snapshot)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id, **kwargs: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_persist_team_notice", lambda *a, **kw: None)

    team_spec = SimpleNamespace(
        team_name="team-stale",
        language="cn",
        leader=SimpleNamespace(member_name="team-leader"),
    )

    await team_helpers._consume_stream_with_query(
        "web",
        "sess-stale",
        team_spec,
        "hello",
        round_id=1,
    )

    # Snapshot ran for epoch=1 and epoch=2 (NOT epoch=0).
    assert snapshot_calls == 2
    # Only epoch=2 emitted the idle close-up processing_status(false).
    idle_terminals = [
        ev for ev in broadcasted
        if ev.get("event_type") == "chat.processing_status" and ev.get("is_processing") is False
    ]
    assert len(idle_terminals) == 1
    assert tm.has_unsettled_accepted_activity("sess-stale") is False

class _RestoreSilentRuntimeManager(_InactiveTeamRuntimeManagerMixin):
    """Fake manager for silent runtime restore tests."""

    def __init__(self, *, has_runtime: bool = False, team_agent: object = None, spec: object = None):
        super().__init__()
        self.has_runtime = has_runtime
        self.team_agent = team_agent
        self.spec = spec
        self.calls: list[str] = []
        self.spec_kwargs: dict[str, Any] | None = None
        self.stream_task: asyncio.Task | None = None

    async def session_has_runtime(self, session_id: str) -> bool:
        _ = session_id
        return self.has_runtime

    def get_team_agent(self, session_id: str):
        _ = session_id
        return self.team_agent

    async def get_swarm_enriched_team_spec(self, session_id, **kwargs):
        _ = session_id
        self.spec_kwargs = kwargs
        return self.spec

    def get_stream_task(self, session_id: str):
        _ = session_id
        return self.stream_task

    async def release_current_round(self, session_id: str) -> bool:
        _ = session_id
        self.calls.append("release")
        return True

    def clear_pending_runtime(self, session_id: str) -> None:
        _ = session_id
        self.calls.append("clear_pending")

    def clear_active_runtime(self, session_id: str) -> None:
        _ = session_id
        self.calls.append("clear_active")

    def pop_stream_task(self, session_id: str, *, generation: int | None = None):
        _ = session_id, generation
        self.calls.append("pop")
        return self.stream_task


def _patch_silent_restore_environment(
    monkeypatch,
    manager: _RestoreSilentRuntimeManager,
    *,
    metadata: dict[str, Any] | None = None,
    checkpoint_exists: bool = True,
    namespace: object = None,
):
    from openjiuwen.agent_teams.runtime import metadata as team_metadata
    from openjiuwen.core.session.checkpointer import CheckpointerFactory

    from jiuwenswarm.agents.harness import team as team_package
    from jiuwenswarm.agents.harness.team import persona_lane_sync
    from jiuwenswarm.enterprise.config import config_provider

    state = {
        "metadata": {"team_name": "demo-team", "mode": "team.work.normal"} if metadata is None else metadata,
    }
    resolve_config = AsyncMock(
        side_effect=lambda base, **kwargs: SimpleNamespace(config=base),
    )
    monkeypatch.setattr(config_provider, "resolve_agent_config", resolve_config)
    session_exists = AsyncMock(side_effect=lambda session_id: checkpoint_exists)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *a, **k: dict(state["metadata"]))
    monkeypatch.setattr(
        team_helpers,
        "create_agent_team_session",
        lambda **kwargs: SimpleNamespace(pre_run=AsyncMock()),
    )
    monkeypatch.setattr(CheckpointerFactory, "get_checkpointer", lambda: SimpleNamespace(session_exists=session_exists))
    monkeypatch.setattr(team_metadata, "read_team_namespace", lambda *a: namespace)
    monkeypatch.setattr(team_helpers, "resolve_team_permission_selection", AsyncMock(return_value=None))
    monkeypatch.setattr(team_helpers, "get_config", lambda: {"permissions": {}})
    monkeypatch.setattr(team_helpers, "_resolve_session_swarmflow_config", lambda *a, **k: {})
    monkeypatch.setattr(team_helpers, "_recovery_swarmflow_config_base", AsyncMock(return_value={}))
    sync_lane = Mock()
    monkeypatch.setattr(persona_lane_sync, "sync_leader_prompt_lane", sync_lane)
    return SimpleNamespace(
        state=state,
        session_exists=session_exists,
        sync_lane=sync_lane,
        resolve_config=resolve_config,
    )


@pytest.mark.anyio
async def test_ensure_team_agent_for_compaction_restores_for_unavailable_reasons(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_package

    existing = object()
    restored = object()
    manager = SimpleNamespace(get_team_agent=lambda session_id: existing)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    restore = AsyncMock(return_value=restored)
    monkeypatch.setattr(team_helpers, "restore_team_runtime_silently", restore)
    request = object()

    for reason in sorted(team_helpers._TEAM_LEADER_RESTORE_REASONS):
        restore.reset_mock()
        agent = SimpleNamespace(_resolve_team_leader_context=lambda sid, r=reason: (None, r))
        result = await team_helpers.ensure_team_agent_for_compaction(
            agent,
            "sess-compact",
            channel_id="web",
            mode="team.work.normal",
            request_id="req-compact",
            request=request,
        )
        assert result is restored
        restore.assert_awaited_once_with(
            "sess-compact",
            channel_id="web",
            mode="team.work.normal",
            request_id="req-compact",
            request=request,
        )


@pytest.mark.anyio
async def test_ensure_team_agent_for_compaction_keeps_live_runtime(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_package

    existing = object()
    manager = SimpleNamespace(get_team_agent=lambda session_id: existing)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    restore = AsyncMock()
    monkeypatch.setattr(team_helpers, "restore_team_runtime_silently", restore)
    agents = [
        SimpleNamespace(_resolve_team_leader_context=lambda sid: (object(), "")),
        SimpleNamespace(_resolve_team_leader_context=lambda sid: (None, "external_harness")),
        SimpleNamespace(_resolve_team_leader_context=lambda sid: None),
        SimpleNamespace(_resolve_team_leader_context=lambda sid: (_ for _ in ()).throw(RuntimeError("boom"))),
        SimpleNamespace(),
    ]
    expected_reasons = ["", "external_harness", "", "", ""]

    for agent, expected_reason in zip(agents, expected_reasons):
        assert team_helpers._team_leader_unavailable_reason(agent, "sess-compact") == expected_reason
        result = await team_helpers.ensure_team_agent_for_compaction(
            agent,
            "sess-compact",
            channel_id="web",
            mode="team.work.normal",
            request_id="req-compact",
        )
        assert result is existing
    restore.assert_not_awaited()


@pytest.mark.anyio
async def test_ensure_team_agent_for_compaction_falls_back_to_adapter_resolver(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_package

    existing = object()
    restored = object()
    manager = SimpleNamespace(get_team_agent=lambda session_id: existing)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    restore = AsyncMock(return_value=restored)
    monkeypatch.setattr(team_helpers, "restore_team_runtime_silently", restore)
    request = object()
    agent = SimpleNamespace(
        _adapter=SimpleNamespace(
            _resolve_team_leader_context=lambda sid: (None, "team_leader_native_unavailable"),
        ),
    )

    result = await team_helpers.ensure_team_agent_for_compaction(
        agent,
        "sess-compact",
        channel_id="web",
        mode="team.work.normal",
        request_id="req-compact",
        request=request,
    )

    assert result is restored
    restore.assert_awaited_once_with(
        "sess-compact",
        channel_id="web",
        mode="team.work.normal",
        request_id="req-compact",
        request=request,
    )


@pytest.mark.anyio
async def test_ensure_team_agent_for_compaction_restores_when_team_agent_missing(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_package

    restored = object()
    manager = SimpleNamespace(get_team_agent=lambda session_id: None)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    restore = AsyncMock(return_value=restored)
    monkeypatch.setattr(team_helpers, "restore_team_runtime_silently", restore)

    result = await team_helpers.ensure_team_agent_for_compaction(
        SimpleNamespace(),
        "sess-compact",
        channel_id="web",
        mode="team.work.normal",
        request_id="req-compact",
    )

    assert result is restored
    restore.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("ending", ["error", "ended", "cancelled"])
async def test_consume_stream_silent_startup_failure_does_not_broadcast(monkeypatch, ending):
    broadcasted: list[dict] = []
    startup_future = asyncio.get_running_loop().create_future()
    started = asyncio.Event()

    async def _fake_start_stream(**kwargs):
        _ = kwargs
        if ending == "error":
            raise RuntimeError("startup boom")
        if ending == "ended":
            if False:
                yield None
            return
        started.set()
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "chat.delta", "content": "still starting"},
            role=TeamRole.LEADER,
        )
        await asyncio.Event().wait()

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, manager))
    monkeypatch.setattr(team_helpers, "_broadcast_team_state_snapshot", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id, **kwargs: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_persist_team_notice", lambda *a, **kw: None)
    monkeypatch.setattr(team_helpers, "_apply_enterprise_runtime_ready_hooks", _noop_broadcast)

    async def _run():
        await team_helpers._consume_stream_with_query(
            "web",
            f"sess-silent-{ending}",
            SimpleNamespace(team_name="demo-team", predefined_members=[]),
            None,
            round_id=1,
            resume_only=True,
            silent=True,
            startup_future=startup_future,
        )

    task = asyncio.create_task(_run())
    if ending == "cancelled":
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        expected_error = "cancelled"
    else:
        await task
        expected_error = "failed: startup boom" if ending == "error" else "ended before runtime was ready"

    assert startup_future.done()
    with pytest.raises(RuntimeError) as exc_info:
        startup_future.result()
    assert expected_error in str(exc_info.value)
    assert broadcasted == []


@pytest.mark.anyio
async def test_start_team_stream_round_silent_preserves_round_and_skips_recovery(monkeypatch):
    import jiuwenswarm.agents.harness.team.team_manager as manager_module

    from jiuwenswarm.server.runtime import team_recovery

    calls: list[dict[str, Any]] = []

    async def consume(*args, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", consume)
    monkeypatch.setattr(manager_module, "sync_team_observability", lambda: None)
    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda *a, **k: {"round_id": 5, "mode": "team.code.normal", "channel_id": "web"},
    )
    increment = Mock(side_effect=AssertionError("silent restore must not increment round"))
    monkeypatch.setattr(team_helpers, "increment_session_round_count", increment)
    begin = Mock(side_effect=AssertionError("silent restore must not arm recovery"))
    monkeypatch.setattr(team_recovery, "begin", begin)
    tasks: list[asyncio.Task] = []
    monkeypatch.setattr(
        team_helpers,
        "_register_team_stream_task",
        lambda manager, session_id, task, **kwargs: tasks.append(task),
    )
    manager = SimpleNamespace(prepare_runtime_activation=AsyncMock())
    startup_future = asyncio.get_running_loop().create_future()
    spec = SimpleNamespace(
        team_name="demo-team",
        lifecycle="persistent",
        metadata={},
        predefined_members=[],
    )

    await team_helpers._start_team_stream_round(
        channel_id="web",
        session_id="sess-silent-round",
        request_id="compact-req",
        team_manager=manager,
        team_name="demo-team",
        team_spec=spec,
        query=None,
        source="silent runtime restore",
        attach_waiter=False,
        resume_only=True,
        silent=True,
        startup_future=startup_future,
    )
    await asyncio.gather(*tasks)

    assert len(calls) == 1
    assert calls[0]["round_id"] == 5
    assert calls[0]["silent"] is True
    assert calls[0]["startup_future"] is startup_future
    assert calls[0]["resume_only"] is True
    increment.assert_not_called()
    begin.assert_not_called()


@pytest.mark.anyio
async def test_restore_team_runtime_silently_returns_existing_runtime(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_package

    existing = object()
    manager = _RestoreSilentRuntimeManager(has_runtime=True, team_agent=existing)
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: manager)
    checkpoint = Mock(side_effect=AssertionError("existing runtime must not touch checkpoint"))
    monkeypatch.setattr(
        team_helpers,
        "create_agent_team_session",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("existing runtime must not rebuild session")),
    )

    result = await team_helpers.restore_team_runtime_silently("sess-existing", channel_id="web")

    assert result is existing
    checkpoint.assert_not_called()


@pytest.mark.anyio
async def test_restore_team_runtime_silently_rejects_missing_persisted_state(monkeypatch):
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=object(), spec=spec)
    env = _patch_silent_restore_environment(monkeypatch, manager, metadata={}, checkpoint_exists=True, namespace={"leader": "leader"})
    start = AsyncMock()
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", start)

    assert await team_helpers.restore_team_runtime_silently("sess-no-team", channel_id="web") is None
    env.session_exists.assert_not_awaited()

    env.state["metadata"] = {"team_name": "demo-team", "mode": "team.work.normal"}
    monkeypatch.setattr(env.session_exists, "side_effect", lambda session_id: False)
    assert await team_helpers.restore_team_runtime_silently("sess-no-checkpoint", channel_id="web") is None

    monkeypatch.setattr(env.session_exists, "side_effect", lambda session_id: True)
    env_state = {"namespace": None}
    from openjiuwen.agent_teams.runtime import metadata as team_metadata

    monkeypatch.setattr(team_metadata, "read_team_namespace", lambda *a: env_state["namespace"])
    assert await team_helpers.restore_team_runtime_silently("sess-no-namespace", channel_id="web") is None

    env_state["namespace"] = {"leader": "leader"}
    manager.spec = SimpleNamespace(team_name="other-team")
    assert await team_helpers.restore_team_runtime_silently("sess-team-mismatch", channel_id="web") is None
    start.assert_not_awaited()


@pytest.mark.anyio
async def test_restore_team_runtime_silently_starts_silent_stream(monkeypatch):
    leader = object()
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=leader, spec=spec)
    env = _patch_silent_restore_environment(
        monkeypatch,
        manager,
        metadata={"team_name": "demo-team", "mode": "team.work.normal"},
        checkpoint_exists=True,
        namespace={"leader": "leader"},
    )
    start_calls: list[dict[str, Any]] = []

    async def fake_start(**kwargs):
        start_calls.append(kwargs)
        kwargs["startup_future"].set_result(None)

    monkeypatch.setattr(team_helpers, "_start_team_stream_round", fake_start)

    result = await team_helpers.restore_team_runtime_silently(
        "sess-restore-ok",
        channel_id="web",
        mode="team.work.normal",
        request_id="compact-req",
    )

    assert result is leader
    assert len(start_calls) == 1
    call = start_calls[0]
    assert call["session_id"] == "sess-restore-ok"
    assert call["team_name"] == "demo-team"
    assert call["query"] is None
    assert call["attach_waiter"] is False
    assert call["resume_only"] is True
    assert call["silent"] is True
    assert call["startup_future"].result() is None
    env.sync_lane.assert_called_once_with(spec)
    assert manager.spec_kwargs is not None
    assert manager.spec_kwargs["request_id"] == "compact-req"
    assert manager.spec_kwargs["mode"] == "team.work.normal"


@pytest.mark.anyio
async def test_restore_team_runtime_silently_resolves_enterprise_model_config(monkeypatch):
    leader = object()
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=leader, spec=spec)
    env = _patch_silent_restore_environment(
        monkeypatch,
        manager,
        metadata={"team_name": "demo-team", "mode": "team.work.normal"},
        checkpoint_exists=True,
        namespace={"leader": "leader"},
    )
    enterprise_models = {
        "defaults": [
            {
                "model_id": "6042bf2c-85ec-4b47-bdad-77c27413e6b4",
                "model_client_config": {"model_name": "DeepSeek-V4.1-Flash-1214"},
            }
        ]
    }
    resolved_base = {"permissions": {}, "models": enterprise_models}
    env.resolve_config.side_effect = None
    env.resolve_config.return_value = SimpleNamespace(config=resolved_base)
    request = SimpleNamespace(request_id="compact-req", metadata={}, params={})

    async def fake_start(**kwargs):
        kwargs["startup_future"].set_result(None)

    monkeypatch.setattr(team_helpers, "_start_team_stream_round", fake_start)

    result = await team_helpers.restore_team_runtime_silently(
        "sess-enterprise-restore",
        channel_id="web",
        mode="team.work.normal",
        request_id="compact-req",
        request=request,
    )

    assert result is leader
    env.resolve_config.assert_awaited_once_with({"permissions": {}}, request=request)
    assert manager.spec_kwargs is not None
    assert manager.spec_kwargs["config_base"]["models"] == enterprise_models
    assert manager.spec_kwargs["request"] is request


@pytest.mark.anyio
async def test_restore_team_runtime_silently_cleans_up_on_startup_failure(monkeypatch):
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=object(), spec=spec)
    _patch_silent_restore_environment(
        monkeypatch,
        manager,
        metadata={"team_name": "demo-team", "mode": "team.work.normal"},
        checkpoint_exists=True,
        namespace={"leader": "leader"},
    )
    stream_task: asyncio.Task | None = None

    async def hanging_task():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            manager.calls.append("task_cancelled")
            raise

    async def fake_start(**kwargs):
        nonlocal stream_task
        stream_task = asyncio.create_task(hanging_task())
        manager.stream_task = stream_task
        await asyncio.sleep(0)
        kwargs["startup_future"].set_exception(RuntimeError("runtime not ready"))

    monkeypatch.setattr(team_helpers, "_start_team_stream_round", fake_start)

    with pytest.raises(RuntimeError, match="runtime not ready"):
        await team_helpers.restore_team_runtime_silently("sess-restore-fail", channel_id="web")

    assert stream_task is not None
    assert stream_task.done()
    assert manager.calls == [
        "task_cancelled",
        "release",
        "clear_pending",
        "clear_active",
        "pop",
    ]


@pytest.mark.anyio
async def test_restore_team_runtime_silently_refuses_pending_resume(monkeypatch):
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=object(), spec=spec)
    _patch_silent_restore_environment(
        monkeypatch,
        manager,
        metadata={"team_name": "demo-team", "mode": "team.work.normal"},
        checkpoint_exists=True,
        namespace={"leader": "leader", "pending_resume": {"query": "continue the plan"}},
    )
    start = AsyncMock()
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", start)

    with pytest.raises(RuntimeError, match="paused round pending resume"):
        await team_helpers.restore_team_runtime_silently("sess-pending-resume", channel_id="web")

    # Refused before spec enrichment and stream start: no runtime side effects.
    start.assert_not_awaited()
    assert manager.spec_kwargs is None
    assert manager.calls == []


@pytest.mark.anyio
async def test_restore_team_runtime_silently_times_out_waiting_for_ready(monkeypatch):
    spec = SimpleNamespace(team_name="demo-team")
    manager = _RestoreSilentRuntimeManager(has_runtime=False, team_agent=object(), spec=spec)
    _patch_silent_restore_environment(
        monkeypatch,
        manager,
        metadata={"team_name": "demo-team", "mode": "team.work.normal"},
        checkpoint_exists=True,
        namespace={"leader": "leader"},
    )
    monkeypatch.setattr(team_helpers, "_TEAM_SILENT_RESTORE_STARTUP_TIMEOUT_SECONDS", 0.05)
    stream_task: asyncio.Task | None = None

    async def hanging_task():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            manager.calls.append("task_cancelled")
            raise

    async def fake_start(**kwargs):
        nonlocal stream_task
        stream_task = asyncio.create_task(hanging_task())
        manager.stream_task = stream_task
        await asyncio.sleep(0)
        # Never resolve startup_future: the runtime never reports ready.

    monkeypatch.setattr(team_helpers, "_start_team_stream_round", fake_start)

    with pytest.raises(RuntimeError, match="timed out"):
        await team_helpers.restore_team_runtime_silently("sess-restore-timeout", channel_id="web")

    assert stream_task is not None
    assert stream_task.done()
    assert manager.calls == [
        "task_cancelled",
        "release",
        "clear_pending",
        "clear_active",
        "pop",
    ]

@pytest.mark.anyio
async def test_consume_stream_with_query_silent_startup_suppresses_until_runtime_ready(
    monkeypatch,
    _record_unattended_team_history,
):
    broadcasted: list[dict] = []
    calls: list[str] = []
    startup_future = asyncio.get_running_loop().create_future()
    session_id = "sess-silent-ready"

    async def _fake_start_stream(**kwargs):
        for event_type, content in (
            ("chat.delta", "before-ready"),
            ("team.runtime_ready", ""),
            ("chat.delta", "before-recovered"),
            ("team.recovered", ""),
            ("chat.final", "after-recovered"),
        ):
            payload = {"event_type": event_type, "content": content}
            if event_type == "team.runtime_ready":
                payload.update(team_name="ready-team", activation_kind="cold_recover")
            yield SimpleNamespace(type="message", payload=payload, role=TeamRole.LEADER)

    class _FakeRunner:
        start_agent_team_streaming = staticmethod(_fake_start_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(sid: str, team_name: str) -> None:
            calls.append(f"commit:{sid}:{team_name}")

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append(f"hooks:{kwargs['session_id']}:{kwargs['team_name']}")

        @staticmethod
        def resolve_team_agent(sid: str):
            return None

        @staticmethod
        def get_workflow_handler(sid: str):
            return None

    manager = _FakeManager()

    def _parse(chunk):
        payload = dict(chunk.payload)
        event_type = payload.pop("event_type")
        return {
            "event_type": event_type,
            "session_id": session_id,
            "role": TeamRole.LEADER.value,
            **payload,
        }

    async def _forbidden(*args, **kwargs):
        raise AssertionError("silent startup must not broadcast startup side effects")

    monkeypatch.setattr(team_helpers.Runner, "start_agent_team_streaming", _fake_start_stream)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _parse)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, manager))
    monkeypatch.setattr(team_helpers, "_broadcast_team_state_snapshot", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kwargs: calls.append("sync"))

    async def _async_call(name):
        calls.append(name)

    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: calls.append("watcher"))
    monkeypatch.setattr(
        team_helpers,
        "ensure_monitor_handlers_for_active_runtime",
        lambda *a, **k: _async_call("monitor"),
    )
    monkeypatch.setattr(
        team_helpers,
        "_apply_enterprise_runtime_ready_hooks",
        lambda **kwargs: _async_call("enterprise"),
    )
    monkeypatch.setattr(team_helpers, "_broadcast_cold_recovered_task_freeze", _forbidden)
    monkeypatch.setattr(team_helpers, "_announce_team_roster", _forbidden)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *a, **k: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_persist_team_notice", lambda *a, **kw: None)

    await team_helpers._consume_stream_with_query(
        "web",
        session_id,
        SimpleNamespace(team_name="spec-team", predefined_members=[]),
        None,
        round_id=1,
        resume_only=True,
        silent=True,
        startup_future=startup_future,
    )

    assert startup_future.done()
    assert startup_future.result() is None
    assert [event["event_type"] for event in broadcasted] == [
        "chat.final",
        "chat.processing_status",
    ]
    assert broadcasted[0]["content"] == "after-recovered"
    assert broadcasted[1]["is_complete"] is True
    assert "commit:sess-silent-ready:ready-team" in calls
    assert "hooks:sess-silent-ready:ready-team" in calls
    assert "sync" in calls and "monitor" in calls and "enterprise" in calls and "watcher" in calls
    assert not any(event.get("content") == "before-ready" for event in broadcasted)
    assert not any(event.get("content") == "before-recovered" for event in broadcasted)
    assert not any(record.get("content") == "before-ready" for record in _record_unattended_team_history)
    assert not any(record.get("content") == "" and record.get("event_type") == "team.runtime_ready"
                   for record in _record_unattended_team_history)
    assert not any(record.get("event_type") == "team.recovered"
                   for record in _record_unattended_team_history)


@pytest.mark.anyio
async def test_consume_stream_with_query_silent_startup_waits_for_team_recovered(
    monkeypatch,
    _record_unattended_team_history,
):
    broadcasted: list[dict] = []
    calls: list[str] = []
    startup_future = asyncio.get_running_loop().create_future()
    session_id = "sess-silent-recovered"
    ready_seen = asyncio.Event()
    release = asyncio.Event()

    async def _fake_start_stream(**kwargs):
        yield SimpleNamespace(
            type="message",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "spec-team",
                "activation_kind": "cold_recover",
            },
            role=TeamRole.LEADER,
        )
        ready_seen.set()
        await release.wait()
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "team.recovered"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="message",
            payload={"event_type": "chat.final", "content": "after-recovered"},
            role=TeamRole.LEADER,
        )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(sid: str, team_name: str) -> None:
            calls.append(f"commit:{sid}:{team_name}")

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append(f"hooks:{kwargs['session_id']}:{kwargs['team_name']}")

        @staticmethod
        def resolve_team_agent(sid: str):
            return None

        @staticmethod
        def get_workflow_handler(sid: str):
            return None

    manager = _FakeManager()

    def _parse(chunk):
        payload = dict(chunk.payload)
        event_type = payload.pop("event_type")
        return {
            "event_type": event_type,
            "session_id": session_id,
            "role": TeamRole.LEADER.value,
            **payload,
        }

    async def _noop_async(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(team_helpers.Runner, "start_agent_team_streaming", _fake_start_stream)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _parse)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, manager))
    monkeypatch.setattr(team_helpers, "_broadcast_team_state_snapshot", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "_finalize_org_bound_team_after_idle", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "ensure_monitor_handlers_for_active_runtime", _noop_async)
    monkeypatch.setattr(team_helpers, "_apply_enterprise_runtime_ready_hooks", _noop_async)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *a, **k: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "_persist_team_notice", lambda *a, **kw: None)

    task = asyncio.create_task(
        team_helpers._consume_stream_with_query(
            "web",
            session_id,
            SimpleNamespace(team_name="spec-team", predefined_members=[]),
            None,
            round_id=1,
            resume_only=True,
            silent=True,
            startup_future=startup_future,
        )
    )
    await ready_seen.wait()
    for _ in range(20):
        if f"commit:{session_id}:spec-team" in calls:
            break
        await asyncio.sleep(0)
    assert f"commit:{session_id}:spec-team" in calls
    assert not startup_future.done()

    release.set()
    await task

    assert startup_future.done()
    assert startup_future.result() is None
    assert [event["event_type"] for event in broadcasted] == [
        "chat.final",
        "chat.processing_status",
    ]
    assert not any(record.get("event_type") == "team.recovered"
                   for record in _record_unattended_team_history)


@pytest.mark.asyncio
async def test_cold_goal_reports_limit_and_only_current_mailbox_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    updates: list[bool] = []
    broadcasts: list[dict] = []
    settled = asyncio.Event()
    keep_open = asyncio.Event()

    async def stream(**_: Any):
        goal = {
            "goal_id": "recovered-goal", "status": "blocked", "attempt_count": 3,
            "effective_max_attempts": 3, "last_stop_reason": "attempt_limit_exhausted",
        }
        for payload in (
            {"event_type": "goal.updated", "goal": {**goal, "status": "active"}},
            {"event_type": "team.goal.blocked", "goal": goal},
            {"event_type": "chat.llm_call_start"},
            {"event_type": "team.idle", "stream_id": "recovered", "activity_epoch": 1},
            {"event_type": "chat.tool_call", "tool_name": "verify_files"},
            {"event_type": "team.idle", "stream_id": "recovered", "activity_epoch": 2, "member_count": 4},
        ):
            yield SimpleNamespace(type="message", role=TeamRole.LEADER, payload=payload)
        await keep_open.wait()

    class FakeManager(_InactiveTeamRuntimeManagerMixin):
        def is_stale_idle_epoch(self, session_id: str, stream_id: str, epoch: int) -> bool:
            return epoch == 1

    manager = FakeManager()
    manager.get_team_agent = Mock(return_value=None)
    manager.is_leader_goal_active = Mock(return_value=False)
    manager.report_round_state = Mock()
    recorder = _broadcast_recorder(broadcasts, manager)

    async def broadcast(channel_id: str, session_id: str, payload: dict[str, Any]) -> None:
        await recorder(channel_id, session_id, payload)
        if payload.get("is_processing") is False and payload.get("member_count") == 4:
            settled.set()

    monkeypatch.setattr(team_helpers.Runner, "start_agent_team_streaming", stream)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", broadcast)
    monkeypatch.setattr(team_helpers, "_persist_goal_attempt_limit_notice", AsyncMock())
    monkeypatch.setattr(team_helpers, "_broadcast_member_execution_snapshot", AsyncMock())
    task = asyncio.create_task(team_helpers._consume_stream_with_query(
        "web", "recovered-session", SimpleNamespace(team_name="original-team"), None,
        round_id=2, generation=1, resume_only=True, report_recovery_activity=updates.append,
    ))
    try:
        await asyncio.wait_for(settled.wait(), timeout=2)
        assert updates == [True, False, True, True, False]
        assert not task.done()
        manager.report_round_state.assert_not_called()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
