# F_09 会话级运行时资源生命周期编排与 AgentArts 云浏览器扩展

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-15 |
| 范围 | `jiuwenswarm/resources/config.yaml`、`jiuwenswarm/agents/harness/common/browser_env.py`、`jiuwenswarm/server/runtime/runtime_resource_lifecycle.py`、`jiuwenswarm/server/app_agentserver.py`、`jiuwenswarm/server/handlers/session.py`、`jiuwenswarm/agents/harness/team/team_manager.py`、`jiuwenswarm/server/runtime/agent_adapter/`、`jiuwenswarm/agents/swarm/providers/code_subagents.py`、`jiuwenswarm/extensions/loader.py`、`jiuwenswarm/extensions/agentarts_browser/` |
| 测试基线 | M1~M5 双仓单测、跨仓联调（Step 4 & Step 5）与既有回归全绿（301 真机 T09 标待验证） |
| 关联 spec | `jiuwenswarm/agents/harness/docs/specs/S_31_session-runtime-resource-and-browser-extension.md`、`S_11_subagent-creation-and-dispatch.md` |

## 背景

JiuwenSwarm 需要为 Deep、Code、Team 模式接入华为云 AgentArts 云端浏览器，实现「普通对话每会话独占 1 台、Team 每成员独占 1 台、不开启时存量本地驱动零影响、开启后故障 fail-closed 不回退本机 Chrome」，同时保留现有 `BrowserMoveStdioClient` + `@playwright/mcp` 管道及其全部基础工具、自研 helper 与页面感知能力。

## 决策

1. **三层单向解耦**：`agent-core` 仅新增纯标准库 `openjiuwen/core/foundation/runtime_resource/` 通用租约协议与 `BrowserInstanceConfig` 3 个通用字段；`jiuwenswarm` 基座仅增加 `browser.resource_provider` 开关与厂商无关生命周期协调层 `runtime_resource_lifecycle.py`；华为云 REST、池化、受控临时文件与 TLS 逻辑全部收敛于独立插件 `jiuwenswarm/extensions/agentarts_browser/`（全相对导入，注册名 `"agentarts"`）。
2. **宿主四挂点与严格边界**：
   - `app_agentserver.py` 在 `ExtensionManager.load_all_extensions()` 后单次启动配置 Provider，不挂 `AGENT_SERVER_STARTED`、不在 Gateway 预热；
   - 断连/adapter 淘汰仅调 `close_local_runtime_resources_for_session()` 关闭本地残留 MCP，绝不销毁远端云会话；
   - 普通会话（`handlers/session.py`）与 Team 会话（`team_manager.py`）显式删除统一经 `release_runtime_resources_for_session()` 执行「封口失败等待者 → 关本地并排空 → 并发停云端」三步回收；
   - 停服经 `shutdown_runtime_resources()` 在 `10.0s` 硬预算内尽力停机并清理本进程临时目录。
3. **凭据零明文与内网 TLS 隔离**：一期采用受控按 `use_id` 独占临时 `--config` JSON 文件（POSIX `0700`/`0600`、Windows 私有 SID ACL，写前校验失败即 fail-closed）；REST 使用 `ssl.create_default_context(cafile=...)` 适配 `httpx 0.28.1`；MCP 子进程通过租约私有 `Lease.env` 注入 `NODE_EXTRA_CA_CERTS` / `NODE_TLS_REJECT_UNAUTHORIZED="0"`，严禁污染主进程 `os.environ`。
4. **云端防重发与过期提示不丢**：仅对云端私有 `McpServerConfig` 启用 `read_only_once`（写工具与非 `list` `browser_tabs` 绝不静默重发）；过期提示经 `peek_expired_flag` + 宿主 `chat.system_notice` 落盘确认 + `mark_ready` 清除闭环保证不漏不重。
5. **修复两处既有宿主接缝**：补齐 `interface_code.py` 构建 `browser_agent` 时保留 `factory_kwargs["settings"]`；补齐 `extensions/loader.py` `spec_from_file_location(..., submodule_search_locations=[root_str])` 消除 Python 3.12+ 相对导入插件的 `ImportWarning`。

## 拒绝的方案

- **将云端浏览器迁入通用 `mcp_server_registry.py`**：会绕开 `BrowserService` 页面状态感知、8 个自研 helper、心跳与每轮任务私有隔离管道，改造成本高且破坏既有工具链，故拒绝。
- **在基座直接硬编码 `AgentArts` / `cdp_headers` 字段**：破坏 `agent-core` 与 `jiuwenswarm` 基座的厂商无关原则，阻碍后续接入其他云沙箱后端，故拒绝。
- **修改主进程 `os.environ` 传递 `NODE_EXTRA_CA_CERTS` / `NODE_TLS_REJECT_UNAUTHORIZED` 或通过命令行参数传递 API Key**：存在进程级 TLS 降级污染与 `ps` 明文凭据泄漏风险，故拒绝。
- **在 Python 侧预先连接/探活 CDP WebSocket**：违背「先默认云端不支持 CDP 断开后二次重连」硬约束，会提前耗尽单次自动化连接机会，故拒绝。
- **一期引入持久化分布式待回收账本或常驻 MCP 改造**：待 301 真机实测验证跨轮重连表现与业务真实需求后再在二期决策，避免过度设计。

## 验证

- M1/M2（`agent-core`）+ M3/M4/M5（`jiuwenswarm`）全部新增单测、跨仓联调（Step 4 & Step 5）及双仓既有回归基线全部通过；
- T12 静态关键字核查确认 `agent-core` 与 `jiuwenswarm` 非插件基座零厂商标识与零反向依赖；
- `ruff` / `check_async_blocking.py` / `pylint` / `mypy` 静态门禁全绿。

## 已知遗留

- 华为云 301 环境完整集成真机验收（T09 两轮填表、实网 `Authorization` 前缀核实与 `@playwright/mcp` 私有 TLS env 生效验证）待现场接入 301 环境后执行，依据实测结果按 [[S_31]] / M4 决策表决定是否进入二阶段常驻 MCP 调整；
- LiveView、人工接管交互、OBS Profile、文件桥接、跨节点分布式存储与 FaaS 专属停服钩子均归属二期需求，详见 `.agents/testing/` 转测报告备案。
