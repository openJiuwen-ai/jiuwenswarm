# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise native and explicit measurement with a real extension package."""

import asyncio
import json
from pathlib import Path
from shutil import make_archive
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.common.schema.chat_params import ChatParamsSnapshot
from jiuwenswarm.extensions_v2.event_types.context_usage import ContextUsageUpdate, notify_context_usage
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.extensions_v2.session_measure import service
from jiuwenswarm.runtime.context import chat_params_scope, current_chat_params
from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command
from jiuwenswarm.server.runtime.session import session_statistics
from .test_session_usage_ops import _save, _window, host, sessions


@pytest.fixture
async def probe(host, tmp_path):
    source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_measure"
    archive = make_archive(str(tmp_path / "session-measure"), "zip", source)
    assert (await host.manager.install([Path(archive)]))[0].status == "SUCCESS"
    return host.bus


async def _command(bus, sid="s1"):
    context = SessionContext(sid, metadata={"channel_id": "web", "user_id": "alice"})
    result = await dispatch_server_run_command(
        bus, context, command="session_measure", args="", origin=CommandOrigin(kind="composer"),
        execute=AsyncMock(), record_context=AsyncMock(),
    )
    return json.loads(result.output.text)


async def test_measure_only_reports_window_changes(probe, sessions, monkeypatch):
    first = {"role": "user", "request_id": "r1"}
    _save(sessions, "s1", [first])
    assert (await _command(probe))["receipt"] == {"changed": []}
    _save(sessions, "s1", [first, _window()])
    # A query alone must not consume the first measurement.
    await probe.trigger(Event("test.statistics", {}), SessionContext("s1"))
    history = Mock(wraps=session_statistics.open_committed_main_history)
    monkeypatch.setattr(session_statistics, "open_committed_main_history", history)
    result = await _command(probe)
    history.assert_called_once_with("s1")
    assert result["receipt"] == {"changed": ["context"]}
    assert result["notifications"] == [{
        "context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12,
        "changed": ["context"],
    }]
    history.reset_mock()
    assert (await _command(probe))["receipt"] == {"changed": []}
    history.assert_called_once_with("s1")

    _save(sessions, "s1", [first, _window(tokens=200)])
    assert (await _command(probe))["receipt"] == {"changed": ["context"]}
    _save(sessions, "s1", [first, {"role": "user", "request_id": "r2"}, _window(tokens=200)])
    result = await _command(probe)
    assert result["receipt"] == {"changed": []}
    assert len(result["notifications"]) == 2


async def test_native_measure_uses_bound_window_without_reading_history(host, probe, sessions, monkeypatch):
    # The fixture's other plugin explicitly queries turns on context.usage.updated.
    await host.manager.uninstall("statistics.reader")
    history = Mock(wraps=session_statistics.open_committed_main_history)
    monkeypatch.setattr(session_statistics, "open_committed_main_history", history)
    # The adapter has a different effective capacity from the raw 1000-token snapshot.
    _save(sessions, "s1", [{"role": "user", "request_id": "r1"}, _window(request="r2")])
    for request_id, tokens in (("r1", 320), ("r2", 640)):
        update = ContextUsageUpdate(
            "s1", request_id, input_tokens=tokens, output_tokens=40, total_tokens=tokens + 40,
            cache_tokens=80, model="main", context_window_tokens=2000, usage_percent=6.04,
        )
        await notify_context_usage(update, context_usage=_window(request=request_id))
        await asyncio.gather(*host.measurement._tasks)

    history.assert_not_called()
    result = await _command(probe)
    assert result["receipt"] == {"changed": []}
    assert result["notifications"] == [{
        "session_id": "s1", "request_id": "r1", "model": "main",
        "input_tokens": 320, "output_tokens": 40, "total_tokens": 360,
        "cache_tokens": 80, "cache_hit_rate": "25.0%",
        "context_tokens": 120, "context_window_tokens": 2000, "usage_percent": 6.04,
        "changed": ["context"],
    }]
    # A new snapshot can legitimately report the old raw capacity.
    _save(sessions, "s1", [_window(request="r3")])
    result = await _command(probe)
    assert result["receipt"] == {"changed": ["context"]}
    assert result["notifications"][-1]["context_window_tokens"] == 1000


async def test_native_percentage_without_window_snapshot(host, probe, sessions):
    _save(sessions, "s1", [{"role": "user", "request_id": "u1"}])
    for number, percent in enumerate((12, 24, 24)):
        await notify_context_usage(ContextUsageUpdate(
            "s1", f"r{number}", input_tokens=10, context_window_tokens=1000, usage_percent=percent,
        ))
        await asyncio.gather(*host.measurement._tasks)

    result = await _command(probe)
    assert [(item["usage_percent"], item["changed"]) for item in result["notifications"]] == [
        (12, ["context"]), (24, ["context"]),
    ]


async def test_native_measure_skips_reads_after_last_unsubscribe(host, probe, monkeypatch):
    assert (await host.manager.uninstall("example.session-measure")).status == "SUCCESS"
    read = AsyncMock()
    monkeypatch.setattr(service, "read_measurement", read)
    await notify_context_usage(ContextUsageUpdate("s1", "r1"), context_usage=_window())
    await asyncio.gather(*host.measurement._tasks)
    read.assert_not_awaited()


async def test_native_burst_delivers_latest_after_slow_handler(host, probe):
    entered = asyncio.Event()
    release = asyncio.Event()
    received = []

    async def observe(event, ops, next_handler):
        data = event.event_input
        if data["request_id"] == "r1":
            entered.set()
            await release.wait()
        received.append((data["request_id"], data["context_tokens"], current_chat_params.get().request_id))
        return await next_handler(event)

    probe.register_event_handler("session.measure", observe, {}, HandlerLevel.BUILTIN)
    async with asyncio.timeout(5):
        for number in (1, 2, 3):
            update = ContextUsageUpdate("s1", f"r{number}", input_tokens=10)
            with chat_params_scope(ChatParamsSnapshot(update.request_id, "s1", "web", "{}")):
                window = _window(request=update.request_id, tokens=100 * number)
                await notify_context_usage(update, context_usage=window)
            if number == 1:
                await entered.wait()
        release.set()
        await asyncio.gather(*host.measurement._tasks)

    assert received == [("r1", 100, "r1"), ("r3", 300, "r3")]
