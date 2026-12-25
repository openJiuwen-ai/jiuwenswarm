# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for manual /compact responsiveness and context-usage behavior."""

from __future__ import annotations

import asyncio
import sys
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.context_engine import ContextEngine

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_ws_server as ws_server_module
from jiuwenswarm.server.handlers import commands as commands_module


def _build_compact_context(
    compress_context: Any,
    get_context_usage_event: Any,
) -> tuple[Any, AsyncMock, AsyncMock]:
    agent = SimpleNamespace(
        ensure_instance=AsyncMock(),
        compress_context=compress_context,
        get_context_usage_event=get_context_usage_event,
    )
    agent_manager = SimpleNamespace(
        get_agent_for_session_nowait=lambda **_: agent,
        get_agent=AsyncMock(return_value=agent),
    )
    send_push = AsyncMock()
    send_response = AsyncMock()
    request = AgentRequest(
        request_id="req-compact-1",
        channel_id="web",
        session_id="sess-compact-1",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )
    ctx = SimpleNamespace(
        request=request,
        services=SimpleNamespace(
            agent_manager=agent_manager,
            send_push=send_push,
        ),
        sink=SimpleNamespace(send_response=send_response),
    )
    return ctx, send_push, send_response


def _patch_compact_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []
    compact_recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        commands_module,
        "append_history_record",
        lambda **kwargs: recorded.append(kwargs),
    )
    monkeypatch.setattr(
        commands_module,
        "append_compact_history_records",
        lambda **kwargs: compact_recorded.append(kwargs),
    )
    obs_sdk = ModuleType("openjiuwen.harness.observability")
    obs_sdk.open_agent_run_span = lambda **_: None  # type: ignore[attr-defined]
    obs_sdk.close_agent_run_span = lambda *args, **kwargs: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openjiuwen.harness.observability", obs_sdk)

    obs_swarm = ModuleType("jiuwenswarm.agents.harness.agent_observability")
    obs_swarm.sync_agent_observability = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.agents.harness.agent_observability", obs_swarm)
    return recorded, compact_recorded


@pytest.mark.asyncio
async def test_handle_command_compact_busy_returns_before_processor_lock_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded, compact_recorded = _patch_compact_side_effects(monkeypatch)
    engine = ContextEngine()
    model_context = await engine.create_context(context_id="ctx-compact-busy-1")
    usage_calls = 0

    async def real_compress_context(**_: Any) -> dict[str, Any]:
        return {"result": await model_context.compress_context(), "stats": None}

    async def blocking_usage_snapshot(**_: Any) -> dict[str, Any]:
        nonlocal usage_calls
        usage_calls += 1
        # Mirrors ReactAgent.build_context_usage_snapshot -> get_context_window(),
        # which acquires the same processor lock held by active compaction.
        await model_context.get_context_window()
        return {"event_type": "context.usage", "total_tokens": 220000, "context_max": 262144}

    ctx, send_push, send_response = _build_compact_context(
        compress_context=real_compress_context,
        get_context_usage_event=blocking_usage_snapshot,
    )

    async with model_context.processor_guard("active_compaction"):
        assert model_context.processor_lock_held() is True
        await asyncio.wait_for(commands_module.handle_command_compact(ctx), timeout=0.5)
        assert model_context.processor_lock_held() is True

    assert usage_calls == 0
    send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    send_response.assert_awaited_once()
    resp = send_response.await_args.args[0]
    assert resp.ok is True
    assert resp.payload["result"] == "busy"


@pytest.mark.asyncio
async def test_handle_command_compact_failed_skips_usage_snapshot_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded, compact_recorded = _patch_compact_side_effects(monkeypatch)
    get_usage = AsyncMock()
    ctx, send_push, send_response = _build_compact_context(
        compress_context=AsyncMock(return_value={"result": "failed", "stats": None}),
        get_context_usage_event=get_usage,
    )

    await commands_module.handle_command_compact(ctx)

    get_usage.assert_not_awaited()
    send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    send_response.assert_awaited_once()
    resp = send_response.await_args.args[0]
    assert resp.ok is True
    assert resp.payload["result"] == "failed"


