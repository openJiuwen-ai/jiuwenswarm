# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Front configuration reads stay responsive, fresh and scoped while preparing."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.wire_codec import parse_agent_server_wire_unary

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.control import config_service as service
from jiuwenswarm.server.front import router as routes
from jiuwenswarm.server.lifecycle import Readiness


def _request(request_id="config") -> AgentRequest:
    return AgentRequest(request_id=request_id, channel_id="web", req_method=ReqMethod.CONFIG_GET, params={})


@pytest.fixture
def panel_files(tmp_path, monkeypatch):
    config, dotenv = tmp_path / "config.yaml", tmp_path / ".env"
    config.write_text("before", encoding="utf-8")
    dotenv.write_text("before", encoding="utf-8")
    monkeypatch.setattr(service, "get_config_file", lambda: config)
    monkeypatch.setattr(service, "get_env_file", lambda: dotenv)
    monkeypatch.setenv("PANEL_READ_PROBE", "before")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    return config, dotenv


@pytest.mark.asyncio
async def test_control_config_reads_keep_settings_with_a_windows_log_directory(panel_files):
    config, _ = panel_files
    config.write_text(
        "preferred_language: zh\n"
        "setup_guide:\n"
        "  enabled: false\n"
        "logging:\n"
        "  gateway:\n"
        '    dir: "D:\\logtest"\n',
        encoding="utf-8",
    )

    panel = await service.handle_config_request(_request())
    locale = await service.handle_config_request(
        AgentRequest(request_id="locale", channel_id="web", req_method=ReqMethod.LOCALE_GET_CONF, params={})
    )

    assert panel.ok and panel.payload["setup_guide_enabled"] == "false"
    assert locale.ok and locale.payload["preferred_language"] == "zh"


@pytest.mark.asyncio
async def test_first_config_request_shares_background_read_without_blocking_front(panel_files, monkeypatch):
    loop_thread = threading.get_ident()
    entered, release, joined = threading.Event(), threading.Event(), threading.Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            if not self.done():
                joined.set()
            return super().result(timeout)

    def read_panel():
        calls.append(threading.get_ident())
        assert calls[-1] != loop_thread, "blocking config read ran on the Front event loop"
        entered.set()
        assert release.wait(5)
        return {"model": "configured", "nested": {"values": []}}

    monkeypatch.setattr(service, "get_panel", read_panel)
    monkeypatch.setattr(service, "Future", ObservedFuture, raising=False)
    monkeypatch.setattr(routes, "_HANDLE_CONFIG", None)
    for name in ("_load_session_service", "_load_project_service", "_load_history_service"):
        monkeypatch.setattr(routes, name, lambda: None)
    router = routes.MethodRouter(Readiness(), object())
    router.start_control_warmup()
    request = None
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        config_socket = SimpleNamespace(send=AsyncMock())
        request = asyncio.create_task(router.dispatch(config_socket, _request(), asyncio.Lock()))
        assert await asyncio.to_thread(joined.wait, 3), "request did not join the prepared read"
        health_socket = SimpleNamespace(send=AsyncMock())
        health = AgentRequest(request_id="health", channel_id="web",
                              req_method=ReqMethod.HEALTH_CHECK_GET_CONF, params={})
        await asyncio.wait_for(router.dispatch(health_socket, health, asyncio.Lock()), .5)
        health_socket.send.assert_awaited_once()
        assert not request.done() and len(calls) == 1
        release.set()
        await request
        config_socket.send.assert_awaited_once()
        response = parse_agent_server_wire_unary(json.loads(config_socket.send.call_args.args[0]))
        assert response.ok and response.payload == {"model": "configured", "nested": {"values": []}}
        assert len(calls) == 1
    finally:
        release.set()
        if request is not None:
            await asyncio.gather(request, return_exceptions=True)
        await router.close_control_warmup()
    assert not service._PANEL_READS


