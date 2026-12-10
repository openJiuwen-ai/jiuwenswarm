# B_06 企业 MCP 每轮 chat 前运行时同步：修复网关条目 chat 期启用后工具不可见（MCP_GATEWAY 403 配套）

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_06 / chat-mcp-runtime-sync |
| 关联模块 | `runtime/agent_adapter/interface_deep.py`（`process_message_impl` / `_process_message_stream_impl` 两处插桩点）、`common/config.py`（`get_config`）、`common/mcp_config.py`（enabled 提取与 `McpServerConfig` 构建） |
| 日期 | 2026-12-10 |
| 关联 spec | runtime [[S_03]]（reload 路径的既有 MCP 同步契约，本修复新增每轮 chat 调用点，不改变 reload 语义） |

## 背景

云侧 MCP Gateway 扩展（ClawAgent 侧，需求方仓库）原先在进程启动期（`initialize`）调 identity
兑换 API Key：此刻无 chat 请求、无 workload access token（WAT），回落容器共享 `service`
AK/SK 被拒 403（`AgentIdentity.0001`），网关条目被丢弃（`no_valid_gateway_entry`），工具整
个生命周期不可见。模型侧 / memory 侧在 `BEFORE_CHAT_REQUEST` 钩子内取凭据（WAT 已注入），
无此问题。

配套方案 = **扩展侧 chat 时补 Key**（写 tip bag `MCP_GATEWAY_API_KEY_n` +
`set_mcp_server_enabled_in_config(name, True)` + `clear_config_cache()`）+
**jiuwenswarm 侧每轮 chat 前把 config 同步进运行时**（本修复）。

缺本修复的原因：`_refresh_stale_mcp_tool_lists`（每轮 TTL 刷新）只遍历
`_registered_mcp_server_ids`，发现不了 config 里新出现 / 新启用的 server；
`_sync_mcp_servers_for_runtime` 此前只有 reload 一个调用点。结果：Key 取到了、
config 里有条目了，工具仍然不出现。

## 契约

`process_message_impl` 与 `_process_message_stream_impl` 在工具列表构建之前（即
`_refresh_stale_mcp_tool_lists()` 之前）执行：

```python
try:
    from jiuwenswarm.common.config_provider import (
        ConfigSource,
        apply_enterprise_mcp,
        resolve_config_source,
    )

    base = get_config()
    if resolve_config_source() is ConfigSource.ENTERPRISE:
        base = apply_enterprise_mcp(base, self._enterprise_config)[0]
    await self._sync_mcp_servers_for_runtime(base, tag="agent.chat")
except Exception:
    logger.warning(... )  # 不阻塞本轮对话
```

1. **顺序**：sync 必须先于每轮 TTL 刷新；新注册的 server 在注册时自带
   list_tools，进入 ability_manager 后对本轮可见——`ProgressiveToolRail`
   的 deferred 缓存每轮 invoke 从 ability_manager 重建
   （progressive_tool_rail.py:1368），`before_model_call` 对 schema 内工具做
   活注册校验（:1416-1420）；TTL 刷新侧在远端工具列表变化时另行
   `invalidate_deferred_tool_cache()`（interface_deep.py:3633-3648）。两处
   机制各管一侧，不需要额外 force 刷新。
2. **对账基准与 create_instance/reload 同源**：`get_config()` 现取（重新解析
   `${VAR}`，经 `get_local_config`：tip bag → os.environ，扩展刚写入 tip bag
   的 Key 才能被读到；不允许传缓存快照 `_config_base_cache`）；企业策略叠加
   **按配置源分流**——`resolve_config_source() is ConfigSource.ENTERPRISE` 时
   叠加 `apply_enterprise_mcp(base, self._enterprise_config)`（企业策略对
   `mcp.servers` 是**整表替换**，可能丢弃本地条目，见
   `test_apply_enterprise_mcp.py` 的整表替换断言）；**yaml 配置源（含社区版
   与企业版强制 yaml）不叠加**——与注册侧同一判据
   （`DefaultConfigProvider.load_agent_config` 对 yaml 源返回 None，
   `resolve_agent_config` 得到 `config=base, policy=None`）。若对企业源之外
   无条件叠加，`clear_local_mcp_servers` 会在每轮 chat 摘除全部本地 server
   （CR-4 回归，回归用例
   `test_enterprise_yaml_source_keeps_local_servers_through_chat_sync`）。
   直接用裸 `get_config()` 作对账基准会让 diff 的 `to_remove` 摘掉企业模板
   注册的 server、并把被策略排除的本地 server 重新注册进来。每轮开销毫秒级
   （per-ns TTL 缓存 + 版本失效，返回共享引用，sync 内只读不改动）。
3. **幂等**：`_sync_mcp_servers_for_runtime` 为 diff 式（to_remove / to_add /
   to_check），签名比较含 `auth_headers`——Key 从占位符变为真实值会触发
   unregister + re-register，未变化的 server 不重复建连。
4. **失败不阻塞**：注册失败在 `_register_mcp_server` 内部降级为 ok=False /
   warning；sync 外层 try/except 只记 warning，对话继续。取 Key 失败时扩展
   侧保持 `enabled: false`，下一轮重试。
5. **tag**：`agent.chat`，与 `agent.reload` / `agent.{mode}` 命名对齐，供
   注册日志区分来源。

## 决策与拒绝的方案

- **openjiuwen（agent-core SDK）零改动**：sync 复用的
  `Runner.resource_mgr.add_mcp_server` / `remove_mcp_server` 是 init 与
  reload 日常使用的既有公开 API。动 openjiuwen 的既有先例是 jiuwenswarm 侧
  monkeypatch（`call_timeout_patch` / `mcp_tool_list_refresh_patch`），本修
  复连 patch 都不需要。
- **dirty 标记 / config version 优化**：拒绝先做——每轮 sync 的稳态开销是
  config 缓存读 + 内存 diff（毫秒级），真正的建连只在 diff 命中时发生一次；
  待有延迟数据再评估。
- **`MCP_TOOL_LIST_TTL_S=0` 全量每轮刷新**：仅验收期临时使用；网关工具多时
  每轮全量 list_tools 会放大首 token 延迟。

## 跨仓配套（非本仓）

扩展侧（文档所称 ClawAgent 仓库，`src/extension/mcp_gateway/`）的启动占位
（`enabled: false`）与 chat 补 Key 契约必须与本修复**同版本上线**：
jiuwenswarm 单方面上线时，扩展仍在启动期取 Key（403）、config 无条目，sync
无可同步对象；扩展侧单方面上线时（旧版 jiuwenswarm），Key 取到了但无每轮
sync，工具依旧不出现。

## 验收锚点

- 无 `api_key` 只有 provider：启动日志无 `api_key_fetch_failed` 之外的注册失败；
  首次 chat 后工具列表含网关工具，`tool_call_start` / `tool_call_end` 正常。
- 第二次 chat：不重复建连、不重复注册。
- 取 Key 失败：对话不阻塞；下一轮重试成功后工具出现。
- 多租户：扩展写 tip bag 的 ns 必须与 adapter 读 `get_config()` 的 ns 一致
  （`clear_config_cache` 按 ns 失效），否则 `${VAR}` 解析不到、header 仍是
  占位符。

## 测试

`tests/unit_tests/agentserver/test_deep_adapter_chat_mcp_sync.py`：
invoke / stream 两路径的 sync-before-refresh 顺序与入参契约（企业合并快照身份
断言 + `tag="agent.chat"`）、企业模板 server 不被 to_remove 摘除、以及
invoke / stream 两路径的 sync 抛异常不阻塞对话。
