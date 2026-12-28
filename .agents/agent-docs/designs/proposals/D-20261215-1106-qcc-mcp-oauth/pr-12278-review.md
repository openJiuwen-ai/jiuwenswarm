---
title: 'PR #12278 检视意见与修改建议（检视附件）'
author: dufengyang
author_email: dufengyang@h-partners.com
id: pr-12278-review
type: reference
modules: [connectors, jiuwenswarm/channels/web/frontend, jiuwenswarm/server/runtime/mcp]
files: []
---

# PR #12278 检视意见与修改建议（检视附件）

> 检视对象：[PR #12278](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12278) feat(mcp): 补齐声明式 OAuth 发现、刷新与解绑撤销（GitHub 镜像 openJiuwen-ai/jiuwenswarm#15365，任务号 QMCP-2014）
> 基线 → 候选：develop `4b388ca68` → 本地分支 `qichacha` HEAD `ae4b5d370`（PR 原始 head `b555fe8cf` rebase 后）
> 检视范围：13 文件 +972/-68（oauth_flow.py、credential.py、registry.py、mcp_host_oauth_transport.py、mcp_dynamic_token_patch.py、mcp_config.py、handlers/management/mcp.py、契约 spec 与 F 文档、测试 3 件）
> 检视环境：Windows 11 + uv + `.venv`（Python 3.13），个人版全栈服务实测（AgentServer 18092 / Gateway 19001 / WebChannel 19000）
> 关联设计：`D-20261215-1106-qcc-mcp-oauth`（本目录 design.md，§3.3 R-1~R-9 为本检视的登记态）
> 检视依据：根/模块 `AGENTS.md`、PR 自带契约 `specs/mcpApps/host-oauth-lifecycle.md`、`F_20261211_1650_generic-host-oauth.md`、`tests/unit_tests/agentserver/mcp/test_host_oauth_flow.py` 断言
> 检视方式：代码差异核对 + 测试本地复跑 + 运行中服务真实链路验证（非全量逐行检视，聚焦 OAuth 交付链路；PR 通用能力盘点见设计文档 §2.2）

---

## 一、合入与冲突解决记录（git 现场考证）

### 1.1 合入链

```text
fetch  https://gitcode.com/openJiuwen-sync/bot1-branches-jiuwenswarm.git  github-pr-15365
       → 原始 head b555fe8cf（author date 12-11 ~ 12-13，3 提交）
rebase pr-12278-generic-oauth onto develop 4b388ca68
       → 冲突 1 处（见 1.2），解后 head ae4b5d370（commit date 重写 12-15 14:11-14:12）
merge  qichacha ← pr-12278-generic-oauth（fast-forward，无新 merge 提交）
```

### 1.2 冲突定位：唯一冲突提交是第 2 个（`272174646` → `aaaece46c`）

逐提交 patch-id 对比（`git patch-id --stable`）：

| PR 原始提交 | rebase 后 | patch-id | 结论 |
|---|---|---|---|
| `3cbb6b42b` feat: 补齐声明式 OAuth 发现与令牌生命周期 | `211b424bb` | **完全一致** | 原样重放，零冲突 |
| `272174646` fix: complete OAuth preflight wiring and lifecycle regressions | `aaaece46c` | **不一致** | 唯一冲突提交 |
| `b555fe8cf` fix: install OAuth redirect guards before first SSE connection | `ae4b5d370` | **完全一致** | 原样重放，零冲突 |

冲突根因（develop 侧同期演进，非 PR 代码问题）：

- develop 侧 `0a8a7b4fb`（fix(mcp): validate names before path lookup）等提交触及 PR 同批文件：`test_delete_custom_mcp.py` +28 行新测试、`mcp_config.py`/`handlers/mcp.py`/`management/mcp.py`/`registry.py` 均有重叠改动；
- 其中 `test_delete_custom_mcp.py` 上下文漂移触发文本冲突（PR 为既有测试加 `tmp_path` 参数 vs develop 新增 `test_delete_allows_colon_name` 等校验测试，同区域插入）。

### 1.3 冲突解决方式与质量证据

解决策略：**双向保留**（develop 新增测试 + PR 修改的既有测试并存）。

质量证据（决定性）：对冲突提交做补丁内容级对比——提取 `git show` 补丁的全部 +/- 修改行（排除 index/@@ 头），原版与 rebase 版**各 121 行，有序逐行全等**；差异仅为 hunk 行号偏移（+28）与 section heading 随新基线重排。**PR 修改内容零丢失、零篡改**。

### 1.4 冲突影响评估与验证

- 冲突范围限于纯测试文件的文本叠加，无生产代码语义冲突；
- 解决后全量复跑：PR 涉及 13 文件 **324 passed / 3 skipped**（Windows；PR 作者自验于 POSIX 为 320 项，差额 3+1 来自 develop 侧新增测试与平台差异跳过）；
- 证据归属：设计文档 §8 QCC-V-00。

> 结论：冲突解决通过；无遗留动作。

---

## 二、检视意见（按严重度排序）

以下问题按「该 PR 需要修改哪些东西」组织。V-1~V-3 为本次验证发现的具体缺陷（建议 PR 后续提交修复或反馈维护者），V-4 为 PR 评审既有待确认项（登记备查），V-5 为授权闭环实测追加发现的结构性阻断项（P1，追加于初稿之后，编号不重排）。

### V-1（P1）前端 loopback 回调基址错误：host OAuth 包前端连接必挂「连接失败」

- **位置**：`jiuwenswarm/channels/web/frontend/src/services/connectorApi.ts:390`（基线既有提交 `1d272a7a5` 引入，**非本 PR 回归**；但 PR 交付的 host OAuth 链路以它为必经入口，缺陷落在 PR 交付链路上）
- **触发条件**：用户在连接器广场对任何 host OAuth 型包（本 PR 声明式包，含企查查目标场景）点「连接」，页面 origin 为 Vite dev server（`http://localhost:5173`）或任何非本机部署域。
- **实际行为**：前端把 `window.location.origin` 当 `callback_url` 传给 `mcp.oauth.start` → 后端 `_parse_callback_url`（`oauth_flow.py:251-260`）按 RFC 8252 loopback 校验**拒绝 `localhost` 主机名**（`test_host_oauth_flow.py:256` 明确断言拒绝，有意设计）→ `McpOAuthError` → 前端弹「连接失败」，秒失败、无网络往返、日志零痕迹（叠加 V-3）。
- **第二层失效**：即使换 `127.0.0.1:5173` 也不通——5173 无回调路由，Vite SPA fallback 吞掉 `/mcp/oauth/callback`（实测返 200）；真实路由在 WebChannel HTTP 服务（默认 19000，实测缺 code 返 400 = 路由存在）。canva 至今可用纯因后端 `_PROVIDERS` fallback 为其硬编码 19000（`oauth_flow.py:532-533`），声明式包无此兜底。
- **影响**：本 PR 的核心交付（任意声明式 OAuth 包）在 Web 前端不可用——PR 自述「不修改前端」，但 PR 契约依赖的前端入口存在此缺陷，属 PR 验收范围的隐性阻断项。
- **证据**：repro 脚本复现 `McpOAuthError: OAuth callback must be a loopback base URL`（`oauth_flow.py:525` 抛出）；两端口回调路由实测（19000→400，5173→200）；UI 实测连接失败。
- **建议修复**（已在我方工作区实现，3 文件 +27/-1，可作为独立 bugfix 提交模板）：
  - `vite.config.ts`：`define: { __WEB_CHANNEL_PORT__: JSON.stringify(webPort) }`（`webPort` 来自 `WEB_PORT` env，与 dev ws proxy target 同源，零硬编码）；
  - `src/vite-env.d.ts`：`declare const __WEB_CHANNEL_PORT__: number | undefined`；
  - `connectorApi.ts` `startOAuth`：`callback_url` 改传 `http://127.0.0.1:${__WEB_CHANNEL_PORT__}`，非 vite 构建产物回退 `window.location.origin`（同源生产部署兜底）。
  - 后端契约**零改动**（loopback 校验语义正确，不应放宽）。
- **验证建议**：① Vite dev 下连接 host OAuth 包，`mcp.oauth.start` 应过校验并进入对端发现链（真实网络往返，失败不再秒回）；② 构建（`npm run build`）后 grep dist 确认无 raw `__WEB_CHANNEL_PORT__` 残留（define 已替换）；③ 回归 canva fallback 路径不受影响。已在我方环境完成 ①②（用户界面授权闭环复测待补）。
- **交接**：修复实现交 jw-dev 独立 bugfix 提交（C-3 范围前置，根因归属 `1d272a7a5`）；本条目同时沉淀为 PR 反馈素材（前端虽不在 PR diff，但属 PR 交付链路阻断项，见 §四）。

### V-2（P2）mcp_local 根不被 OAuth 连接链路识别：市场导入的 OAuth 包静默走错路径

- **位置**：`jiuwenswarm/server/runtime/mcp/credential.py:184-187`（`_resolve_package` 只扫 `_packages_dir()`=mcp_builtins + `_hub_packages_dir()`=mcp_hub 两目录）vs `jiuwenswarm/server/runtime/mcp/registry.py:187-188`（`_package_roots()` 三目录含 mcp_local）。
- **触发条件**：OAuth 型包经市场导入落在 `mcp_local`（用户上传通道）。
- **实际行为**：`detect_credential_kind`（connect 哨兵门卫，credential.py:316 起调用 `_resolve_package`）解析不到包 → `kind=none`；而 `is_host_oauth_mcp`（registry 侧三目录解析）判 True → 两处判定失配，host_oauth 哨兵（`registry.py:1090-1095`）永不触发，OAuth 包静默走无凭据路径。
- **预期行为**：两处包解析范围对齐（同一连接名在两个判定点得到一致答案），或导入侧明确拒绝 OAuth 型包并给出可解释错误。
- **影响**：不影响 builtins/Hub 安装路径（C-1 正式包不受影响），但用户自导入 OAuth 包连接行为不可预期且无提示；两套 `_resolve_package` 并存也是后续维护陷阱。
- **证据**：本地实测 mcp_local 放 OAuth 验证包，`detect_credential_kind` 返回 none、connect 不走哨兵（验证包两迁后终选 mcp_builtins 规避）。
- **建议修复**：credential.py `_resolve_package` 复用 registry 的三目录解析（消除平行实现）；或如认为 mcp_local 不应支持 OAuth，在导入/注册入口校验并拒绝 + 报错文案。
- **验证建议**：① mcp_local 放 OAuth 包，`detect_credential_kind` 与 `is_host_oauth_mcp` 判定一致（新增单测断言两处对三目录同判）；② 拒绝路径（如采用）断言导入报错可理解。PR 既有 13 文件测试回归。
- **交接**：沉淀为 PR 反馈素材（PR 新增的声明式 OAuth 放大了既有的两处解析失配；后续如决定修复，按建议方向实现）。

### V-3（P2）`mcp.oauth.start` 失败静默无日志：排障只能进程内复现

- **位置**：`jiuwenswarm/server/management/mcp.py:2087-2098`（`except McpOAuthError` 分支构造 `MCP_AUTH_FAILED` 响应回传前端，无任何日志调用）；对照同函数 `:2106-2107` 通用 `except Exception` 分支有 `logger.exception("[AgentWebSocketServer] mcp.oauth.start failed: ...")`。
- **触发条件**：任何 `McpOAuthError`——loopback 校验拒绝（V-1）、发现链失败、DCR 拒绝、授权服务器不可达等。
- **实际行为**：错误回传前端（功能正确），但 `agent_server.log` 全程零痕迹；V-1 即靠手动 repro 脚本才拿到真实错误，日志侧无线索，联调排障成本高。
- **预期行为**：失败原因至少留一条日志。注意 `McpOAuthError` 消息文案不含凭据（V-1 复现输出为纯错误句），但按仓规不把敏感字段拼进日志——建议只记 name + 错误类消息，不记 callback_url 全量（端口可记）。
- **建议修复**：`except McpOAuthError` 分支补 `logger.warning("mcp.oauth.start rejected name=%s: %s", name, exc)`（与通用分支差异化：McpOAuthError 是业务拒绝非系统故障，WARNING 级别即可，通用分支保持 EXCEPTION）。
- **验证建议**：人为触发 loopback 拒绝（传 `http://localhost:5173`），断言 `agent_server.log` 出现该 WARNING 且不含完整 callback_url；前端仍收 `MCP_AUTH_FAILED`（行为不变）。
- **交接**：沉淀为 PR 反馈素材（PR 本次新增的处理分支遗漏日志，对照同函数通用分支属明显不对称；后续如决定修复，按建议方向实现）。

### V-4（P3）PR 评审既有待确认项（登记备查，非新发现）

维持设计文档 §3.3 登记，此处仅列结论供 PR 反馈清单汇总：

| # | 事项 | 状态与建议 |
|---|---|---|
| R-1 | PR CI 静态检查 FAILED 明细未确认 | 需 CI 平台或作者给出失败清单；我方按仓规不本地跑 ruff |
| R-2 | 401 语义与 Issue 字面差异（Issue「最多一次刷新重试」vs PR「标记过期+下次请求刷新」） | PR 更保守且满足避免死循环意图；建议讨论区与维护者确认接受，或验收记录明示差异 |
| R-5 | 依赖 #6713 先合入以消除重复 diff | 合入时序约束，已核实本地 rebase 无此依赖也全绿 |
| R-3 | 传输守卫与 openjiuwen/mcp SDK 版本强耦合 | PR spec 已声明；列入依赖升级回归清单（非本次修改项） |

### V-5（P1，追加）OAuth 回调被连接级 token 门控恒拒：Front/Worker 分离部署下 host OAuth 回调结构性无法闭环

- **位置**：`jiuwenswarm/server/management/mcp.py:2002-2032`（`_command_mcp_oauth_callback` 门控）+ `jiuwenswarm/server/worker/dispatcher.py:768`（`runtime.dispatch_parsed_request(self._bridge, ...)`）+ `jiuwenswarm/server/worker/gateway_bridge.py:84-89`（`WorkerGatewayBridge`，类 docstring 自述 "Object passed to Agent Runtime wherever it used to hold a WebSocket"，成员仅 `remote_address`/`send`/`events`/`holder`，**无 `request_headers`**）。
- **触发条件**：个人版现行 AgentServer 部署形态（Front/Worker 分离，`app_agentserver` 经 Front `serve` 收连接、请求经 IPC 入 Worker 执行）下，任何 host OAuth 包的授权回调。
- **根因链**（握手头是连接级状态，不随请求帧过 IPC）：
  1. 浏览器 302 回调 → Gateway WebChannel 19000 `/mcp/oauth/callback` → `McpRegistryRemoteProvider` WS 转发 → AgentServer Front 层，握手头 `X-Jiuwen-Gateway-Internal` **正常到达协议连接对象**（e2e 探测证实：同款 `WebSocketConnection` 客户端 + 同款 legacy `serve` 服务端，头值可读、大小写不敏感）；
  2. Front 将请求经 IPC 交给 Worker runtime，握手头留在连接上不随帧传递；
  3. Worker 分发（`dispatcher.py:768`）以 `self._bridge`（`WorkerGatewayBridge`）充当 `ws` 传入 management handler；
  4. 门控读 `getattr(ws, "request_headers", None)` → 桥对象无该属性 → `headers={}` → `provided=""` → **fail-closed 拒绝，与 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN` 是否配置、是否一致无关**。
- **实测证据**（多手段互证，推翻「设环境变量即可解锁」的初判）：
  ① 三进程（Gateway/AgentServer/Web psutil env）token 全等（len=44 同值）仍被拒；
  ② 绕开 `WebSocketConnection` 用 raw `websockets.connect` 携带从 Gateway 进程读出的**精确 token** 直发 18092，仍被拒（`agent_server.log` 17:16:05.107 `oauth_callback rejected: gateway internal token mismatch`）；
  ③ 本地 e2e（无 Worker 分层，handler 直持协议对象）同款注入代码头正常到达——注入/读取机制本身健康；
  ④ `gateway.log` 5 条 `[MCP OAuth] callback failed: gateway internal actions require a connection-level token`；`oauth_flows.json` 证明 DCR 对企查查真实成功（`client_id: wb_dyn_...`）、发现链全通，断点仅在回调换码转发。
- **影响**：个人版 host OAuth（含 PR #12278 全部声明式包、企查查 C-1 目标场景）授权后**必显示超时失败**——授权页正常打开、用户完成授权、302 回调到达本机，但换码永不执行，`wait_auth` 长轮询挂到超时。用户侧完全无从规避。
- **定性**：**非 PR #12278 代码问题**（PR 净改动不含门控与分发链，git diff 证实仅 preflight wiring）；属上游 P1 连接级鉴权修正与 Front/Worker 分层架构的**组合回归**：门控假定 handler 收到协议连接（compat 旧路径下 `ws` 即协议对象，token 一致时可过），执行路径实际传 IPC 桥。
- **上游定位**（git 考证，2026-12-15）：`git blame` 门控全段（`management/mcp.py:2010-2020`）指向本仓 develop **`8ee15e7e4`**（`perf(startup): 拆分 Worker 执行宿主并优先完成前端配置加载`，hw_liuyu，2026-11-28）——**该提交同时引入矛盾的两半**：连接级 token 门控（假定 handler 收到协议连接）与 Worker 执行宿主拆分（`dispatcher.py:768` 起把 `ws` 换成 `WorkerGatewayBridge`；桥类由前序 `b0433f822`/`9c472b2d9` 引入，分发链在本提交定型）。即门控**从落地第一天起在 Front/Worker 形态下就是死码、从未通过**，并非后续演进回归；单测全绿因 fake ws / monkeypatch 绕过了真实握手头流，Front→Worker 集成缝零覆盖。修复责任全在本仓 `jiuwenswarm/`（front/management 分发链），**无需动 agent_gateway**（握手头注入侧实测健康）。企查查 V1.4 契约侧无任何白名单/回调限制问题（桌面 loopback 合规，见下节）。
- **建议修复方向**（推荐 a；供上游反馈或我方 bugfix）：
  a.（推荐）**Front 层鉴权 + 请求级可信标记**：`front/router.py` `dispatch()` 是持有协议连接对象的最后位置（下一层 admission→Worker 即换桥）——在此读 `ws.request_headers` 与环境 token 完成连接级鉴权，通过后在 `AgentRequest` 上挂 **Python 对象属性**（如 `_gateway_internal_verified=True`）；`management/mcp.py:2013-2019` 门控改为「标记命中放行，否则回退现有握手头直读」（保留 compat/测试路径行为与 fail-closed 语义）。安全性依据：对象属性不进 wire 协议——外部客户端伪造的 JSON 反序列化不出该属性；Front→Worker 为进程内同架构传递（admission 直传 `asyncio.Lock`，无序列化边界），属性天然可信。
  b.（不推荐）帧内票据（wire 字段）：params/metadata 属 wire 可达面，直连客户端可伪造，同进程下劣于对象属性；要防伪造就得上 HMAC，过度设计。
  c.（不推荐）桥挂握手头快照：桥跨连接复用（`ConnHolder` 单桥服务多连接），并发时「当前头」与「本请求来源连接」张冠李戴，竞态语义错。
  落点三处（全在本仓）：① `front/router.py:198` 前新增鉴权辅助；② `management/mcp.py:2013-2019` 门控双路判定；③ 补 Front/Worker 集成测试（真 `serve` + 真 `WebSocketConnection` 携 token → `oauth_callback` 过门；负例无/错 token 仍拒——当前零覆盖的架构缝）。
  **实施修订**：实际落地时确认 Front/Worker 为分离进程且请求经 `load_agent_request` 重建（对象属性跨程不存活），故采用跨进程安全变体——supervisor `KIND_REQUEST` 信封透传 `gateway_internal` + Worker dispatcher 可信 `setattr` 票据 + 门控票据优先/握手头回退。已实施（见「修复实施」段，637 项回归全绿）。
- **修复实施**（2026-12-15，我方工作区已落地，637 项定向回归全绿）：采用方案 a 的跨进程安全变体——**supervisor IPC 信封透传 + Worker 可信挂载 + 门控双路判定**（Front/Worker 为分离进程，请求经 `load_agent_request` 重建，对象属性无法直接跨程存活）：
  1. `runtime_supervisor.py` `_dispatch_admitted_request`：从协议连接握手头读 `X-Jiuwen-Gateway-Internal` 放入 `KIND_REQUEST` 信封字段 `gateway_internal`（只透传不判定，门控仍是单点决策，伪造握手头者在门控处被共享密钥拦下）；
  2. `worker/dispatcher.py` `handle` KIND_REQUEST 分支：`load_agent_request` 重建后由可信代码 `setattr(request, "_gateway_internal_ticket", ...)`（外部 wire JSON 经显式字段映射无法构造该属性）；
  3. `management/mcp.py` 门控：票据属性优先、握手头直读回退（直连/compat 路径行为不变）、双缺 fail-closed（原语义保留）。
  测试：`tests/unit_tests/agentserver/test_gateway_internal_ticket.py`（4 项：信封透传正/负例、票据挂载正/负例）+ `test_mcp_remote.py` 门控双路用例（含「params 内同名字段伪造不授权」负例）；`test_supervisor_forwarding.py`/`test_worker_recovery.py`/`test_worker_callback_registry.py`/`tests/unit_tests/gateway` 全量 637 passed。
- **验证建议**：① 修复后设 token 重走 UI 授权：回调应完成换码（`oauth_flows.json` status 离开 pending），失败路径（拒绝授权）也应产生明确终态而非超时；② raw probe 携带正确 token 应过门（返回语义应变为 flow unknown/expired 而非 token 错误）；③ 单测覆盖 Front/Worker 路径下 `ws=bridge` 时门控行为（已补，见上）；④ compat 路径回归（token 一致可过、不一致拒，已保留既有用例）。
- **交接**：结构性缺陷在我方可修范围（jiuwenswarm 仓内分发链/门控）；方案取舍（a/b/c）交 jw-design 确认后由 jw-dev 落地（与 V-1 修复同属 C-3 前置）。同时沉淀为 PR 反馈素材（PR 交付链路的 P1 阻断项，根因在上游架构组合，附本条证据链）。

### 附：企查查 V1.4 接入契约核实（对端能力，2026-12-15 webfetch 实测）

依据《企查查 MCP OAuth 接入文档》公开接口版 V1.4（2026-07-30）与服务方公开接入能力声明，对两份元数据端点实测核实（响应与 `oauth_flows.json` 内 PR 发现链缓存的 metadata **完全一致**——PR 发现链对真实对端工作正常）：

| 项 | 实测值 | 说明 |
|---|---|---|
| AS Metadata | `https://agent.qcc.com/.well-known/oauth-authorization-server` | `issuer=https://agent.qcc.com`；authorize/token/register/revoke 四端点齐全 |
| 授权方式 | Authorization Code + PKCE（`code_challenge_methods_supported=["S256"]`） | `response_types=["code"]`、`grant_types=["authorization_code","refresh_token"]` |
| 客户端形态 | 动态注册（DCR）+ public client | `token_endpoint_auth_methods_supported=["none"]`，无需内置 client_secret |
| scope | `mcp:tools` | 与 PR 声明式包声明的 scope 一致 |
| 令牌生命周期 | Refresh Token 轮换 + 撤销（revocation_endpoint 提供） | 对应 PR 刷新/解绑撤销实现（R-2 语义差异见 V-4） |
| PR Metadata | `https://agent.qcc.com/mcp/.well-known/oauth-protected-resource/company/stream` | `resource=https://agent.qcc.com/mcp/company/stream`、`authorization_servers=[https://agent.qcc.com]`、`bearer_methods_supported=["header"]` |
| 发现机制 | 401 + `WWW-Authenticate` resource_metadata → AS metadata | PR 发现链与该机制对齐（首连 401 哨兵 → 发现 → DCR → 授权） |
| 回调约束 | 桌面端可用实际启动监听器的 **loopback redirect URI**；Web/SaaS 或自定义 URI scheme 需按服务方要求配白名单 | 我方 `http://127.0.0.1:19000/mcp/oauth/callback` 属桌面 loopback 形态，**对端无障碍**；当前阻断完全在 WorkSwarm 内部回调转发链（V-1 + V-5），非企查查侧 |
| 联调支持 | 服务方声明愿提供接口说明、适配代码、测试与联调支持 | 企查查侧尚未完成 WorkSwarm 端到端联调（同我方现状） |

**接入方式结论**：企查查要求的接入形态 = Authorization Code + PKCE S256 + DCR + public client（none）+ scope `mcp:tools`，与 PR #12278 的声明式 OAuth 栈完全对齐，企查查侧无需为我方开白名单；二期共享授权（C-1 跨卡片共享 AS 会话）也建立在该契约上。当前唯一阻断是 V-5（回调转发被门控恒拒）——修好即可进入真实闭环联调。

---

## 三、验证证据汇总

| 项 | 内容 | 状态 |
|---|---|---|
| QCC-V-00 | PR 13 文件本地复跑（Windows，rebase 后）：**324 passed / 3 skipped** | ✅ |
| 冲突质量 | 冲突提交补丁内容级对比：121 行修改逐行全等，零丢失 | ✅ |
| QCC-V-00b | 本地全链路贯通：mcp_builtins 验证包 → 市场卡占位（source=builtin 顶掉 Hub token 卡）→ `detect_credential_kind=oauth`、`is_host_oauth_mcp=True`、connect 返回 host_oauth 哨兵 → R-7 修复后 `mcp.oauth.start` 过校验进真实发现链；回调路由实测 19000 存在 / 5173 被 Vite 吞 | ✅（用户界面授权闭环复测待补） |
| QCC-V-00c | OAuth 回调闭环实测与根因定位：授权页可达、用户完成授权、浏览器 302 回调到达 19000、DCR 对企查查真实成功（`oauth_flows.json` client_id `wb_dyn_...`、两份 V1.4 元数据与 PR 发现链缓存一致）；回调被 AgentServer 连接级门控拒绝（`gateway.log` 5 条 callback failed、`agent_server.log` token mismatch）；**根因为 Front/Worker 架构下 `ws=WorkerGatewayBridge` 无 `request_headers`（V-5），与 token 配置无关**（三进程 token 全等仍拒；raw+精确 token 直发仍拒；本地 e2e 同款握手头正常到达） | ✅ 根因闭环（授权闭环待 V-5 修复后复测） |
| QCC-V-00d | V-5 修复后授权闭环收口：用户界面完成企查查真实授权（授权页确认→浏览器 302 跳回→换码→卡片已连接）；修复验证双例齐备——真实 token 探测过门（返回 `OAuth flow is unknown or expired` 业务语义）、错 token 仍拒（`agent_server.log` token mismatch，fail-closed 保留）；回调链路模拟 302 实测全通（假 code 被企查查 400 拒=预期语义，证明真实换码请求到达对端） | ✅ 授权闭环成功（2026-12-15 用户实测） |

**覆盖限制**：① 未对 PR 972 行做逐行全量检视（通用协议栈能力盘点与 spec 符合性核对见设计文档 §2.2，测试复跑兜底）；② 真实授权闭环（agent.qcc.com 授权 → 换码 → 探活）未完成——阻断在 WorkSwarm 回调转发链（V-5 结构性缺陷，非企查查侧；对端契约已按 V1.4 核实无白名单障碍），拒绝路径同样是有效验证；③ V-1 修复已实现并构建进 dist，尚未独立提交（3 文件在工作区）；④ CI 平台静态检查（R-1）无本地证据；⑤ 企查查 V1.4 契约为服务方公开文档声明 + 两端点实测，未含授权/换码的端到端联调（服务方同样声明未联调）。

---

## 四、交接与复查条件

> 本文档为本地检视记录（用户指示：仅生成文档，不发布到 PR #12278 讨论区）。以下「PR 反馈清单」仅作为素材沉淀在本文档内，供后续如需反馈时直接摘取，不构成发布动作。
> **对外反馈版**：[企查查-MCP-OAuth-联调反馈与修复建议.md](企查查-MCP-OAuth-联调反馈与修复建议.md)（同目录，面向 PR 作者的友善版沟通材料，2026-12-15 生成，内容取材于本文档 V-1~V-5 与 §三证据）。

- **PR 反馈素材（沉淀于本文档，不发布）**：V-1（前端链路阻断，附已验证修复方案）、V-2（解析失配）、V-3（日志缺失）、V-5（回调门控结构性阻断，附根因链与三路互证证据）+ V-4 四项既有待确认项；附 Windows 324 passed 复跑证据、rebase 冲突双向保留证据与企查查 V1.4 契约核实（§二 附节）。
- **交 jw-dev**：V-1 修复独立 bugfix 提交（`fix(web): pin host OAuth loopback callback to WebChannel port`，根因 `1d272a7a5`，涉及 3 前端文件，构建验证已完成）；V-2/V-3 如后续决定修复可按 §二 建议实现。
- **交 jw-design**：V-5 修复方案取舍（Front 拦截 / IPC 帧内票据 / 桥挂握手头快照三方向，见 V-5 建议修复）——结构性缺陷涉及 Front↔Worker 契约，方案确认后交 jw-dev 落地（C-3 前置，优先级高于 V-2/V-3）。
- **复查条件**：PR 后续提交合入后固定新候选，复查 V-1/V-2/V-3/V-5 修复行为 + PR 13 文件测试回归；用户界面授权闭环（QCC-V-00b/QCC-V-00c 待补项：V-5 修复后重走授权，拒绝授权路径同样验证终态语义）完成后回填设计文档 §8。