@pytest.mark.asyncio
async def test_cold_config_request_reads_in_a_thread_and_preserves_response_identity(panel_files, monkeypatch):
    loop_thread = threading.get_ident()
    seen = []

    def read_panel():
        seen.append(threading.get_ident())
        return {"model": "configured"}

    monkeypatch.setattr(service, "get_panel", read_panel)
    request = _request("original-request")
    response = await service.handle_config_request(request)
    assert seen and seen[0] != loop_thread
    assert response.ok and response.payload == {"model": "configured"}
    assert response.request_id == request.request_id and response.channel_id == request.channel_id


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["environment", "config", "dotenv"])
async def test_changed_configuration_does_not_join_an_obsolete_inflight_read(panel_files, monkeypatch, changed):
    config, dotenv = panel_files
    entered, release = threading.Event(), threading.Event()

    def read_panel():
        values = (os.getenv("PANEL_READ_PROBE"), config.read_text(encoding="utf-8"),
                  dotenv.read_text(encoding="utf-8"))
        if values == ("before", "before", "before"):
            entered.set()
            assert release.wait(5)
        return {"values": values}

    monkeypatch.setattr(service, "get_panel", read_panel)
    first = asyncio.create_task(service.handle_config_request(_request("before")))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        if changed == "environment":
            monkeypatch.setenv("PANEL_READ_PROBE", "after")
        else:
            (config if changed == "config" else dotenv).write_text("after-change", encoding="utf-8")
        second = await asyncio.wait_for(service.handle_config_request(_request("after")), 2)
        assert tuple(second.payload["values"]) != ("before", "before", "before")
    finally:
        release.set()
        original = await first
    assert tuple(original.payload["values"]) == ("before", "before", "before")


@pytest.mark.asyncio
async def test_inflight_reads_are_tenant_scoped_and_response_copies_are_independent(panel_files, monkeypatch, tmp_path):
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    entered = {key: threading.Event() for key in ("alice", "bob")}
    release = threading.Event()

    def read_panel():
        key = TenantContext.current_tenant_key()
        entered[key].set()
        assert release.wait(5)
        return {"tenant": key, "nested": {"values": []}}

    async def read_as(key):
        with TenantContext.scoped(key):
            return await service.handle_config_request(_request(key))

    monkeypatch.setattr(service, "get_panel", read_panel)
    tasks = [asyncio.create_task(read_as(key)) for key in entered]
    try:
        for event in entered.values():
            assert await asyncio.to_thread(event.wait, 3)
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert [response.payload["tenant"] for response in results] == ["alice", "bob"]
    results[0].payload["nested"]["values"].append("changed")
    assert results[1].payload["nested"]["values"] == []
    assert TenantContext.current_tenant_key() is None


