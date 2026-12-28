# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""chat prep（锁外连接器发现）单元测试。

覆盖：指纹去重、单任务超时降级、总预算取消、interrupt 取消（任务取消 +
中断纪元两条路径）、stash 消费（含配置漂移防御）、prep 开关与降级。
对应修复：BUG20261224447158 —— 会话 MCP 生命周期锁被请求级连接器发现长期
占用（~100 连接器 ≈169s），同会话重试被 jiuwen_session_busy 误伤。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import jiuwenswarm.common.mcp_config as mcp_config
from jiuwenswarm.common.mcp_config import (
    CHAT_DISCOVERY_STATUS_INTERRUPTED,
    CHAT_DISCOVERY_STATUS_OK,
    CHAT_DISCOVERY_STATUS_TIMEOUT,
    ChatConnectorDiscoveryOutcome,
    chat_connector_discovery_fingerprint,
    chat_discovery_prep_enabled,
    chat_discovery_settings,
    drain_request_mcp_connector_discovery,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.adapter_types import _RequestMcpToolBuffers
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    _mcp_registry_chat_error_code,
)


# ---------------------------------------------------------------------------
# 测试基建
# ---------------------------------------------------------------------------

def _remote_config(url: str = "https://mcp.example.com/mcp", **extra: object) -> dict:
    config = {"type": "streamable-http", "url": url}
    config.update(extra)
    return config


def _install_fake_discovery(monkeypatch: pytest.MonkeyPatch, calls: list[str], **behaviors) -> None:
    """同时替换 mcp_config 与 interface_deep 两个命名空间的发现入口，保证
    「prep 消费 stash、不再二次发现」的断言可信。"""
    hang_names = set(behaviors.get("hang_names", ()))
    fail_names = set(behaviors.get("fail_names", ()))
    delay = float(behaviors.get("delay", 0.0) or 0.0)

    async def fake_list(server_name: str, config, *, _worker=None):  # noqa: ANN001
        calls.append(server_name)
        if server_name in hang_names:
            await asyncio.Event().wait()
        if delay:
            await asyncio.sleep(delay)
        if server_name in fail_names:
            raise RuntimeError(f"boom {server_name}")
        return (
            [{"name": f"{server_name}_tool", "description": "", "input_params": {}}],
            {"_mcp_client_type": "streamable-http", "server_name": server_name},
        )

    monkeypatch.setattr(mcp_config, "list_request_mcp_server_tools", fake_list)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.list_request_mcp_server_tools",
        fake_list,
    )


def _hermetic_remote_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """去重成员的离线 params 推导：替换 create_mcp_tool / SSRF 校验，保持测试
    不出网。server_cfg 的 server_name 留空，让 connect_params 回退到入参名。"""

    def fake_create_mcp_tool(_raw: str):
        return SimpleNamespace(
            client_type="streamable-http",
            params={"url": "https://mcp.example.com/mcp"},
            server_name="",
            server_id="srv-1",
            server_path="https://mcp.example.com/mcp",
            auth_headers={},
            auth_query_params={},
            auth=None,
        )

    monkeypatch.setattr(mcp_config, "create_mcp_tool", fake_create_mcp_tool)
    monkeypatch.setattr(
        mcp_config, "_validate_request_scoped_remote_mcp", lambda name, cfg: None,
    )


def _make_adapter(**state: object) -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    state.setdefault("_sessions_awaiting_tool_permission", set())
    state.setdefault("_skill_enabled_version", 0)
    state.setdefault("_session_skill_versions", {})
    state.setdefault("_session_skill_refresh_failures", {})
    state.setdefault("_session_agent_tasks", {})
    state.setdefault("_session_interrupt_epoch", {})
    state.setdefault("_prepared_connector_discovery", {})
    state.setdefault("_startup_config_base", {})
    for name, value in state.items():
        setattr(adapter, name, value)
    return adapter


def _request(request_id: str, session_id: str, servers: dict | None = None) -> SimpleNamespace:
    params: dict = {}
    if servers is not None:
        params["request_mcp_servers"] = {"mcpServers": servers}
    return SimpleNamespace(request_id=request_id, session_id=session_id, params=params)


