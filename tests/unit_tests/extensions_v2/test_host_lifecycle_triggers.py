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
    assert captured["kwargs"]["model_info"]["model_name"] == "test-model"
    assert captured["kwargs"]["context_usage"] is None


def test_leader_usage_pairs_post_call_only_and_deduplicates(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _TeamLeaderRoundUsage

    observed = []

    def capture(update, **kwargs):
        observed.append((update, kwargs))

    monkeypatch.setattr(context_usage_events, "notify_context_usage", capture)
    usage = _TeamLeaderRoundUsage()
    for role, call, depth in [("leader", "a", 0), ("teammate", "b", 0), ("leader", "c", 1), ("leader", "a", 0)]:
        chunk = SimpleNamespace(role=role, source_member="chief", type="team.leader_usage", payload={
            "request_id": call, "member_name": "chief", "input_tokens": 10, "output_tokens": 5,
            "total_tokens": 15, "cache_tokens": 1,
        })
        usage.observe(chunk, None, session_id="s", request_id="round", leader_name="chief")
        chunk.type = "context.usage"
        window = {
            "event_type": "context.usage", "session_id": "s", "request_id": call, "depth": depth,
            "member_name": "chief", "team_id": "team-1",
            "context_window": {"limit_tokens": 100, "occupancy_rate": 0.1}, "phase": "post_call", "model": "live",
        }
        usage.observe(chunk, window, session_id="s", request_id="round", leader_name="chief")
    usage.finish("s", "round")
    usage.finish("s", "round")
    assert len(observed) == 1
    update, kwargs = observed[0]
    assert update.total_tokens == 15 and update.usage_percent == 10
    assert kwargs["team_leader"] and kwargs["context_usage"]["request_id"] == "a"
    assert kwargs["model_info"]["model_name"] == "live"
    assert kwargs["context_usage"]["member_name"] == "chief"
    assert kwargs["context_usage"]["team_id"] == "team-1"
    assert update.context_window_tokens == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("busy, attempts", [(True, 3), (False, 1)])
async def test_assembly_retries_only_startup_contention(tmp_path, monkeypatch, busy, attempts):
    from openjiuwen.core.common.exception.codes import StatusCode

    assembly = extension_assembly
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "_ASSEMBLY_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(assembly, "resolve_v2_enabled", lambda: True)
    for name in ("resolve_install_dir", "resolve_store_dir", "resolve_state_dir", "resolve_install_report_path"):
        monkeypatch.setattr(assembly, name, lambda: tmp_path)
    monkeypatch.setattr(assembly, "begin_system_plugin_recovery_session", lambda *_: None)
    buses = []

    async def fail(self, bus, **kwargs):
        buses.append(bus)
        if busy:
            raise assembly.ExtensionFailure(StatusCode.EXTENSION_PACKAGE_BUSY, package_id="busy")
        raise ValueError("permanent")

    monkeypatch.setattr(assembly.ExtensionManager, "init", fail)
    assert await assembly.install_extensions() is None
    assert len(set(map(id, buses))) == attempts


def test_main_usage_excludes_team_and_child_snapshots():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _is_main_context_usage

    main = {"session_id": "s", "context_window": {"limit_tokens": 100}}
    assert _is_main_context_usage(main, "s")
    assert not _is_main_context_usage(main, "other")
    assert not _is_main_context_usage(dict(main, role="leader", member_name="chief", team_id="t"), "s")
    for field in ("subagent_id", "parent_invocation_id", "delegation_id", "stream_source_id"):
        assert not _is_main_context_usage(dict(main, **{field: "child"}), "s")
