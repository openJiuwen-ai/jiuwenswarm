# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise native and explicit measurement with a real extension package."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2.event_types.context_usage import ContextUsageUpdate, notify_context_usage
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command
from .test_session_usage_ops import _save, _window, host, sessions


@pytest.fixture
async def probe(host, tmp_path):
    source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_measure"
    archive = tmp_path / "session-measure.zip"
    with ZipFile(archive, "w") as package:
        for name in ("manifest.json", "extension.py", "README.md", "README_EN.md"):
            package.write(source / name, name)
    assert (await host.manager.install([archive]))[0].status == "SUCCESS"
    return host.bus


async def _command(bus, sid="s1"):
    context = SessionContext(sid, metadata={"channel_id": "web", "user_id": "alice"})
    result = await dispatch_server_run_command(
        bus, context, command="session_measure", args="", origin=CommandOrigin(kind="composer"),
        execute=AsyncMock(side_effect=AssertionError("the plugin owns this command")), record_context=AsyncMock(),
    )
    return json.loads(result.output.text)


async def test_measure_reports_only_changes_for_the_bound_session(probe, sessions):
    first = {"role": "user", "request_id": "r1"}
    _save(sessions, "s1", [first, _window()])
    _save(sessions, "s2", [first, _window("s2")])
    # This installed reader calls usage and turns, without requesting measurement.
    queried = await probe.trigger(Event("test.statistics", {}), SessionContext("s1"))
    assert queried["turns"] == 1 and queried["usage"]["context"]["tokens"] == 120
    result = await _command(probe)
    assert result["receipt"] == {"changed": ["context", "turns"]}
    assert result["notifications"] == [{
        "context": {"tokens": 120, "window": 1000, "percent": 12},
        "turns": 1, "changed": ["context", "turns"],
    }]
    assert (await _command(probe))["receipt"] == {"changed": []}
    assert (await _command(probe, "s2"))["receipt"] == result["receipt"]

    _save(sessions, "s1", [first, _window(tokens=200)])
    assert (await _command(probe))["receipt"] == {"changed": ["context"]}
    _save(sessions, "s1", [first, {"role": "user", "request_id": "r2"}, _window(tokens=200)])
    assert (await _command(probe))["receipt"] == {"changed": ["turns"]}


async def test_each_request_reaches_usage_but_only_session_changes_notify_measure(host, probe, sessions):
    _save(sessions, "s1", [{"role": "user", "request_id": "r1"}, _window()])
    requests = []

    async def observe(event, ops, next_handler):
        requests.append(event.event_input)
        return await next_handler(event)

    probe.register_event_handler("context.usage.updated", observe, {}, HandlerLevel.BUILTIN)
    updates = [
        ContextUsageUpdate("s1", "r1", input_tokens=320, cache_tokens=80, cache_hit_rate="25.0%"),
        ContextUsageUpdate("s1", "r2", input_tokens=640, cache_tokens=80, cache_hit_rate="12.5%"),
    ]
    for update in updates:
        await notify_context_usage(update, context_usage=_window(request=update.request_id))
        # The returned task covers the per-request event. Measurement runs independently.
        await asyncio.gather(*host.measurement._tasks)

    assert requests == updates
    result = await _command(probe)
    assert result["receipt"] == {"changed": []}
    assert result["notifications"] == [{
        "context": {"tokens": 120, "window": 1000, "percent": 12},
        "turns": 1, "changed": ["context", "turns"],
    }]


async def test_missing_session_has_no_measurements(probe):
    result = await _command(probe, "missing")
    assert result["receipt"] == {"changed": []}
    assert result["notifications"] == []