# ---------------------------------------------------------------------------
# 指纹与设置
# ---------------------------------------------------------------------------

def test_chat_connector_discovery_fingerprint_rules() -> None:
    base = _remote_config()
    # 完全相同的配置 → 同指纹
    assert chat_connector_discovery_fingerprint(base) == chat_connector_discovery_fingerprint(_remote_config())
    # 仅 name / timeout_s 不同 → 同指纹（不影响 tool schema）
    assert chat_connector_discovery_fingerprint(base) == chat_connector_discovery_fingerprint(
        {**base, "name": "other", "timeout_s": 999},
    )
    # URL 不同 → 不同指纹
    assert chat_connector_discovery_fingerprint(base) != chat_connector_discovery_fingerprint(
        _remote_config(url="https://other.example.com/mcp"),
    )
    # tool_filter 不同 → 不同指纹（过滤结果不同，不能共享 schema）
    assert chat_connector_discovery_fingerprint(base) != chat_connector_discovery_fingerprint(
        {**base, "tool_filter": ["x"]},
    )


def test_chat_discovery_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S", raising=False)
    monkeypatch.delenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_BUDGET_S", raising=False)
    monkeypatch.delenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_CONCURRENCY", raising=False)
    settings = chat_discovery_settings()
    assert settings["remote_timeout_s"] == 45.0
    assert settings["budget_s"] == 90.0
    assert settings["concurrency"] == 6
    assert settings["dedup"] is True

    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S", "7")
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_CONCURRENCY", "99")
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_DEDUP", "0")
    settings = chat_discovery_settings()
    assert settings["remote_timeout_s"] == 7.0
    assert settings["concurrency"] == 12  # 上限钳制
    assert settings["dedup"] is False


def test_chat_discovery_prep_enabled_default_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OFFICE_CLAW_MCP_CHAT_PREPARE", raising=False)
    assert chat_discovery_prep_enabled() is True
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_PREPARE", "0")
    assert chat_discovery_prep_enabled() is False


# ---------------------------------------------------------------------------
# drain：并行 / 去重 / 超时 / 预算 / 中断
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_drain_dedup_shares_representative_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    _hermetic_remote_parsing(monkeypatch)
    request = _request("req-d", "sess-d")
    servers = {
        "deepwiki": _remote_config(),
        "deepwiki2": _remote_config(),
        "deepwiki3": _remote_config(),
        "microsoft_learn": _remote_config(url="https://learn.example.com/mcp"),
    }
    outcomes = await drain_request_mcp_connector_discovery(request, servers)
    # 三个同指纹副本只发现一次
    assert sorted(calls) == ["deepwiki", "microsoft_learn"]
    assert all(outcome.status == CHAT_DISCOVERY_STATUS_OK for outcome in outcomes.values())
    # 成员复用代表的 tool schema
    assert outcomes["deepwiki2"].tool_defs == outcomes["deepwiki"].tool_defs
    assert outcomes["deepwiki3"].tool_defs == outcomes["deepwiki"].tool_defs
    # params 各自推导（server_name/auth 不共用）
    assert outcomes["deepwiki2"].params["server_name"] == "deepwiki2"
    assert outcomes["deepwiki2"].params is not outcomes["deepwiki"].params
    assert outcomes["microsoft_learn"].params["server_name"] == "microsoft_learn"


@pytest.mark.asyncio
async def test_drain_timeout_degrades_connector(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls, hang_names={"slow"})
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S", "0.2")
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_BUDGET_S", "2")
    request = _request("req-t", "sess-t")
    outcomes = await asyncio.wait_for(drain_request_mcp_connector_discovery(
        request,
        {"slow": _remote_config(), "fast": _remote_config(url="https://fast.example.com/mcp")},
    ), timeout=10)
    assert outcomes["slow"].status == CHAT_DISCOVERY_STATUS_TIMEOUT
    assert "timed out" in outcomes["slow"].error
    assert outcomes["fast"].status == CHAT_DISCOVERY_STATUS_OK


