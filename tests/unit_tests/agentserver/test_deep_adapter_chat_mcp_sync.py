"""MCP_GATEWAY chat 补 Key 落地契约：每轮 chat 开工前必须先把 config 里
新增/变更的 enabled MCP server 同步进运行时，再做 TTL 工具列表刷新。

背景：``_refresh_stale_mcp_tool_lists`` 只遍历 ``_registered_mcp_server_ids``，
发现不了 config 里新出现/新启用的 server。BEFORE_CHAT_REQUEST 扩展
（MCP_GATEWAY）在 chat 时才取 Key 并把网关条目 enabled 置 true——若
``process_message_impl`` / ``_process_message_stream_impl`` 不先做一次
运行时同步，网关工具永远不可见。

契约（对应 interface_deep 两处插桩点）：
1. sync 先于 refresh；对账基准必须与 create_instance/reload 同源——
   ``get_config()`` 现取（tip bag 新值可解析），并按配置源分流：企业配置源
   叠加企业 MCP 策略（整表替换），yaml 配置源与注册侧一致不叠加，tag 固定
   ``"agent.chat"``。
2. sync 抛异常不得阻塞本轮对话（invoke / stream 两路径均不向上抛）。
"""

from __future__ import annotations

from types import SimpleNamespace
import pytest

import jiuwenswarm.common.config_provider as config_provider
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import interface_deep

_STOP_AFTER_REFRESH = "stop-after-refresh"


class _StopAfterRefresh(KeyError):
    """流程哨兵：在 refresh 之后的第一个下游调用处停下，避免驱动整轮对话。"""


def _raise_stop(_inputs) -> None:
    raise _StopAfterRefresh(_STOP_AFTER_REFRESH)