@pytest.mark.asyncio
async def test_handle_command_compact_records_history_and_pushes_usage_on_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded, _ = _patch_compact_side_effects(monkeypatch)
    usage_payload = {
        "event_type": "context.usage",
        "total_tokens": 40000,
        "context_max": 262144,
    }
    ctx, send_push, send_response = _build_compact_context(
        compress_context=AsyncMock(
            return_value={"result": "noop", "stats": None, "state": {"status": "noop"}}
        ),
        get_context_usage_event=AsyncMock(return_value=usage_payload),
    )

    await commands_module.handle_command_compact(ctx)

    assert len(recorded) == 1
    assert recorded[0]["event_type"] == "context.usage"
    send_push.assert_awaited_once_with({
        "channel_id": "web",
        "session_id": "sess-compact-1",
        "payload": usage_payload,
    })
    send_response.assert_awaited_once()
    resp = send_response.await_args.args[0]
    assert resp.ok is True
    assert resp.payload["result"] == "noop"


@pytest.mark.asyncio
async def test_handle_command_compact_reports_failed_state_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded, compact_recorded = _patch_compact_side_effects(monkeypatch)
    get_usage = AsyncMock()
    ctx, send_push, send_response = _build_compact_context(
        compress_context=AsyncMock(
            return_value={
                "result": "noop",
                "stats": None,
                "state": {"status": "failed", "error": "provider timeout"},
            }
        ),
        get_context_usage_event=get_usage,
    )

    await commands_module.handle_command_compact(ctx)

    get_usage.assert_not_awaited()
    send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    send_response.assert_awaited_once()
    resp = send_response.await_args.args[0]
    assert resp.ok is False
    assert resp.payload["error"] == "provider timeout"


@pytest.mark.asyncio
async def test_handle_command_compact_records_history_and_pushes_state_and_usage_on_compressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded, compact_recorded = _patch_compact_side_effects(monkeypatch)
    usage_payload = {
        "event_type": "context.usage",
        "total_tokens": 30000,
        "context_max": 262144,
    }
    ctx, send_push, send_response = _build_compact_context(
        compress_context=AsyncMock(
            return_value={
                "result": "compressed",
                "stats": {"raw_total_tokens": 200000, "total_tokens": 30000},
                "summary": "Compacted earlier rounds.",
            }
        ),
        get_context_usage_event=AsyncMock(return_value=usage_payload),
    )

    await commands_module.handle_command_compact(ctx)

    assert len(compact_recorded) == 1
    assert len(recorded) == 1
    assert recorded[0]["event_type"] == "context.usage"
    assert send_push.await_count == 2
    pushed_event_types = [call.args[0]["payload"]["event_type"] for call in send_push.await_args_list]
    assert pushed_event_types == ["context.compression_state", "context.usage"]
    send_response.assert_awaited_once()
    resp = send_response.await_args.args[0]
    assert resp.ok is True
    assert resp.payload["result"] == "compressed"


def _build_ws_server_for_compact(
    monkeypatch: pytest.MonkeyPatch,
    compress_context: Any,
    get_context_usage_event: Any,
) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], AgentRequest]:
    recorded, compact_recorded = _patch_compact_side_effects(monkeypatch)
    monkeypatch.setattr(
        ws_server_module,
        "append_history_record",
        lambda **kwargs: recorded.append(kwargs),
    )
    monkeypatch.setattr(
        ws_server_module,
        "append_compact_history_records",
        lambda **kwargs: compact_recorded.append(kwargs),
    )
    wire_sent: list[dict[str, Any]] = []

    async def fake_send_wire_payload(ws: Any, wire: dict[str, Any]) -> None:
        wire_sent.append(wire)

    monkeypatch.setattr(ws_server_module, "send_wire_payload", fake_send_wire_payload)

    agent = SimpleNamespace(
        ensure_instance=AsyncMock(),
        compress_context=compress_context,
        get_context_usage_event=get_context_usage_event,
    )
    server = object.__new__(ws_server_module.AgentWebSocketServer)
    server._agent_manager = SimpleNamespace(
        get_agent_for_session_nowait=lambda **_: agent,
        get_agent=AsyncMock(return_value=agent),
    )
    server.send_push = AsyncMock()
    request = AgentRequest(
        request_id="req-compact-ws-1",
        channel_id="web",
        session_id="sess-compact-ws-1",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )
    return server, wire_sent, recorded, compact_recorded, request