@pytest.mark.asyncio
async def test_drain_budget_cancels_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls, hang_names={"hungry"})
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_BUDGET_S", "0.3")
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S", "30")
    outcomes = await asyncio.wait_for(drain_request_mcp_connector_discovery(
        _request("req-b", "sess-b"),
        {"hungry": _remote_config()},
    ), timeout=5)
    assert outcomes["hungry"].status == CHAT_DISCOVERY_STATUS_TIMEOUT


@pytest.mark.asyncio
async def test_drain_interrupted_when_tasks_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    registered: list[asyncio.Task] = []
    _install_fake_discovery(monkeypatch, calls, hang_names={"a", "b"})

    def register(tasks) -> None:
        registered.extend(tasks)

    request = _request("req-i", "sess-i")
    drain_task = asyncio.create_task(drain_request_mcp_connector_discovery(
        request,
        {"a": _remote_config(), "b": _remote_config(url="https://b.example.com/mcp")},
        register_tasks=register,
    ))
    await asyncio.sleep(0.05)
    assert len(registered) == 2
    for task in registered:
        task.cancel()
    outcomes = await asyncio.wait_for(drain_task, timeout=3)
    assert all(outcome.status == CHAT_DISCOVERY_STATUS_INTERRUPTED for outcome in outcomes.values())


@pytest.mark.asyncio
async def test_drain_reuse_skips_stale_prefetch_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """检视回归：prefetch 快照 config 与 prep configs 不一致时不得复用（与
    take_request_mcp_discovery 的守卫对齐），过期发现结果不得记为新配置的
    prep outcome——否则过期 tool schema/auth 被静默装载。"""
    calls: list[tuple[str, str]] = []

    async def fake_list(server_name: str, config, *, _worker=None):  # noqa: ANN001
        url = str(config.get("url") or "")
        marker = "stale_tool" if "old.example.com" in url else f"{server_name}_fresh_tool"
        calls.append((server_name, url))
        return (
            [{"name": marker, "description": "", "input_params": {}}],
            {"_mcp_client_type": "streamable-http", "server_name": server_name, "url": url},
        )

    monkeypatch.setattr(mcp_config, "list_request_mcp_server_tools", fake_list)
    _hermetic_remote_parsing(monkeypatch)

    request = _request("req-s", "sess-s")
    stale_cfg = _remote_config(url="https://old.example.com/mcp")
    fresh_cfg = _remote_config()
    scope = mcp_config._DiscoveryScope(request_id="req-s")
    entry_task = asyncio.create_task(mcp_config.list_request_mcp_server_tools("deepwiki", stale_cfg))
    scope.pending[("req-s", "deepwiki")] = mcp_config._RequestDiscovery(
        config=dict(stale_cfg), task=entry_task, worker=mcp_config._PooledMcpWorker("deepwiki"),
    )
    token = mcp_config._request_discovery.set(scope)
    try:
        outcomes = await asyncio.wait_for(drain_request_mcp_connector_discovery(
            request, {"deepwiki": fresh_cfg},
        ), timeout=5)
    finally:
        mcp_config._request_discovery.reset(token)

    # 过期预取与现场重发现各调用一次；结果必须来自 fresh 配置的发现
    assert ("deepwiki", "https://old.example.com/mcp") in calls
    assert ("deepwiki", "https://mcp.example.com/mcp") in calls
    outcome = outcomes["deepwiki"]
    assert isinstance(outcome, ChatConnectorDiscoveryOutcome)
    assert outcome.status == CHAT_DISCOVERY_STATUS_OK
    assert outcome.tool_defs == [{"name": "deepwiki_fresh_tool", "description": "", "input_params": {}}]
    assert "stale_tool" not in [t["name"] for t in outcome.tool_defs]
    # 过期预取条目未被消费（随请求收尾 close 清理）
    assert scope.pending[("req-s", "deepwiki")].consumed is False


@pytest.mark.asyncio
async def test_drain_empty_configs_is_noop() -> None:
    outcomes = await drain_request_mcp_connector_discovery(
        _request("req-e", "sess-e"), {},
    )
    assert outcomes == {}


