# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fallback notices cannot release first-start ownership before publication."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import HOST_USER_ORIGIN_EXTERNAL
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY, UserTurn
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import team_helpers


@pytest.mark.asyncio
@pytest.mark.parametrize("second_timing", ["before_publication", "after_publication"])
async def test_mixed_fallback_notice_keeps_startup_owned_until_producer_is_published(monkeypatch, second_timing):
    preparing = asyncio.Event()
    publish_allowed = asyncio.Event()
    published = asyncio.Event()
    second_at_lock = asyncio.Event()
    interacted = asyncio.Event()
    finish = asyncio.Event()
    spec_calls, starts, notices, admitted, specs = [], [], [], [], []
    capabilities = {"enable_hitt": True, "enable_bridge": True, "external_cli_agents": ["codex"]}
    second = None
    sid = f"mixed-notice-startup-{second_timing}"

    class Manager(TeamManager):
        def get_startup_lock(self, session_id):
            if asyncio.current_task() is second:
                second_at_lock.set()
            return super().get_startup_lock(session_id)

        def accept_smart_permission_turn(self, session_id, request_id, turn, **kwargs):
            state = super().accept_smart_permission_turn(session_id, request_id, turn, **kwargs)
            if not any(state is previous for previous in admitted):
                admitted.append(state)
            return state

        async def get_swarm_enriched_team_spec(self, **kwargs):
            spec_calls.append(kwargs["request_id"])
            if kwargs["request_id"] == "first":
                state = self.get_smart_permission_session(sid)
                assert state is not None  # Exercise real fresh/external/auto admission.
                state.close()  # Simulate the final mixed shape's ordinary fallback.
                assert state.active is False
            else:
                assert self.get_smart_permission_session(sid) is None, "ordinary producer must not rearm Smart"
            spec = SimpleNamespace(
                team_name="mixed-team", enable_swarmflow=False, agents={},
                enable_hitt=True, enable_bridge=True, external_cli_agents=["codex"],
                metadata={"team_smart_permission_fallback": kwargs["request_id"] == "first",
                          "capability_settings": deepcopy(capabilities)},
            )
            specs.append(spec)
            return spec

        async def prepare_runtime_activation(self, session_id, team_name):
            preparing.set()
            await publish_allowed.wait()
            await super().prepare_runtime_activation(session_id, team_name)

        def register_stream_task(self, session_id, task, *, generation=None):
            super().register_stream_task(session_id, task, generation=generation)
            published.set()

        async def interact(self, session_id, query, *, run_context=None):
            assert published.is_set()
            assert self.get_smart_permission_session(sid) is None
            interacted.set()
            return True, None

    manager = Manager()

    async def runner(channel_id, session_id, spec, query, **kwargs):
        starts.append(spec.team_name)
        try:
            await finish.wait()
            await manager.broadcast_event(
                session_id, {"event_type": "chat.delta", "content": "done", "role": "leader"},
            )
        finally:
            manager.clear_pending_runtime(session_id)
            manager.pop_stream_task(session_id)

    def persist_notice(*args, **kwargs):
        # Persistence must obey the same boundary as exposing the first chunk.
        assert published.is_set()
        assert manager.has_stream_task(sid)
        notices.append(kwargs["event"])

    config = deepcopy(team_helpers.get_config())
    config["permissions"] = {"enabled": True, "mode": "auto"}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.setattr("jiuwenswarm.common.team_runtime_registry.get_existing_team_manager", lambda: manager)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", Mock())
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", runner)
    monkeypatch.setattr(team_helpers, "_persist_team_notice", persist_notice)
    monkeypatch.setattr(team_helpers, "_persist_team_file_monitor_roots", lambda *args: None)
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kwargs: None)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda _: 1)
    monkeypatch.setattr(team_helpers, "_handle_team_slash_command", AsyncMock(return_value=None))

    async def submit(request_id):
        request = AgentRequest(
            session_id=sid, request_id=request_id, channel_id="web", metadata={},
            params={"mode": "team"}, user_id="owner",
        )
        turn = UserTurn("Continue this team", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
        chunks = []
        async for chunk in team_helpers.process_team_message_stream(
            request, {"query": turn.text, TEAM_USER_TURN_KEY: turn}, object(),
        ):
            if (isinstance(chunk.payload, dict)
                    and chunk.payload.get("notice_type") == "team_smart_permission_fallback"):
                assert published.is_set()
            chunks.append(chunk)
        return chunks

    first = asyncio.create_task(submit("first"))
    tasks = [first]
    try:
        await asyncio.wait_for(preparing.wait(), 5)
        assert manager.get_startup_lock(sid).locked()
        assert not published.is_set()
        assert notices == []
        assert len(admitted) == 1
        assert admitted[0].active is False
        if second_timing == "before_publication":
            second = asyncio.create_task(submit("second"))
            tasks.append(second)
            await asyncio.wait_for(second_at_lock.wait(), 5)
            assert spec_calls == ["first"]
            assert not second.done()
            assert not published.is_set()
        publish_allowed.set()
        await asyncio.wait_for(published.wait(), 5)
        # The producer exists, but the fake Runner never emits runtime_ready.
        # Empty metadata and an uninitialized session used to rearm Smart here.
        assert not manager.is_session_initialized(sid)
        assert manager.has_stream_task(sid)
        if second_timing == "after_publication":
            second = asyncio.create_task(submit("second"))
            tasks.append(second)
        await asyncio.wait_for(interacted.wait(), 5)
        assert starts == ["mixed-team"]
        assert len(admitted) == 1, "fallback must not admit a second Smart session before runtime_ready"
        assert admitted[0].active is False
        assert manager.get_smart_permission_session(sid) is None
        assert config["permissions"] == {"enabled": True, "mode": "auto"}
        assert all(spec.metadata["capability_settings"] == capabilities for spec in specs)
        assert all(spec.enable_hitt and spec.enable_bridge and spec.external_cli_agents == ["codex"]
                   for spec in specs)
        assert len(notices) == 1
        assert notices[0]["notice_type"] == "team_smart_permission_fallback"
        finish.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert all(chunks[-1].is_complete for chunks in results)
        assert not manager.get_startup_lock(sid).locked()
    finally:
        publish_allowed.set()
        finish.set()
        producer = manager.pop_stream_task(sid)
        if producer is not None:
            tasks.append(producer)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