@pytest.mark.asyncio
async def test_ws_server_handle_command_compact_busy_returns_before_processor_lock_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = ContextEngine()
    model_context = await engine.create_context(context_id="ctx-compact-ws-busy-1")
    usage_calls = 0

    async def real_compress_context(**_: Any) -> dict[str, Any]:
        return {"result": await model_context.compress_context(), "stats": None}

    async def blocking_usage_snapshot(**_: Any) -> dict[str, Any]:
        nonlocal usage_calls
        usage_calls += 1
        await model_context.get_context_window()
        return {"event_type": "context.usage", "total_tokens": 220000, "context_max": 262144}

    server, wire_sent, recorded, compact_recorded, request = _build_ws_server_for_compact(
        monkeypatch,
        compress_context=real_compress_context,
        get_context_usage_event=blocking_usage_snapshot,
    )

    async with model_context.processor_guard("active_compaction"):
        assert model_context.processor_lock_held() is True
        await asyncio.wait_for(
            server._handle_command_compact(ws=object(), request=request, send_lock=asyncio.Lock()),
            timeout=0.5,
        )
        assert model_context.processor_lock_held() is True

    assert usage_calls == 0
    server.send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    assert len(wire_sent) == 1
    assert wire_sent[0]["status"] == "succeeded"
    assert wire_sent[0]["response_kind"] == "e2a.complete"
    assert wire_sent[0]["provenance"]["details"]["ok"] is True
    assert wire_sent[0]["body"]["result"]["result"] == "busy"


@pytest.mark.asyncio
async def test_ws_server_handle_command_compact_failed_skips_usage_snapshot_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_usage = AsyncMock()
    server, wire_sent, recorded, compact_recorded, request = _build_ws_server_for_compact(
        monkeypatch,
        compress_context=AsyncMock(return_value={"result": "failed", "stats": None}),
        get_context_usage_event=get_usage,
    )

    await server._handle_command_compact(ws=object(), request=request, send_lock=asyncio.Lock())

    get_usage.assert_not_awaited()
    server.send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    assert len(wire_sent) == 1
    assert wire_sent[0]["status"] == "succeeded"
    assert wire_sent[0]["response_kind"] == "e2a.complete"
    assert wire_sent[0]["provenance"]["details"]["ok"] is True
    assert wire_sent[0]["body"]["result"]["result"] == "failed"


@pytest.mark.asyncio
async def test_ws_server_handle_command_compact_reports_failed_state_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_usage = AsyncMock()
    server, wire_sent, recorded, compact_recorded, request = _build_ws_server_for_compact(
        monkeypatch,
        compress_context=AsyncMock(
            return_value={
                "result": "noop",
                "stats": None,
                "state": {"status": "failed", "error": "provider timeout"},
            }
        ),
        get_context_usage_event=get_usage,
    )

    await server._handle_command_compact(ws=object(), request=request, send_lock=asyncio.Lock())

    get_usage.assert_not_awaited()
    server.send_push.assert_not_awaited()
    assert recorded == []
    assert compact_recorded == []
    assert len(wire_sent) == 1
    assert wire_sent[0]["provenance"]["details"]["ok"] is False
    assert wire_sent[0]["body"]["message"] == "provider timeout"
    assert wire_sent[0]["body"]["details"]["error"] == "provider timeout"