@pytest.mark.asyncio
async def test_drain_reuses_inflight_prefetch_tuple_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """CR-001 回归：prefetch in-flight 任务成功返回 (tool_defs, params) 二元组，
    drain 必须归一化为 outcome（旧实现直接 await 原样入 outcomes，尾部
    outcome.status 抛 AttributeError 打穿 chat 请求）。"""
    calls: list[str] = []

    async def fake_list(server_name: str, config, *, _worker=None):  # noqa: ANN001
        calls.append(server_name)
        await asyncio.sleep(0.05)  # 保持 in-flight，drain 走 reuse 路径
        return (
            [{"name": f"{server_name}_tool", "description": "", "input_params": {}}],
            {"_mcp_client_type": "streamable-http", "server_name": server_name},
        )

    monkeypatch.setattr(mcp_config, "list_request_mcp_server_tools", fake_list)
    _hermetic_remote_parsing(monkeypatch)

    request = _request("req-r", "sess-r")
    cfg = _remote_config()
    scope = mcp_config._DiscoveryScope(request_id="req-r")
    worker = mcp_config._PooledMcpWorker("deepwiki")
    entry_task = asyncio.create_task(mcp_config.list_request_mcp_server_tools("deepwiki", cfg))
    scope.pending[("req-r", "deepwiki")] = mcp_config._RequestDiscovery(
        config=dict(cfg), task=entry_task, worker=worker,
    )
    token = mcp_config._request_discovery.set(scope)
    try:
        outcomes = await asyncio.wait_for(drain_request_mcp_connector_discovery(
            request, {"deepwiki": cfg},
        ), timeout=5)
    finally:
        mcp_config._request_discovery.reset(token)

    assert calls == ["deepwiki"]  # 复用 prefetch 任务，不重复建连
    outcome = outcomes["deepwiki"]
    assert isinstance(outcome, ChatConnectorDiscoveryOutcome)
    assert outcome.status == CHAT_DISCOVERY_STATUS_OK
    assert outcome.tool_defs == [{"name": "deepwiki_tool", "description": "", "input_params": {}}]
    entry = scope.pending[("req-r", "deepwiki")]
    assert entry.consumed is True  # 成功后标记 consumed（worker 可在 invoke 时转移）


@pytest.mark.asyncio
async def test_drain_cancels_stragglers_on_own_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """检视意见：drain 自身被取消时，finally 取消并回收所有未完成任务，
    不留孤儿任务脱管于会话中断注册表。"""
    registered: list[asyncio.Task] = []
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls, hang_names={"hung"})
    request = _request("req-o", "sess-o")
    drain_task = asyncio.create_task(drain_request_mcp_connector_discovery(
        request, {"hung": _remote_config()}, register_tasks=registered.extend,
    ))
    await asyncio.sleep(0.05)
    drain_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(drain_task, timeout=3)
    assert registered and all(task.done() for task in registered)
    assert any(task.cancelled() for task in registered)


# ---------------------------------------------------------------------------
# adapter：prep 暂存 / 消费 / 中断 / 开关
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_prepare_stashes_and_dedups(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    _hermetic_remote_parsing(monkeypatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_enterprise", lambda: False,
    )
    adapter = _make_adapter()
    request = _request("req-p", "sess-p", servers={
        "qiyuesuo": _remote_config(),
        "qiyuesuo_copy": _remote_config(),
    })
    assert await adapter.prepare_request_mcp_connector_discovery(request) is True
    # 两个连接器都进 stash（消费由锁内注册完成）
    assert set(name for _rid, name in adapter._prepared_connector_discovery) == {
        "qiyuesuo", "qiyuesuo_copy",
    }
    # 去重：副本不重复发现
    assert sorted(calls) == ["qiyuesuo"]
    # 消费语义：pop 一次有值，再 pop 为 None
    outcome = adapter._pop_prepared_connector_discovery("req-p", "qiyuesuo", _remote_config())
    assert outcome is not None and outcome.status == CHAT_DISCOVERY_STATUS_OK
    assert adapter._pop_prepared_connector_discovery("req-p", "qiyuesuo", _remote_config()) is None


@pytest.mark.asyncio
async def test_prepare_disabled_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    monkeypatch.setenv("OFFICE_CLAW_MCP_CHAT_PREPARE", "0")
    adapter = _make_adapter()
    request = _request("req-off", "sess-off", servers={"a": _remote_config()})
    assert await adapter.prepare_request_mcp_connector_discovery(request) is True
    assert adapter._prepared_connector_discovery == {}
    assert calls == []


@pytest.mark.asyncio
async def test_prepare_degrades_to_true_when_drain_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """检视意见：prep 任何异常（含 drain 内部未消化的异常）都降级为「未准备」，
    锁内走既有发现路径，本轮不失败；半途 stash 与已注册发现任务一并清理。"""

    async def exploding_drain(request, server_configs, **kwargs):  # noqa: ANN001
        raise RuntimeError("drain exploded")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.drain_request_mcp_connector_discovery",
        exploding_drain,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_enterprise", lambda: False,
    )
    adapter = _make_adapter()
    request = _request("req-f", "sess-f", servers={"a": _remote_config()})
    assert await adapter.prepare_request_mcp_connector_discovery(request) is True
    assert adapter._prepared_connector_discovery == {}  # 半途 stash 清理
    assert adapter._session_agent_tasks.get("sess-f") in (None, set())  # 任务注销