@pytest.mark.asyncio
async def test_failed_read_is_retried_and_cancellation_does_not_poison_following_requests(panel_files, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def read_panel():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("temporary configuration read failure")
        entered.set()
        assert release.wait(5)
        return {"nested": {"values": []}}

    monkeypatch.setattr(service, "get_panel", read_panel)
    with pytest.raises(OSError, match="temporary configuration read failure"):
        await service.handle_config_request(_request())
    cancelled = asyncio.create_task(service.handle_config_request(_request("cancelled")))
    following = None
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        following = asyncio.create_task(service.handle_config_request(_request("following")))
        release.set()
        response = await following
        response.payload["nested"]["values"].append("caller mutation")
    finally:
        release.set()
        tasks = [cancelled]
        if following is not None:
            tasks.append(following)
        await asyncio.gather(*tasks, return_exceptions=True)
    fresh = await service.handle_config_request(_request("fresh"))
    assert fresh.payload["nested"]["values"] == [] and not service._PANEL_READS


# ---------------------------------------------------------------------------
# swarmflow_allowed 权威门禁信号（config.get → Web 欢迎页开关可见性）
# ---------------------------------------------------------------------------


def _write_panel_config(config) -> None:
    config.write_text(
        "modes:\n  team:\n    jiuwen_team:\n      enable_swarmflow: false\n",
        encoding="utf-8",
    )


def _patch_swarmflow_resolve(monkeypatch, *, payload=None, error=None):
    from jiuwenswarm.enterprise.team import swarmflow_policy

    async def _resolve(request):
        if error is not None:
            raise error
        return payload

    monkeypatch.setattr(swarmflow_policy, "resolve_enterprise_swarmflow", _resolve)


def _panel_env(tmp_path, monkeypatch):
    config, dotenv = tmp_path / "config.yaml", tmp_path / ".env"
    _write_panel_config(config)
    dotenv.write_text("", encoding="utf-8")
    monkeypatch.setattr(service, "get_config_file", lambda: config)
    monkeypatch.setattr(service, "get_env_file", lambda: dotenv)
    return config, dotenv


def test_get_panel_enterprise_undelivered_policy_denies(tmp_path, monkeypatch):
    """企业部署 + 未下发策略：swarmflow_allowed fail-closed 为 false。"""
    _panel_env(tmp_path, monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, payload=None)
    payload = service.get_panel()
    assert payload["swarmflow_allowed"] == "false"


def test_get_panel_enterprise_allowed_true_passes(tmp_path, monkeypatch):
    """企业显式 allowed=true：信号为 true，欢迎页开关放行。"""
    _panel_env(tmp_path, monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, payload={"allowed": True})
    assert service.get_panel()["swarmflow_allowed"] == "true"


def test_get_panel_enterprise_allowed_false_denies(tmp_path, monkeypatch):
    """企业显式 allowed=false：信号为 false。"""
    _panel_env(tmp_path, monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, payload={"allowed": False})
    assert service.get_panel()["swarmflow_allowed"] == "false"


def test_get_panel_enterprise_resolve_error_fails_closed(tmp_path, monkeypatch):
    """企业部署策略解析异常：fail-closed 为 false，不静默放行。"""
    _panel_env(tmp_path, monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, error=RuntimeError("team_swarmflow_policy unavailable"))
    assert service.get_panel()["swarmflow_allowed"] == "false"


def test_get_panel_community_omits_gate_key(tmp_path, monkeypatch):
    """个人版（无管理面）不发 swarmflow_allowed 键：前端按缺失即放行。"""
    _panel_env(tmp_path, monkeypatch)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert "swarmflow_allowed" not in service.get_panel()


# ---------------------------------------------------------------------------
# server 层 swarmflow 门禁/缺省信号叠加（R1 禁止 common 层 import enterprise）
# ---------------------------------------------------------------------------


def _gate_channel(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(response={"ok": True, "payload": payload})


@pytest.mark.asyncio
@pytest.mark.parametrize("resolved,expected_allowed,expected_default", [
    (None, "false", None),
    ({"allowed": True}, "true", None),
    ({"allowed": False}, "false", None),
    ({"allowed": True, "default_enabled": True}, "true", "true"),
    ({"allowed": True, "default_enabled": False}, "true", "false"),
])
async def test_overlay_swarmflow_gate_states(monkeypatch, resolved, expected_allowed, expected_default):
    """企业部署：overlay 在响应 payload 上叠加 allowed/default（显式下发才发 default）。"""
    from jiuwenswarm.server.runtime.gateway_adapter import config_adapter as adapter

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, payload=resolved)
    channel = _gate_channel({"app_version": "x"})
    await adapter.overlay_swarmflow_gate(channel)
    payload = channel.response["payload"]
    assert payload["swarmflow_allowed"] == expected_allowed
    if expected_default is None:
        assert "swarmflow_default_enabled" not in payload
    else:
        assert payload["swarmflow_default_enabled"] == expected_default


@pytest.mark.asyncio
async def test_overlay_swarmflow_gate_resolve_error_fails_closed(monkeypatch):
    """企业部署解析异常：fail-closed false，不静默放行。"""
    from jiuwenswarm.server.runtime.gateway_adapter import config_adapter as adapter

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    _patch_swarmflow_resolve(monkeypatch, error=RuntimeError("team_swarmflow_policy unavailable"))
    channel = _gate_channel({"app_version": "x"})
    await adapter.overlay_swarmflow_gate(channel)
    assert channel.response["payload"]["swarmflow_allowed"] == "false"


@pytest.mark.asyncio
async def test_overlay_swarmflow_gate_community_noop(monkeypatch):
    """个人版 overlay 为 no-op：payload 不产键。"""
    from jiuwenswarm.server.runtime.gateway_adapter import config_adapter as adapter

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    channel = _gate_channel({"app_version": "x"})
    await adapter.overlay_swarmflow_gate(channel)
    assert "swarmflow_allowed" not in channel.response["payload"]


@pytest.mark.asyncio
async def test_overlay_swarmflow_gate_skips_failed_response(monkeypatch):
    """响应本身失败（ok=False）时不叠加：门禁语义只在成功 payload 上表达。"""
    from jiuwenswarm.server.runtime.gateway_adapter import config_adapter as adapter

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    channel = SimpleNamespace(response={"ok": False, "payload": {}})
    await adapter.overlay_swarmflow_gate(channel)
    assert channel.response["payload"] == {}
