# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Trusted turn events, scoped trajectory access and generation cleanup."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.extensions_v2 import team_runtime as host


@pytest.mark.asyncio
async def test_native_turn_dispatch_does_not_require_memory_or_repeat_on_resume(monkeypatch):
    from openjiuwen.core.events.builtins.event_types.turn import TURN_COMPLETE, TURN_START
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.agents.swarm.providers.team_memory import TeamTurnMount

    bus = SimpleNamespace(trigger=AsyncMock())
    monkeypatch.setattr(Runner, "get_extension_bus", lambda: bus)
    active = SimpleNamespace(turn=SimpleNamespace(turn_id="turn"), task=asyncio.current_task(), turn_opened=True)
    agent = SimpleNamespace(active_round=active, card=SimpleNamespace(id="analyst"))
    ctx = SimpleNamespace(
        agent=agent, session=SimpleNamespace(get_session_id=lambda: "session"),
        inputs=SimpleNamespace(query="start", result={"result_type": "answer", "output": "done"}),
    )
    mount = TeamTurnMount(SimpleNamespace())
    await mount.before_invoke(ctx)
    active.turn_opened = False
    await mount.before_invoke(ctx)
    await mount.after_invoke(ctx)
    calls = bus.trigger.await_args_list
    assert [call.args[0].event_type for call in calls] == [TURN_START, TURN_COMPLETE]
    for call in calls:
        assert call.args[1].session_id == "session"
        assert call.args[1].agent_id == "analyst"


@pytest.mark.asyncio
async def test_revoke_releases_only_the_retired_generation(monkeypatch):
    cleanup = AsyncMock()
    monkeypatch.setattr(host, "_CLEANUP", {("team-ttse", 8): cleanup})
    await host.revoke_package("team-ttse", 7)
    cleanup.assert_not_awaited()
    await host.revoke_package("team-ttse", 8)
    await host.revoke_package("team-ttse", 8)
    cleanup.assert_awaited_once_with()


def test_capture_denies_stale_generation_and_cross_round_access(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.team import config_loader

    monkeypatch.setattr(host, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(host, "_generation", lambda package: 3)
    monkeypatch.setattr(host, "caller", lambda ops, cleanup: ("team-ttse", ops.generation))
    monkeypatch.setattr(config_loader, "resolve_team_hide_dm", lambda cfg: cfg["hidden"])
    actor = SimpleNamespace(member_name="lead", role="leader", config={"hidden": True})
    ops = SimpleNamespace(generation=3)
    event = SimpleNamespace(round_id="r", team_name="t", session_id="s")
    capture = host.open_capture("s", "t", "r")
    try:
        capture.add(actor)
        assert host.completion_resources(ops, event, None).context is actor
        messages = [{"role": "assistant", "content": "private"}]
        assert capture.filter_messages("lead", "leader", messages) == []
        actor.config["hidden"] = False
        assert capture.filter_messages("lead", "member", messages) == []
        assert capture.filter_messages("lead", "leader", messages) == messages
        with pytest.raises(PermissionError):
            capture.authorize(SimpleNamespace(generation=4), event)
        event.round_id = "other"
        with pytest.raises(PermissionError):
            capture.authorize(ops, event)
    finally:
        capture.close()
    event.round_id = "r"
    with pytest.raises(PermissionError):
        host.completion_resources(ops, event, None)


def test_same_session_agents_are_distinct_and_cross_tenant_is_denied(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.agent_runtime import get_agent_runtime

    class Actor:
        pass

    actors = {name: Actor() for name in ("leader", "analyst", "checker")}
    monkeypatch.setattr(host, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(host, "caller", lambda ops, cleanup: ("team-ttse", 1))
    monkeypatch.setattr(get_agent_runtime(), "get", lambda session, agent_id: actors[agent_id])
    for name, actor in actors.items():
        host.bind_actor(actor, SimpleNamespace(session_id="s", team_id="t", member_name=name))
    try:
        for name, actor in actors.items():
            ops = SimpleNamespace(session_context=SimpleNamespace(session_id="s", agent_id=name))
            assert host.current_actor(ops, None)[0] is actor
        monkeypatch.setattr(host, "get_agent_workspace_dir", lambda: tmp_path / "other")
        assert host.current_actor(ops, None) is None
    finally:
        for actor in actors.values():
            host.unbind_actor(actor)


def test_redact_nested_tool_content_and_hidden_reasoning():
    raw = {"reasoning_content": "hidden", "tool_calls": [{"arguments": '{"api_key":"sensitive"}'}],
           "content": "Authorization: Bearer private"}
    result = str(host._clean(raw))
    assert "hidden" not in result and "sensitive" not in result and "private" not in result


@pytest.mark.parametrize("mode, profile", [("team.work.normal", "work"), ("team.code.normal", "code")])
def test_grants_follow_tenant_and_profile(tmp_path, monkeypatch, mode, profile):
    monkeypatch.setattr(host, "_generation", lambda package: 3)
    monkeypatch.setattr(host, "get_agent_workspace_dir", lambda: tmp_path)
    grant = host.Resources(("team-ttse", 3), tmp_path, SimpleNamespace(mode=mode, config={}))
    assert Path(grant.bank_config().store_path) == tmp_path / ".ttse" / profile / "bank.json"
    monkeypatch.setattr(host, "get_agent_workspace_dir", lambda: tmp_path / "another")
    with pytest.raises(PermissionError):
        grant.bank_config()