@pytest.mark.asyncio
async def test_prepare_interrupted_by_task_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls, hang_names={"hung"})
    adapter = _make_adapter()
    request = _request("req-y", "sess-y", servers={"hung": _remote_config()})
    prep_task = asyncio.create_task(adapter.prepare_request_mcp_connector_discovery(request))
    await asyncio.sleep(0.05)
    # 模拟 _cancel_session_agent_tasks：直接取消注册表里的发现任务
    for task in list(adapter._session_agent_tasks.get("sess-y", set())):
        task.cancel()
    assert await asyncio.wait_for(prep_task, timeout=3) is False
    # 任务注销：会话任务注册表清空
    assert adapter._session_agent_tasks.get("sess-y") in (None, set())


@pytest.mark.asyncio
async def test_prepare_interrupted_by_epoch_bump(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    # delay=0.2：发现会完成（非挂起），但完成晚于 epoch bump——覆盖「发现已完成、
    # 无可取消任务」的窄竞态窗，epoch 对比在 drain 结束后捕获中断。
    _install_fake_discovery(monkeypatch, calls, delay=0.2)
    adapter = _make_adapter()
    request = _request("req-x", "sess-x", servers={"slow-ok": _remote_config()})
    prep_task = asyncio.create_task(adapter.prepare_request_mcp_connector_discovery(request))
    await asyncio.sleep(0.05)
    # 模拟 interrupt：仅纪元 +1（覆盖「发现已完成、无可取消任务」的窄竞态窗）；
    # drain 随后完成，epoch 对比捕获中断。
    adapter._session_interrupt_epoch["sess-x"] = adapter._session_interrupt_epoch.get("sess-x", 0) + 1
    assert await asyncio.wait_for(prep_task, timeout=3) is False


@pytest.mark.asyncio
async def test_prepare_no_connectors_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    adapter = _make_adapter()
    request = _request("req-n", "sess-n")
    assert await adapter.prepare_request_mcp_connector_discovery(request) is True
    assert calls == []
    assert adapter._prepared_connector_discovery == {}


# ---------------------------------------------------------------------------
# 锁内消费：stash 命中不二次发现 / 超时降级 / 配置漂移防御
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_append_consumes_prepared_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    adapter = _make_adapter()
    request = _request("req-a", "sess-a")
    adapter._prepared_connector_discovery[("req-a", "bad")] = (
        ChatConnectorDiscoveryOutcome(CHAT_DISCOVERY_STATUS_TIMEOUT, error="timed out"),
        _remote_config(),
    )
    buffers = _RequestMcpToolBuffers()
    invocation_id = await adapter._append_request_mcp_server_tools(
        request, {"bad": _remote_config()}, buffers, "",
    )
    assert invocation_id == ""
    assert buffers.unavailable_connectors["bad"] == mcp_config.CONNECTOR_DISCOVERY_TIMEOUT
    assert calls == []  # 不再触发二次发现（避免退化回锁内长等待）
    assert buffers.pending_tools == []


@pytest.mark.asyncio
async def test_append_stages_prepared_ok_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    adapter = _make_adapter()
    # 阴影改名不属于本测试范围：以恒等替换绕开 built-in 名称表依赖。
    adapter._resolve_shadow_safe_tool_name = lambda server_name, tool_name, buffers: tool_name
    request = _request("req-ok", "sess-ok")
    adapter._prepared_connector_discovery[("req-ok", "good")] = (
        ChatConnectorDiscoveryOutcome(
            CHAT_DISCOVERY_STATUS_OK,
            tool_defs=[{"name": "good_tool", "description": "", "input_params": {}}],
            params={"_mcp_client_type": "streamable-http", "server_name": "good"},
        ),
        _remote_config(),
    )
    buffers = _RequestMcpToolBuffers()
    await adapter._append_request_mcp_server_tools(request, {"good": _remote_config()}, buffers, "")
    assert calls == []  # 零重复发现
    assert [tool.card.name for tool, _strict in buffers.pending_tools] == ["good_tool"]
    assert buffers.tool_ids == []  # tool_ids 只在 install 阶段落账


@pytest.mark.asyncio
async def test_append_ignores_stale_prepared_config(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _install_fake_discovery(monkeypatch, calls)
    adapter = _make_adapter()
    adapter._resolve_shadow_safe_tool_name = lambda server_name, tool_name, buffers: tool_name
    request = _request("req-drift", "sess-drift")
    drifted = _remote_config(url="https://old.example.com/mcp")
    adapter._prepared_connector_discovery[("req-drift", "conn")] = (
        ChatConnectorDiscoveryOutcome(
            CHAT_DISCOVERY_STATUS_OK,
            tool_defs=[{"name": "stale_tool", "description": "", "input_params": {}}],
            params={},
        ),
        drifted,
    )
    buffers = _RequestMcpToolBuffers()
    await adapter._append_request_mcp_server_tools(request, {"conn": _remote_config()}, buffers, "")
    # 配置漂移 → 忽略 stash，回退真实发现
    assert calls == ["conn"]
    assert [tool.card.name for tool, _strict in buffers.pending_tools] == ["conn_tool"]


@pytest.mark.asyncio
async def test_discard_prepared_connector_discovery_scoped_by_request() -> None:
    adapter = _make_adapter()
    adapter._prepared_connector_discovery = {
        ("req-1", "a"): (ChatConnectorDiscoveryOutcome(CHAT_DISCOVERY_STATUS_OK), {}),
        ("req-1", "b"): (ChatConnectorDiscoveryOutcome(CHAT_DISCOVERY_STATUS_OK), {}),
        ("req-2", "c"): (ChatConnectorDiscoveryOutcome(CHAT_DISCOVERY_STATUS_OK), {}),
    }
    adapter.discard_prepared_connector_discovery("req-1")
    assert set(name for _rid, name in adapter._prepared_connector_discovery) == {"c"}


# ---------------------------------------------------------------------------
# 中断纪元与会话忙专用错误码
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stop_session_interrupt_work_bumps_epoch() -> None:
    adapter = _make_adapter(_stream_event_rail=None, _instance=None, _task_planning_rail=None)
    assert adapter._session_interrupt_epoch == {}
    await adapter._stop_session_interrupt_work("sess-z", intent="cancel")
    assert adapter._session_interrupt_epoch.get("sess-z") == 1
    await adapter._stop_session_interrupt_work("sess-z", intent="supplement")
    assert adapter._session_interrupt_epoch.get("sess-z") == 2


def test_mcp_registry_chat_error_code_mapping() -> None:
    busy = RuntimeError("会话当前繁忙或无响应：上一轮任务仍在执行，请等它结束或停止后再试（jiuwen_session_busy）")
    assert _mcp_registry_chat_error_code(busy) == "jiuwen_session_busy"
    assert _mcp_registry_chat_error_code(RuntimeError("unknown mcp server: x")) == "mcp_registry_error"
    assert _mcp_registry_chat_error_code(RuntimeError("mcp server disabled: y")) == "mcp_registry_error"