class _CallRecorder:
    """按序记录 sync / refresh / register / unregister 调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object, str | None]] = []

    async def sync(self, config_base, *, tag: str = "agent.reload") -> None:
        self.calls.append(("sync", config_base, tag))

    async def refresh(self) -> None:
        self.calls.append(("refresh", None, None))

    async def register(self, cfg, *, tag: str = "agent.reload") -> bool:
        self.calls.append(("register", cfg, tag))
        return True

    async def unregister(self, server_id: str) -> None:
        self.calls.append(("unregister", server_id, None))

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


def _make_chat_sync_adapter(monkeypatch: pytest.MonkeyPatch):
    """最小化构造：session-scoped 适配器走到插桩点即被哨兵拦截。"""
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(get_context_usage=lambda **_kwargs: {})
    adapter._is_session_scoped_adapter = True
    adapter._deepresearch_rewrite_tx_uncertain = False
    adapter._config_cache = {}
    adapter._config_base_cache = {}
    adapter._runtime_prompt_rail = None
    adapter._project_dir = None
    adapter._workspace_dir = None
    adapter._enterprise_config = None
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_should_bind_steering_request", lambda _r, _i: False)
    # 哨兵：refresh 之后的第一个下游调用即停，后续对话机制不参与本契约。
    monkeypatch.setattr(adapter, "_inject_extension_config_into_inputs", _raise_stop)
    return adapter


def _chat_request() -> AgentRequest:
    return AgentRequest(
        request_id="chat-mcp-sync",
        channel_id="web",
        session_id="chat-mcp-sync-session",
        params={"query": "test", "mode": "agent"},
        metadata={},
    )


@pytest.mark.asyncio
async def test_process_message_impl_syncs_mcp_config_before_tool_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 显式锚定 yaml 源：无论宿主环境 edition 如何，基准都是裸 get_config()。
    monkeypatch.setenv("JIUWENSWARM_CONFIG_SOURCE", "yaml")
    adapter = _make_chat_sync_adapter(monkeypatch)
    fresh_config: dict = {"mcp": {"servers": []}}
    monkeypatch.setattr(interface_deep, "get_config", lambda: fresh_config)
    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", recorder.sync)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)

    with pytest.raises(_StopAfterRefresh):
        await adapter.process_message_impl(_chat_request(), {"query": "test"})

    assert recorder.names() == ["sync", "refresh"]
    # 非企业版 apply_enterprise_mcp 原样返回 base：sync 收到的就是现取快照。
    assert recorder.calls[0][1] is fresh_config
    assert recorder.calls[0][2] == "agent.chat"


@pytest.mark.asyncio
async def test_process_message_impl_syncs_enterprise_merged_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对账基准必须过企业策略合并：企业模板 mcp.servers 整表替换后作为 desired。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_CONFIG_SOURCE", "enterprise")
    adapter = _make_chat_sync_adapter(monkeypatch)
    fresh_config: dict = {"mcp": {"servers": [{"name": "local-only", "enabled": True}]}}
    merged_config: dict = {"mcp": {"servers": [{"name": "ent-template", "enabled": True}]}}
    loaded_policy = SimpleNamespace(mcp=[{"name": "ent-template"}])
    adapter._enterprise_config = loaded_policy

    seen_args: dict = {}

    def _fake_apply_enterprise_mcp(base, loaded):
        seen_args["base"] = base
        seen_args["loaded"] = loaded
        return merged_config, True

    monkeypatch.setattr(interface_deep, "get_config", lambda: fresh_config)
    monkeypatch.setattr(
        config_provider, "apply_enterprise_mcp", _fake_apply_enterprise_mcp
    )
    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", recorder.sync)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)

    with pytest.raises(_StopAfterRefresh):
        await adapter.process_message_impl(_chat_request(), {"query": "test"})

    assert recorder.names() == ["sync", "refresh"]
    # sync 收到的是「企业策略合并后」的快照，而不是裸 get_config()。
    assert seen_args["base"] is fresh_config
    assert seen_args["loaded"] is loaded_policy
    assert recorder.calls[0][1] is merged_config
    assert recorder.calls[0][2] == "agent.chat"


@pytest.mark.asyncio
async def test_enterprise_template_servers_survive_chat_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """企业模板 server 在合并快照里 enabled 时，per-chat sync 不得触发 to_remove。"""
    adapter = _make_chat_sync_adapter(monkeypatch)
    entry = {
        "name": "ent-template",
        "transport": "streamable-http",
        "url": "http://ent.test/mcp",
        "enabled": True,
    }
    merged_config = {"mcp": {"servers": [entry]}}
    cfg = adapter._build_mcp_server_config(entry)
    assert cfg is not None
    adapter._registered_mcp_server_ids = {str(getattr(cfg, "server_id"))}
    adapter._registered_mcp_servers = {str(getattr(cfg, "server_id")): cfg}

    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_unregister_mcp_server", recorder.unregister)
    monkeypatch.setattr(adapter, "_register_mcp_server", recorder.register)

    await adapter._sync_mcp_servers_for_runtime(merged_config, tag="agent.chat")

    assert recorder.names() == []  # 签名一致：不 unregister、不重复 register


@pytest.mark.asyncio
async def test_enterprise_yaml_source_keeps_local_servers_through_chat_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CR-4 回归：企业版 + yaml 配置源时，注册侧不做企业策略合并
    （resolve_agent_config 返回 base），chat 期 sync 必须用同一判据——
    已注册本地 server 不得被叠加策略后的 to_remove 摘除。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_CONFIG_SOURCE", "yaml")
    adapter = _make_chat_sync_adapter(monkeypatch)
    entry = {
        "name": "local-svc",
        "transport": "streamable-http",
        "url": "http://local.test/mcp",
        "enabled": True,
    }
    base_config: dict = {"mcp": {"servers": [entry]}}
    monkeypatch.setattr(interface_deep, "get_config", lambda: base_config)
    cfg = adapter._build_mcp_server_config(entry)
    assert cfg is not None
    server_id = str(getattr(cfg, "server_id"))
    adapter._registered_mcp_server_ids = {server_id}
    adapter._registered_mcp_servers = {server_id: cfg}

    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_unregister_mcp_server", recorder.unregister)
    monkeypatch.setattr(adapter, "_register_mcp_server", recorder.register)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)

    with pytest.raises(_StopAfterRefresh):
        await adapter.process_message_impl(_chat_request(), {"query": "test"})

    # 对账基准与注册侧同源（yaml 源 = 裸 base）：本地条目仍在、不摘除、不重注册。
    assert recorder.names() == ["refresh"]
    assert server_id in adapter._registered_mcp_servers


@pytest.mark.asyncio
async def test_process_message_stream_impl_syncs_mcp_config_before_tool_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 显式锚定 yaml 源：无论宿主环境 edition 如何，基准都是裸 get_config()。
    monkeypatch.setenv("JIUWENSWARM_CONFIG_SOURCE", "yaml")
    adapter = _make_chat_sync_adapter(monkeypatch)
    fresh_config: dict = {"mcp": {"servers": []}}
    monkeypatch.setattr(interface_deep, "get_config", lambda: fresh_config)
    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", recorder.sync)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)

    with pytest.raises(_StopAfterRefresh):
        async for _chunk in adapter.process_message_stream_impl(
            _chat_request(), {"query": "test"}
        ):
            pass

    assert recorder.names() == ["sync", "refresh"]
    assert recorder.calls[0][1] is fresh_config
    assert recorder.calls[0][2] == "agent.chat"


@pytest.mark.asyncio
async def test_process_message_impl_survives_mcp_sync_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sync 抛异常只记 warning：流程继续走到 refresh（KeyError 哨兵证明未在中途逃逸）。"""
    adapter = _make_chat_sync_adapter(monkeypatch)

    async def _boom(_config_base, *, tag: str = "agent.reload") -> None:
        raise RuntimeError("identity 403: AgentIdentity.0001")

    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", _boom)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)

    with pytest.raises(_StopAfterRefresh):
        await adapter.process_message_impl(_chat_request(), {"query": "test"})

    assert recorder.names() == ["refresh"]


@pytest.mark.asyncio
async def test_process_message_stream_impl_survives_mcp_sync_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式插桩点与 invoke 是两处独立代码：异常同样只记 warning，不得中断流。"""
    adapter = _make_chat_sync_adapter(monkeypatch)

    async def _boom(_config_base, *, tag: str = "agent.reload") -> None:
        raise RuntimeError("identity 403: AgentIdentity.0001")

    recorder = _CallRecorder()
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", _boom)
    monkeypatch.setattr(adapter, "_refresh_stale_mcp_tool_lists", recorder.refresh)
    monkeypatch.setattr(adapter, "_inject_extension_config_into_inputs", _raise_stop)

    with pytest.raises(_StopAfterRefresh):
        async for _chunk in adapter.process_message_stream_impl(
            _chat_request(), {"query": "test"}
        ):
            pass

    assert recorder.names() == ["refresh"]
