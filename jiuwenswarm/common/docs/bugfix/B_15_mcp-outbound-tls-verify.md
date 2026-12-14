# 网关证书主机名不匹配时 MCP 工具整组消失，且没有任何关校验的入口

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高：测试环境整组网关工具不可用；故障只留一条被误标为 `unreachable` 的 warning，用户侧零提示，现场只能靠翻日志定位 |
| 范围 | `jiuwenswarm/common/mcp_config.py`（配置转换 / 探活 / 自建 client 印章）、`jiuwenswarm/common/mcp_call_timeout_patch.py`（SDK 工厂与 connect 包装）；测试 `tests/unit_tests/common/test_mcp_tls_verify.py`、`test_mcp_preflight.py` |
| 测试基线 | Python 3.13 / httpx 0.28.1 / mcp 1.30.0；`tests/unit_tests/common/` 下 MCP 相关 10 个文件 290 项，除 13 项既存失败（I/O 与本缺陷无关，见「验证」）外全部通过 |
| 关联 spec | S_09_mcp-integration.md，N27（新增）/ N3（注入条件修订） |

## 现象

测试环境日志（ClawAgent 扩展已换到 Key 并写入 `mcp.servers`）：

```text
gateway_registered ... source=chat
MCP server unreachable, skipping registration:
  name=mcp-gateway-<id>
  path=https://<gateway-host>/mcp
  reason=unreachable: ConnectError:
  [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed:
  Hostname mismatch; certificate is not valid for '<gateway-host>'
```

- 用户侧：工具列表里没有任何 `mcp_<server>_*` 工具，也没有报错卡片或状态提示。
- 运维侧：只有上面一条 warning，且文案是"不可达"。实际 TCP 通、TLS 握手完成，
  只有证书校验失败——把方向指向了网络故障，而非证书名字。
- 对照组：模型请求走同一个网关证书能成功，网页工具在关校验时也能成功，只有 MCP
  两条链路失败。

## 根因

分三层，缺一层都修不干净。

### 1. 触发条件（环境问题）

网关证书的 SAN 不覆盖实际访问域名（`curl -k` 能拿 200 正好证明握手没问题，只是校验被跳过）。
这一点不是本仓代码缺陷，但它决定了故障何时出现。

### 2. 产品缺陷（本仓，本次修复）

MCP 出站链路**没有任何放宽 TLS 校验证书的入口**，与同进程其它出站链路姿态相反：

- 模型：`jiuwenswarm/common/config.py` 显式写 `verify_ssl: False`，`openjiuwen` 工厂默认
  也是 `False`（`core/foundation/llm/model.py:604`），所以模型请求实际不校验。
- 网页 / `requests` 工具：有全局 `JIUWENSWARM_SSL_VERIFY`
  （`http_proxy_config.ssl_verify_enabled`），默认严格但可一键关。
- MCP：探活 `preflight_mcp_server_reachable` 用 httpx 默认 `verify=True`；真实建连经
  `mcp_call_timeout_patch._mcp_http_client_factory` 注入共享 SSL 上下文，同样是严格校验。
  两条闸门都没有开关，且**都要修**：只放宽探活，`add_mcp_server` 仍会在
  `initialize()` 时失败。

顺带一个实现陷阱：`McpServerConfig` 是普通 pydantic 模型（`mcp/base.py`），没有
`verify_ssl` 字段，`extra` 默认 `ignore`——把 `verify_ssl` 写在条目顶层会被**静默丢弃**，
表现为"配了也没用"。mcp SDK 的 `streamablehttp_client` 也只有 `httpx_client_factory`，
没有 `verify` 形参，无法直接透传。

### 3. 放大层（本次未修，见「已知遗留」）

`_register_mcp_server` 把探活失败压成 `return False`，调用方
（`_register_mcp_servers_from_config` 等）丢弃返回值：无重试、无状态位、无前端提示。
于是问题以"没有产物、没有提示"的形式报上来，而不是一条能照着修的报错。

## 决策

1. **唯一裁决入口** `mcp_config.resolve_mcp_verify_ssl(params)`：条目显式 `verify_ssl` >
   全局 `JIUWENSWARM_SSL_VERIFY` > 默认严格。探活与真实建连都必须经它，避免两条闸门
   口径漂移。
2. **字段落点放 `params` 而不是 `McpServerConfig` 顶层**：`params` 会被
   `_build_remote_mcp_config` / worker 重建原样带走，发现与调用两阶段都不丢配置。
3. **写入发生在 `server_id` 计算之后**：`server_id` 由 payload 哈希得到，参与 worker 池
   key 与注册表 key；多写一个安全开关不得让标识漂移。
4. **TLS 开关只从服务端配置进入**：`build_mcp_server_config` 读条目字段；
   请求级连接器经 `create_mcp_tool` 逐字段白名单过滤，永不带该字段。否则前端/连接器
   描述就成了 TLS 降级入口，任何能写 `mcp.servers` 的组件都能给自己做中间人。
5. **传输层复用既有工厂包装**：connect 包装把 client 上的 `_jws_verify_ssl` 印章放进
   `_pending_mcp_verify_ssl` ContextVar（与既有的 `_pending_sdk_read_timeout` 同构），
   SDK 工厂包装据此传 `verify=False`。不需要改 agent-core 的 client 代码。
