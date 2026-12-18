from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel
from openjiuwen.core.sys_operation.cwd import get_cwd, init_cwd, set_cwd

from jiuwenswarm.extensions_v2.event_types.session_measure import SESSION_MEASURE_EVENT, register_session_measure_event
from jiuwenswarm.extensions_v2.session_measure.context_usage import notify_context_usage
from .test_session_usage_ops import _window, host, sessions


@pytest.mark.asyncio
async def test_usage_model_snapshot_is_copied_before_async_dispatch(host) -> None:
    observed = []

    async def observe(event, ops, next_handler):
        observed.append(await ops.session.model())
        return await next_handler(event)

    host.bus.register_event_handler(SESSION_MEASURE_EVENT, observe, {}, HandlerLevel.USER)
    snapshot = {
        "selection": None, "model_name": "before", "provider": "OpenAI",
        "source": "runtime", "activated": True, "api_key": "discard",
    }
    task = notify_context_usage("s1", "r1", usage={"total_tokens": 1}, context_usage=_window(), model_info=snapshot)
    assert task is not None
    snapshot["model_name"] = "after"
    await task
    assert observed == ["before"]


@pytest.mark.asyncio
async def test_core_echoes_changed_units() -> None:
    bus = ExtensionEventBus()
    register_session_measure_event(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    changed = ("context",)
    data = {
        "context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12,
        "rateLimits": [], "changed": changed,
    }
    result = await bus.trigger(Event(SESSION_MEASURE_EVENT, data))
    assert result == {"changed": changed}


@pytest.mark.asyncio
async def test_team_usage_notification_exposes_the_bound_leader_window(host) -> None:
    observed = []

    async def observe(event, ops, next_handler):
        observed.append(await ops.session.usage(breakdown="summary"))
        return await next_handler(event)

    host.bus.register_event_handler(SESSION_MEASURE_EVENT, observe, {}, HandlerLevel.USER)
    task = notify_context_usage(
        "s1", "round-1", usage={"input_tokens": 320, "output_tokens": 40, "total_tokens": 360},
        context_usage={
            "session_id": "s1",
            "request_id": "model-call-2",
            "role": "leader",
            "member_name": "owner",
            "timestamp": "2026-11-27T09:00:00Z",
            "context_window": {"limit_tokens": 1000, "input_tokens": 120},
            "parts": {},
            "measurement": {"authoritative_total": True},
        },
        team_leader=True,
    )
    assert task is not None
    await task

    assert observed == [{"context": {"window": 1000, "tokens": 120, "percent": 12}, "rateLimits": []}]


@pytest.mark.asyncio
async def test_invalid_snapshot_does_not_schedule_notification(host) -> None:
    assert notify_context_usage("s1", "r1", usage={"total_tokens": -1}) is None


@pytest.mark.asyncio
async def test_usage_notification_binds_workspace_before_scheduling(tmp_path: Path, host) -> None:
    observed = []

    async def observe(event, ops, next_handler):
        observed.append((ops.session_context.session_id, await ops.session.cwd(), await ops.session.root()))
        return await next_handler(event)

    host.bus.register_event_handler(SESSION_MEASURE_EVENT, observe, {}, HandlerLevel.USER)
    project = tmp_path / "project"
    cwd = project / "src"
    cwd.mkdir(parents=True)

    async def publish():
        init_cwd(str(project), project_root=str(project))
        set_cwd(str(cwd))
        task = notify_context_usage(
            "s1", "r1", usage={"total_tokens": 1}, context_usage=_window(),
            cwd=get_cwd(),
            project_root=str(project),
        )
        assert task is not None
        set_cwd(str(tmp_path))
        await task

    await asyncio.create_task(publish())

    assert observed == [("s1", str(cwd), str(project))]


@pytest.mark.asyncio
async def test_existing_usage_publishers_keep_missing_workspace_facts(host) -> None:
    observed = []

    async def observe(event, ops, next_handler):
        observed.append((await ops.session.cwd(), await ops.session.root()))
        return await next_handler(event)

    host.bus.register_event_handler(SESSION_MEASURE_EVENT, observe, {}, HandlerLevel.USER)
    task = notify_context_usage("s1", "r1", usage={"total_tokens": 1}, context_usage=_window())
    assert task is not None
    await task

    assert observed == [(None, None)]
