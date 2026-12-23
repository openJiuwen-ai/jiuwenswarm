# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host triggers for session.start and context.usage.updated."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import jiuwenswarm.extensions_v2.assembly as extension_assembly
import jiuwenswarm.extensions_v2.event_types.context_usage as context_usage_events
import openjiuwen.core.sys_operation.cwd as cwd_module
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


@pytest.mark.asyncio
async def test_extension_session_started_uses_trusted_runtime_context(monkeypatch, tmp_path: Path) -> None:
    calls = []

    class _Manager:
        async def ensure_session_started(self, context, **kwargs):
            calls.append((context, kwargs))
            return ()

    request = SimpleNamespace(
        req_method=ReqMethod.CHAT_SEND,
        session_id="session-start",
        request_id="request-start",
        channel_id="web",
    )
    monkeypatch.setattr(extension_assembly, "get_extension_manager", lambda: _Manager())
    monkeypatch.setattr(cwd_module, "get_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(cwd_module, "get_project_root", lambda: str(tmp_path))
    fake_self = SimpleNamespace(_project_dir=str(tmp_path))

    await JiuWenSwarmDeepAdapter._ensure_extension_session_started(
        fake_self,
        request,
        {"supports_user_interaction": True},
        {"model_name": "test-model"},
    )

    assert len(calls) == 1
    context, kwargs = calls[0]
    assert context.session_id == "session-start"
    assert context.cwd == str(tmp_path)
    assert context.metadata["project_root"] == str(tmp_path)
    assert context.metadata["session_model_info"] == {"model_name": "test-model"}
    assert kwargs == {
        "request_id": "request-start",
        "channel_id": "web",
        "is_interactive": True,
        "surface": "desktop",
    }


@pytest.mark.asyncio
async def test_extension_session_started_ignores_non_chat_send(monkeypatch, tmp_path: Path) -> None:
    called = False

    class _Manager:
        async def ensure_session_started(self, *_args, **_kwargs):
            nonlocal called
            called = True
            return ()

    request = SimpleNamespace(req_method=ReqMethod.CHAT_RESUME)
    monkeypatch.setattr(extension_assembly, "get_extension_manager", lambda: _Manager())
    monkeypatch.setattr(cwd_module, "get_cwd", lambda: str(tmp_path))

    await JiuWenSwarmDeepAdapter._ensure_extension_session_started(
        SimpleNamespace(_project_dir=None),
        request,
        {},
        None,
    )

    assert called is False


def test_context_usage_notification_uses_runtime_binding(monkeypatch, tmp_path: Path) -> None:
    captured = {}

    def notify(update, **kwargs):
        captured["update"] = update
        captured["kwargs"] = kwargs
        return None

    monkeypatch.setattr(cwd_module, "get_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(cwd_module, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(context_usage_events, "notify_context_usage", notify)

    JiuWenSwarmDeepAdapter._notify_extension_context_usage(
        SimpleNamespace(_project_dir=str(tmp_path)),
        request_id="request-usage",
        session_id="session-usage",
        payload={
            "model": "test-model",
            "context_window_tokens": 200000,
            "usage_percent": 12.5,
        },
        usage_accumulator={
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "cache_tokens": 8,
        },
        summary={"cache_hit_rate": "12%"},
    )

    update = captured["update"]
    assert update.session_id == "session-usage"
    assert update.request_id == "request-usage"
    assert update.input_tokens == 100
    assert update.output_tokens == 20
    assert update.total_tokens == 120
    assert update.cache_tokens == 8
    assert update.cache_hit_rate == "12%"
    assert update.context_window_tokens == 200000
    assert update.usage_percent == 12.5
    assert update.model == "test-model"
    assert captured["kwargs"]["cwd"] == str(tmp_path)
    assert captured["kwargs"]["project_root"] == str(tmp_path)
    assert captured["kwargs"]["model_info"] is None
    assert captured["kwargs"]["context_usage"] is None