6. **关闭校验时必须注入工厂**：`verify=False` 不能依赖共享 SSL 上下文是否就绪——否则
   会掉回 SDK 默认的严格校验。这是对 S_09 N3 注入条件的修订。
7. **非法值 fail-closed**：`verify_ssl` 不是 bool 时忽略该字段并 warning，继续严格校验；
   每次关闭校验按 server 名记一条 warning，便于现场区分误配与真实故障。

## 拒绝的方案

- **给 SDK `McpServerConfig` 加 `verify_ssl` 字段并透传到 client**：要改 agent-core，
  且旧 SDK 上该字段被 pydantic 静默丢弃（这正是最容易写出"改了没效果"的地方）。
- **给 `streamablehttp_client` 传 `verify`**：SDK 没有该形参，只有 `httpx_client_factory`。
- **全局替换 `httpx.create_ssl_context` 或 `create_mcp_http_client`**：影响进程内所有
  httpx 客户端（含 LLM），波及面过大，且无法做到 per-server。
- **默认关闭校验，向模型链路看齐**：模型链路的 `verify_ssl: False` 是既存姿态，不是
  应扩散的默认值；MCP 必须保持默认严格 + 显式逃生开关。
- **只放宽探活**：`add_mcp_server` 的 `initialize()` 仍会因同一张证书失败，工具照样不出现。

## 验证

### 行为证据（本机，真实 TLS，CA 受信，只差 SAN）

用自建 CA 签两张叶子证书（SAN=`DNS:mcp-gateway.corp.example` 与 SAN=`IP:127.0.0.1`），
同一个 `https://127.0.0.1:<port>/mcp` 端点，走真实装配链：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| `preflight` + SAN 不匹配 + 条目 `verify_ssl: false` | `ok=False`，`reason=unreachable: ConnectError: ... IP address mismatch ...` | `ok=True`，`reason=ok (http 200)`，`params={'verify_ssl': False}` |
| `preflight` + SAN 匹配 | `ok=True` | `ok=True`（行为不变） |
| 真实 `StreamableHttpClient.connect()` + 盖章 `verify_ssl=False` | 握手被拒 | `True`，注入的 httpx 客户端为 `check_hostname=False` / `CERT_NONE` |
| 真实 `connect()` + 不盖章、不设 env | 握手被拒 | 仍被拒（严格上下文），符合预期 |
| 真实 `connect()` + 不盖章、`JIUWENSWARM_SSL_VERIFY=0` | 握手被拒 | `True` |

### 自动化测试

- 新增 `tests/unit_tests/common/test_mcp_tls_verify.py`（18 项）：配置层（字段进 params、
  默认不带、改 id 不变、非法值忽略、stdio 忽略、请求级不可降级）、裁决层（四级优先级）、
  传输层（印章只接受 bool、盖章/不盖章/全局开关三种注入结果、`ToolMgr._create_client`
  补印章）。
- 扩展 `tests/unit_tests/common/test_mcp_preflight.py`（+4 项）：默认 `verify=True`、
  条目关闭、全局关闭、显式 `True` 压过全局关闭。
- 本机结果：`test_mcp_tls_verify.py` + `test_mcp_preflight.py` 共 22 项全部通过；
  `tests/unit_tests/common/` 下 MCP 相关 10 个文件 290 项，264 通过、13 失败。
- 这 13 项失败在 **未改动的基线** 上同样失败（`git stash` 后复跑一致），原因是本机环境：
  `test_mcp_iam` 依赖当前 agent-core 已缺的 `McpServerConfig.auth` 字段，
  `test_mcp_patch_test_isolation` 命中 Windows GBK 子进程解码错误。与本缺陷无关。
- `tests/unit_tests/agentserver/` 与 `test_mcp_apps.py` 在当前 worktree 无法收集：
  本地 agent-core 缺少 `openjiuwen.core.foundation.llm.timeout`，与本次改动无关，
  本次未获得该层回归证据。

## 已知遗留

1. **放大层未修**：探活/注册失败仍是"warning + 丢弃返回值"，用户侧不可观测。建议后续把
   `reason` 透出到连接器状态（如 `unavailable_connectors`）或前端提示；本次刻意不改，
   避免把安全修复与可见性改造混在一个变更里。
2. **`unreachable` 文案误导**：TLS 校验失败被归类为 `unreachable: ConnectError`。可考虑
   在 reason 里区分 `tls_verify_failed`，但这会动到日志/诊断口径，留待单独变更。
3. **未提供自定义 CA / 证书 pin**：模型链路有 `ssl_cert` 字段，MCP 侧本次只做
   `verify_ssl` 布尔。真正常态的解法仍是修好证书 SAN 或改用受信 CA
   （`SSL_CERT_FILE` 对 MCP 已可用），证书指纹 pin 的成本更高，未纳入。
4. **全局开关仍是进程级**：`JIUWENSWARM_SSL_VERIFY=0` 会同时放宽所有 MCP server 与
   `requests` 侧出站，只适合 beta 兜底，生产应使用 per-server 字段。
5. **UI / API 写入路径暂不支持该字段**：`server/handlers/mcp.py::_normalize_mcp_payload`
   是显式字段白名单，`command.mcp add/update` 传来的 `verify_ssl` 会被丢掉。本次只打通
   `mcp.servers` 直写（ClawAgent 扩展正是这条路径）；要支持界面配置需另开 server 侧变更
   并同步其模块文档，避免把两个模块的改动混在一个 fix 里。
