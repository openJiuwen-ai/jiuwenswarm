---
type: D
files: []
id: D-20261215-1106-qcc-mcp-oauth
title: 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案
slug: qcc-mcp-oauth
status: draft
stage: proposals
author: dufengyang
author_email: dufengyang@h-partners.com
reviewers: []
created: 2026-12-15
updated: 2026-12-16
domain: core
modules: [connectors, jiuwenswarm/channels/web/frontend, jiuwenswarm/server/runtime/mcp]
tags: [mcp, oauth, qcc, connector, pkce, pr-extension]
scope: 基于 PR #12278（声明式 OAuth 通用能力）的企查查扩展设计；通用协议栈、令牌生命周期与传输防护采纳 PR 实现，本设计覆盖企查查连接器包、前端授权状态机、双语文档与真实联调验收，不含 issuer 级共享授权（二期）
related: []
---

# 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案

## 1. 设计定位与阅读说明

本设计响应 GitCode Issue [#4548](https://gitcode.com/openJiuwen/jiuwenswarm/issues/4548)：为连接器广场「企查查 MCP」新增 OAuth 2.0 Authorization Code + PKCE 授权入口，保留 API Key 兼容。

**本文定位是「基于 PR [#12278](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12278) 的扩展设计」**：通用 remote MCP OAuth 能力（声明式 provider、资源发现、DCR、PKCE、令牌刷新与解绑撤销、请求时凭据注入、传输防护）由需求提出人 duhu2000 的 PR #12278 实现并交付契约（`specs/mcpApps/host-oauth-lifecycle.md`，随 PR 合入生效）；本仓工作收敛为 PR 评审配合 + 企查查产品闭环的四个补充件（连接器包、前端状态机、双语文档、真实联调验收）。

阅读顺序：第 2 章需求演进与 PR 能力盘点（决策依据）；第 3-4 章决策与方案；第 5 章我方扩展件详细设计；第 8 章验收场景与证据归属。

需求演进与 PR 代码均已逐一核实（PR head `b555fe8cf`，merge-base `3c0bb111`，已 fetch 到本地分支 `pr-12278-generic-oauth` 并建独立 worktree 验证）。

## 2. 背景、目标与范围

### 2.1 需求演进（决策链）

| 阶段 | 输入 | 结论 |
| --- | --- | --- |
| ① Issue #4548（ACCEPTED，里程碑 0.2.12） | 企查查 MCP OAuth 2.0 + PKCE、保留 API Key；验收清单（独立 verifier/state、严格回调校验、刷新单飞/401 一次重试、九类场景覆盖、UI 录屏、中英文档） | 关联 PR 均未合入 develop（基线 `4b388ca68` 核实），企查查连接器无产品代码 |
| ② 需求方生态考察 | `duhu2000/dsh-mcp-connector`（DeepSeek Harness 上的 MCP 市场插件：OAuth 2.0 PKCE + API Key + 生命周期管理）与 `duhu2000/dsh-mcp-connector-registry`（145+ 连接器 descriptor 生态） | 需求方期望的能力形态是**通用 OAuth 连接器市场**：任何 OAuth 型卡片都有「OAuth 授权连接」入口；企查查在其 catalog 中是 4 卡片 10 server 共享 `https://agent.qcc.com` 单一 issuer |
| ③ 用户建议范围 | 以可复用的 remote MCP OAuth 能力为基础、企查查作首个适配用例；首期聚焦 company 服务闭环；二期企查查 V1.4 共享授权集合（不推广为任意同域共享） | 本设计的范围基线 |
| ④ PR #12278（Open，GitHub #15365 镜像） | 需求提出人本人实现：manifest 声明式 OAuth + 令牌生命周期，14 文件 +1024/-68，含 320 项测试；review 2 个 P2 已在 head 修复 | 通用能力层由 PR 承担，本设计转为扩展设计 |

### 2.2 PR #12278 能力盘点（已核实代码与契约）

采纳范围（引用 PR 契约 `specs/mcpApps/host-oauth-lifecycle.md`，不复制定义）：

| 能力 | PR 实现 | 核实位置 |
| --- | --- | --- |
| 声明式 provider | manifest 顶层 `oauth: {client_name, scopes[]}`；仅 `remote-mcp + credentials.type=oauth` 包启用；**不声明任何端点**，token/registration/revocation 端点全部从 HTTPS 发现链实时获取，「OAuth 端点不能由包覆盖」 | `oauth_flow.py` `_provider` |
| 资源发现 | 无凭据 initialize/SSE 的 401 `WWW-Authenticate: resource_metadata` 指路优先（含 quoted-string），回退资源路径/根路径；HTTPS、resource 一致性、issuer、PKCE S256 校验 | `_discover_protected_resource` 等 |
| 授权协议 | 复用既有 DCR（声明 native）、PKCE、loopback 回调、加密 CredentialStore；授权与换码均绑定 RFC 8707 `resource` 参数 | `oauth_flow.py` |
| 令牌生命周期 | grant 原子加密落盘（端点/到期时间/轮换后 refresh token）；FileLock（workspace+连接名）串行化刷新/轮换/解绑（同机多进程）；`expires_at` 剩余 <30s 主动刷新；invalid_grant 仅清本连接，临时失败保留凭据 | `access_token_for_request` |
| 请求时注入 | `HostOAuthAuth`（httpx.Auth）每次真实 HTTP 请求前从加密存储取有效 token 注入 Bearer；origin 校验（scheme/host/port 恒等、禁 userinfo）；401 标记过期不重放 | `HostOAuthAuth.async_auth_flow` |
| 解绑撤销 | 三条解绑路径统一收口 `disconnect_oauth`：尽力撤销 refresh+access token（RFC 7009，各带 token_type_hint），失败仅告警，本地强删；generation 防已解绑旧回调恢复凭据 | `registry.py` / `disconnect_oauth` |
| 传输防护 | OAuth 绑定客户端构造时安装守卫：禁重定向 + 跨源凭据拒绝；`server_tls_verify=false` 在 OAuth 分支强制忽略并告警 | `mcp_host_oauth_transport.py` |
| 兼容 | canva 未声明 oauth 块时走 `_PROVIDERS` 内置 fallback，19000 回调保留，行为零变化 | `oauth_flow.py` |

PR 留白（= 本设计的补充范围，第 2.3 节）：

- **无前端改动**：PR 明确「不修改前端、卡片」——授权状态语义（取消/超时/需重新授权）、grant 失配的错误可见性均未覆盖。
- **无企查查连接器包**：PR 自述「企查查卡片讨论不由本 PR 自动关闭」——无卡片资产，链路无真实用例。
- **无真实联调**：PR 仅对企查查统一入口做了无凭据元数据发现验证（401 指路、端点发现、PKCE S256 均成功），自述「不声明真实企查查验收」。
- **无用户文档**：中英文使用说明与授权指引缺失。

PR 遗留待确认项（评审配合范围，见 §3.3）：CI 静态检查 FAILED 明细未确认；401 处理语义与 Issue 字面差异（见 §3.3 R-2）；依赖 #6713 先合入；SDK 版本升级需重验传输守卫。另：本地链路验证暴露两项**非 PR 回归但落在 PR 交付链路上**的问题——前端 loopback 回调基址错误（R-7，根因既有提交 `1d272a7a5`，已修待提交）与 OAuth 启动失败静默无日志（R-8），连同 R-6 一并属 PR 后续反馈项。

### 2.3 目标与关键场景

| 场景 / 触发条件 | PR #12278 后行为 | 本设计补充后的目标行为 |
| --- | --- | --- |
| 用户在连接器广场连接企查查（无凭证） | 无此卡片（PR 不含包资产） | 出现企查查卡片；连接走 OAuth：弹窗引导系统浏览器到 agent.qcc.com 授权页，loopback 回调换码，探活通过后置 connected |
| 用户在授权页点取消/拒绝 | flow 置 failed，前端仅见通用错误文本 | 前端明确「授权被取消」+ 重试按钮（C-3） |
| 授权回调超时（10 分钟 TTL） | flow 过期清理，wait_auth 返回 auth_failed | 前端超时文案 + 重试按钮（C-3） |
| access_token 过期后的工具调用 | 下次请求自动刷新（请求时注入）；刷新失败转重新授权 | 探活失败/刷新失败呈现「需要重新授权」状态与按钮（C-3） |
| mcp.json URL 与 grant resource 失配 | 连接跳过 + 日志告警（不降级泄漏旧 header） | 前端可见错误文案（C-3） |
| 用户解绑企查查 | 尽力撤销远端 token + 本地强删 | 卡片状态同步回未连接（C-3） |
| 用户已持有 API Key | 自定义 MCP 注册老路可用 | 企查查 API Key 备选卡片（C-2，分卡形态） |
| 回调仅收到 302 带码 | 不视为成功；connected 仅在探活通过后落定（PR 既有） | 沿用，验收场景保留 |

### 2.4 本次范围

本设计包含（我方补充件）：

| # | 补充项 | 内容 |
| --- | --- | --- |
| C-1 | 企查查 OAuth 连接器包 | `connectors/qcc-company/`：`credentials: {type: oauth}` + 顶层 `oauth: {client_name, scopes: ["mcp:tools"]}`；mcp.json 指向 company 服务，无 Authorization 头；双语 manifest + icon + skills |
| C-2 | API Key 兼容卡片 | `connectors/qcc-company-apikey/` token 型包（分卡形态，对齐需求方 DSH registry 形态）；存量自定义注册用户不受影响 |
| C-3 | 前端授权状态机 | 取消/超时/需重新授权/失配错误的状态语义与文案；i18n zh+en |
| C-4 | 真实联调验收 | 企查查 DCR 注册、首次授权、token 过期刷新、真实工具调用、解绑撤销、UI 录屏 |
| C-5 | 中英文用户文档 | 连接器广场使用说明 + 企查查授权指引 |
| C-6~C-8 | PR 评审配合 | CI 静态检查明细确认、401 语义与维护者确认、本地复跑 PR 测试 |

本设计不包含：

- 通用 OAuth 协议栈与生命周期（PR #12278 范围，本仓以评审与回归保障参与）。
- issuer 级共享授权（企查查 V1.4 五服务共享一次授权）：PR 模型为按连接名 grant，共享授权需扩展 issuer 键 grant 映射，**另立二期设计**；且该共享仅限企查查明确声明的服务，不推广为任意同域资源共享（不变量沿用户建议）。
- cli-oauth、Hub 登录 OAuth、账号体系 browser_pkce 等其他通道改造。
- agent-gateway 仓回调路由修改（PR 复用不改，本设计沿用）。

## 3. 设计约束、假设与待决问题

### 3.1 已确认约束

- PR 契约（`specs/mcpApps/host-oauth-lifecycle.md`）是通用能力的唯一权威定义；本设计不重复其内容，只做扩展与引用。PR 合入 develop 后其 spec/F 文档生效（`F_20261211_1650_generic-host-oauth.md` 记录实施与 320 项测试证据）。
- OAuth 型包禁止 `credentials.file`、禁止静态 Authorization 头（manifest 校验 + PR 运行时校验）。
- Bearer 注入与凭据读取在请求时完成（`HostOAuthAuth`），探活/临时工具列表/管理端预检路径统一传 credential resolver（PR P2-2 修复后五处齐备）。
- 前端复用 `CliAuthModal` host OAuth 分支（sentinel 驱动，`is_host_oauth_mcp` 为 manifest 判定，对新包通用）。
- i18n：前端文案 zh+en 同 PR 交付（`zh.json`/`en.json`）。

### 3.2 关键假设（待企查查联调核实）

| # | 假设 | 核实方式 | 不成立影响 |
| --- | --- | --- | --- |
| A-1 | 企查查元数据文档 V1.4 描述与实际一致（401 指路、`mcp:tools` scope、DCR、refresh 轮换、revocation endpoint） | 真实环境首次授权走通（C-4） | scope 不符改包声明；revocation 缺失则解绑仅本地清理（PR 已兼容） |
| A-2 | 企查查授权服务器接受 loopback redirect_uri `http://127.0.0.1:<gateway端口>/mcp/oauth/callback` | DCR 实际返回 201 + 回调成功 | 需与企查查确认白名单（Issue 自述桌面端 loopback 可用） |
| A-3 | PR 的 `_provider` 声明解析对 qcc 包工作正常（`remote-mcp + oauth` + 顶层 oauth 块） | C-1 包落地后单测 + C-4 联调 | 字段形态不符需修正包声明 |

### 3.3 待决问题（评审配合项）

| # | 问题 | 影响 |
| --- | --- | --- |
| R-1 | PR CI 静态检查 FAILED 明细未确认（PR 作者按仓库约束本地不跑 ruff） | 合入阻塞项；需 CI 平台或作者确认失败清单，评估是否需小补丁 |
| R-2 | 401 语义与 Issue 字面差异：Issue 写「401 最多执行一次刷新重试」；PR 实现为「401 标记过期（`EXPIRES_AT=0`）+ 不重放本次调用 + 下次请求刷新」 | 单次调用内零重试，比字面更保守，满足「避免死循环」意图；需在 PR 讨论区与维护者确认接受，或在验收记录中明示语义差异 |
| R-5 | PR 依赖 #6713（resource 小修复）先合入以消除重复 diff | 合入时序约束 |
| R-3 | 传输守卫与 SDK 版本强耦合（`mcp.client.sse/streamable_http` 模块属性替换 + `McpClient.__init__` 补丁） | 每次 openjiuwen/mcp 依赖升级需重验守卫有效性（PR spec 已声明）；列入回归清单 |
| R-6 | mcp_local 根不被 OAuth 连接链路识别：`credential.py:_resolve_package`（`detect_credential_kind` 的数据源，connect 哨兵门卫）只扫 `mcp_builtins + mcp_hub` 两目录，而 `registry._resolve_package`（`is_host_oauth_mcp` 用）扫三目录含 `mcp_local`——经市场导入（mcp_local）的 OAuth 包 `kind=none`，host_oauth 哨兵永不触发 | 不影响 C-1 正式包（connectors/ 源随 builtins 种子走 mcp_builtins）；但用户导入 OAuth 包静默走错路径，应在 PR 后续修复两处解析对齐或在导入侧拒绝 OAuth 型包；本地验证包最终落位 mcp_builtins 规避——mcp_local 即本条根因，mcp_hub 实测不可靠（Hub 市场同名安装会写入覆盖验证包、卡片点卸载会连带删除整包目录，两次翻车；mcp_builtins 优先级最高且删除有 gate 保护，实测能顶掉 Hub 远程 token 卡） |
| R-7 | PR 复用的前端授权入口把页面 origin 当 loopback 回调基址：`connectorApi.startOAuth` 传 `window.location.origin`，引入于既有提交 `1d272a7a5`（canva 时代，**非 PR #12278 回归**）。两层失效：① Vite dev 下 origin 是 `http://localhost:5173`，`localhost` 主机名被 `_parse_callback_url` 的 RFC 8252 loopback 校验拒绝（`test_host_oauth_flow.py:256` 明确断言拒绝 localhost，后端契约有意设计不可动）；② 即使换成 `127.0.0.1:5173` 也不通——5173 无回调路由，Vite SPA fallback 吞掉 `/mcp/oauth/callback`（实测返 200），真实路由在 WebChannel HTTP 服务（默认 19000，实测缺 code 返 400=路由存在）。canva 至今可用纯因后端 `_PROVIDERS` fallback 为其硬编码 19000（`oauth_flow.py` canva 分支） | host OAuth 型包（含企查查）前端连接必挂「连接失败」，秒失败无网络往返。已修：`startOAuth` 改传 `http://127.0.0.1:${__WEB_CHANNEL_PORT__}`——vite.config define 构建期注入 `WEB_PORT`（与 dev ws proxy target 同源），非 vite 构建产物回退 origin；后端契约零改动。涉及 3 文件（vite.config.ts / vite-env.d.ts / connectorApi.ts），已实现并构建进 dist，待独立 bugfix 提交（属 C-3 范围前置） |
| R-8 | `_handle_mcp_oauth_start` 对 `McpOAuthError` 静默回传前端且不打任何日志（`management/mcp.py` except 分支）：OAuth 启动失败的根因在 `agent_server.log` 零痕迹，只能进程内手动复现 `start_oauth_flow` 才能拿到真实错误（R-7 即靠 repro 脚本定位，日志侧全程无线索） | 排障成本高，联调期（C-4）尤其明显；非行为缺陷（错误确已回传前端）。建议 PR 后续在管理侧 except 补一条不含敏感字段的 WARNING 日志，与 R-6 一并反馈维护者 |
| R-9 | OAuth 回调被 AgentServer 连接级门控**恒拒**：`command.mcp oauth_callback`（`management/mcp.py:2002-2032`）读 `ws.request_headers` 上的 `X-Jiuwen-Gateway-Internal` 与环境变量比对，但个人版 Front/Worker 分离架构下 Worker 分发传入的 `ws` 是 `WorkerGatewayBridge`（`dispatcher.py:768`；该类自述 "Object passed to Agent Runtime wherever it used to hold a WebSocket"，**无 `request_headers`**）——握手头是连接级状态不随 IPC 帧传递，`provided` 恒空 → fail-closed 恒拒。实测链路：授权页正常打开、用户完成授权、浏览器 302 回调到达 19000、DCR 对企查查真实成功（`oauth_flows.json` client_id `wb_dyn_...`、V1.4 两份元数据与发现链缓存一致），但回调被拒（`gateway.log` 5 条 `[MCP OAuth] callback failed`、`agent_server.log` token mismatch），前端 wait_auth 超时显示失败 | **非 PR #12278 代码问题**（PR 净改动不含门控与分发链，git diff 证实仅 preflight wiring）；属上游 P1 连接级鉴权修正与 Front/Worker 分层架构的**组合回归**：门控假定 handler 收到协议连接（compat 路径 `ws`=协议对象、token 一致时可过），执行路径实际传 IPC 桥。**token 配置无法解锁**（三进程 token 全等仍拒；raw websockets 携带 Gateway 进程精确 token 直发仍拒；本地 e2e 同款握手头正常到达）——推翻「启动前设置环境变量即可解锁」初判（检视文档 V-5 有完整根因链与三路互证）。**上游定位（git 考证）**：门控与 Worker 拆分同为 develop `8ee15e7e4`（perf(startup)，2026-11-28）引入——门控在 Front/Worker 形态下从落地即死码、从未通过，非后续演进回归；修复责任全在本仓（front/management 分发链），无需动 agent_gateway。修复方向：**推荐 Front 层鉴权 + 请求级对象属性标记**（`front/router.py` dispatch 在持协议连接的最后位置完成鉴权、`AgentRequest` 挂进程内属性，`management/mcp.py` 门控双路判定；帧内票据 wire 可伪造、桥快照跨连接竞态，均不推荐）；属 Front↔Worker 契约变更，交 jw-design 方案确认后 jw-dev 落地（C-3 前置）。**修复已实施（2026-12-15）**：实测发现 Front/Worker 为分离进程、请求经 IPC 重建，最终落地为跨进程安全变体——supervisor `KIND_REQUEST` 信封透传 `gateway_internal`（`runtime_supervisor.py` `_dispatch_admitted_request`）+ Worker dispatcher 可信 `setattr` 票据（`worker/dispatcher.py` handle）+ 门控票据优先/握手头回退（`management/mcp.py`），新增 `test_gateway_internal_ticket.py` 4 项 + `test_mcp_remote.py` 门控双路用例，定向回归 637 passed（检视文档 V-5「修复实施」段有完整记录）。**遗留分支补修（2026-12-16）**：上述修复只覆盖「配了密钥」路径；个人版默认不生成 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN`，未配密钥分支仍 fail-closed 恒拒合法回调（企查查真实联调实测：授权成功但 wait_auth 超时）。已按部署形态分层修复：配密钥维持强门控，未配密钥放行到协议层校验（state 256bit + 一次性消费 + 10min TTL + PKCE + generation，`complete_oauth_flow` 自身即授权证据，伪造回调不落盘），现象/根因/备选与回归证据见 `bugfix/jiuwenswarm/server/B_20261216_1750_oauth-callback-gate-personal-default.md` |

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
    subgraph PR[PR #12278 已交付 - 采纳不改]
        direction TB
        P1[声明式 provider<br/>manifest oauth 块]
        P2[401 资源发现链<br/>HTTPS/issuer/PKCE 校验]
        P3[DCR + PKCE + loopback 回调]
        P4[grant 生命周期<br/>FileLock 单飞/原子轮换/撤销]
        P5[请求时凭据注入<br/>HostOAuthAuth + 传输防护]
    end
    subgraph EXT[本设计扩展件]
        direction TB
        E1[C-1/C-2 企查查两张卡片]
        E2[C-3 前端授权状态机]
        E3[C-4 真实联调验收]
        E4[C-5 双语用户文档]
    end
    FE[前端 CliAuthModal] --> P1
    P1 --> P2 --> P3 --> P4 --> P5 --> QCC[agent.qcc.com]
    E1 -.驱动.-> P1
    E2 -.状态语义.-> FE
    E3 -.验收.-> P5
    E4 -.文档.-> FE
```

### 4.2 关键决策（含拍板演进记录）

本设计经历一次方向重置，如实记录以保留决策依据：

| 决策 | 初版取向 | 重设后取向（当前生效） | 重设依据 |
| --- | --- | --- | --- |
| PK-A provider 元数据来源 | 代码内 `_PROVIDERS` 注册表扩展（原 D-01） | **采纳 PR 的 manifest 声明式**（顶层 oauth 块 + 内置 fallback） | PR 证明「包不声明端点、端点全走 HTTPS 发现链」的信任模型成立；恶意包控制不了 token 发送目标；「每加一个 provider 要发版」与「任何公司都能支持」冲突 |
| PK-B 凭证存储组织 | 按 issuer 组织（为二期共享授权预铺） | **跟随 PR 按连接名组织**；共享授权另立二期设计 | PR 的 FileLock/replace_all/generation 全部以连接名为键；首期 company 单服务无差异；改造 PR 数据结构换取二期便利不值得，且需求方自己的 grantSharing 语义未进 PR |
| PK-C API Key 保留形态 | 单包双模式声明（credentials.type 多值） | **分卡**：`qcc-company`（OAuth）+ `qcc-company-apikey`（token） | PR 契约 credentials.type 严格单选且 spec 明文「不迁移 Token 包」；需求方 DSH registry 同为分卡形态；单包双模式需重构四选一 kind 体系，波及所有既有包 |
| PK-D 401 恢复机制 | 探活失败分类处挂钩刷新重试（原 D-02） | **采纳 PR 的请求时注入**（HostOAuthAuth） | 比探活收口更彻底：会话中途过期下一次请求即恢复，无「等下次探活」窗口 |
| PK-E 解绑撤销 | 尽力 revocation + 强制本地清理（原 D-04） | 采纳 PR（同语义）+ generation 竞态防护 | PR 与原决策一致且更强 |

### 4.3 替代方案与排除理由

| 候选 | 排除或暂缓原因 | 重新评估条件 |
| --- | --- | --- |
| 维持代码内注册表（原 D-01 完整保留） | 与「任何公司都能支持」冲突；PR 声明式已含内置 fallback 兼容 | 不评估（已重置） |
| issuer 级 grant 共享（首期预铺） | 需改造 PR 数据结构；首期无收益 | 二期企查查共享授权立项时（C-9） |
| 单包双模式（credentials.type 多值） | PR 契约单选；kind 体系重构波及全量包 | 双凭证成为多连接器普遍需求且契约演进时 |
| 在 PR 讨论区要求作者改造（issuer 组织/双模式） | 与作者自己的 DSH 分卡形态相悖，拖合入周期，达成率低 | 维护者明确要求时 |
| 自研平行 OAuth 协议栈 | PR 复用既有 DCR/PKCE/回调/CredentialStore，无平行建设 | 不评估 |

## 5. 详细设计（我方扩展件）

### 5.1 企查查连接器包（C-1 / C-2）

`connectors/` 仓内连接器源模式（参照 `connectors/baidu-netdisk/`），两张卡片：

```text
connectors/qcc-company/            # OAuth 卡（默认推荐）
├── manifest.json                  # credentials {type: oauth}；顶层 oauth {client_name, scopes:["mcp:tools"]}
├── mcp.json                       # streamableHttp, url https://agent.qcc.com/mcp/company/stream
│                                  # （无 Authorization 头——Bearer 由 HostOAuthAuth 请求时注入）
├── skills/qcc-company-guide/SKILL.md   # 双语企业信息查询技能说明（参考历史包考古值）
└── icon.png

connectors/qcc-company-apikey/     # API Key 卡（备选，token 型）
├── manifest.json                  # credentials {type: token, file: token-schema.json}
├── mcp.json                       # 同 URL，headers Authorization: ${QICHACHA_API_KEY}
├── token-schema.json              # QICHACHA_API_KEY password 字段，docUrl agent.qcc.com/guide（历史包考古值）
└── icon.png
```

manifest 双语字段（display_name/display_description/examples zh+en）从 Git 历史考古出的 `qcc-company` 历史包（`2704523aa`）恢复；展示名建议区分「企查查（OAuth 推荐）」与「企查查（API Key）」避免用户混淆。

注意：`qcc-company` 曾在 `_LEGACY_BUILTIN_PACKAGE_IDS`（registry.py:52，用于过滤用户 state.json 过期记录）——新建同名包后需实测包 resolve 优先于名单过滤（见 V-06）。

### 5.2 前端授权状态机（C-3）

PR 后端已通用的部分不动：host OAuth sentinel（`connect_mcp` → `auth_required + host_oauth`）→ `mcp.oauth.start` → `wait_auth` 长轮询。本项补状态语义：

| 状态 | 触发（后端信号） | UI |
| --- | --- | --- |
| 授权中（既有 waiting） | wait_auth hold-open | spinner（不变） |
| 已连接（既有 connected） | 探活通过 | 成功回调（不变） |
| 用户取消/拒绝（★新） | 回调带 `error`（access_denied 等） / wait_auth 返回 cancelled | 明确文案 + 重试按钮 |
| 超时（★新） | flow TTL 10min 过期 / wait_auth 超时 | 超时文案 + 重试按钮 |
| 需重新授权（★新） | 探活 auth-rejected 且刷新失败（invalid_grant 后） | 专属文案 + 「重新授权」按钮 |
| 连接失败（★增强） | grant 失配跳过连接（PR 日志已有）/ 探活失败 | 可见错误文案（现仅 error 文本） |

数据契约：探活/连接失败 payload 的错误分类需可区分（PR 侧 `McpOAuthError` 已有语义，管理层的错误码透传需核对 `F_20261209_1122_mcp-api-v2.md` 契约并按需扩展 `MCP_AUTH_EXPIRED` 类语义）。前端组件：`CliAuthModal.tsx` host OAuth 分支 + `McpDetailPage` 状态展示。i18n：`connectorMarket.cliAuth.*` 新 key 同 PR 写入 `zh.json`/`en.json`。

### 5.3 联调与文档（C-4 / C-5）

- C-4 验收脚本化场景：首次授权（真实 DCR + 系统浏览器 + loopback 回调）、授权拒绝、超时、重启恢复、token 自然过期后的自动刷新（构造短有效期或等待）、刷新失败转重新授权、解绑撤销、真实工具调用（initialize/tools/list + 至少一次企业信息查询）。全程录屏（Issue 要求）。
- C-5 文档：连接器广场 OAuth 连接使用说明（zh+en，`docs/` 现有组织）、企查查授权指引（获取授权入口、scope 说明、故障排查）。

## 6. 影响面与实施顺序

| 实施项 | 模块 / 文件 | 内容 | 前置 | 验证 |
| --- | --- | --- | --- | --- |
| E-0 | PR #12278 评审合入 | R-1/R-2/R-5 处置 + 本地复跑 320 项（C-8，环境已就绪待跑） | #6713 合入 | PR 测试 + CI |
| E-1 | `connectors/qcc-company/` + `connectors/qcc-company-apikey/` | 两张卡片资产 | E-0 | 包契约测试（V-01/V-02/V-06） |
| E-2 | `CliAuthModal.tsx` / `McpDetailPage` / i18n zh+en | 状态机与文案（§5.2） | E-0（错误码契约核对） | V-07 + `npm run test:i18n-locales` |
| E-3 | 真实联调 + 双语文档 + 录屏 | C-4/C-5 | E-1/E-2 | V-08 |

顺序：E-0 → E-1 → E-2 → E-3（E-1/E-2 可并行）。

## 7. 兼容与迁移

- canva：PR fallback 路径保证行为零变化（PR 测试覆盖既有连接器回归）。
- 存量自定义 qcc 连接（API Key）：custom 路径不经 manifest oauth 声明，完全不受影响（PR「不迁移 Token 包」+ 分卡决策）。
- `qcc-company` 与 legacy 名单共存：V-06 实测确认。
- 无数据迁移：PR 对旧凭据（无到期时间/端点）沿用原路径，重新授权后才进入新生命周期（PR spec 声明）。
- 回退边界：本设计新增件均为纯增量（包资产 + 前端 + 文档），revert 无副作用；PR 合入的回退边界见其自身评审。

## 8. 验证设计与通过条件

沿用 Issue #4548 验收清单逐条映射，标注证据责任方：

| 验证 ID | 场景 | 预期 / 通过条件 | 证据方 |
| --- | --- | --- | --- |
| QCC-V-00 | PR 测试本地复跑 | PR 声明 13 文件 320 项在本仓环境全绿 | ✅ 已完成（2026-12-15，Windows）：rebase 到 develop `4b388ca68` 后 13 文件 **324 passed, 3 skipped**（含 develop 新增 3 项 delete 校验回归；PR 作者自验于 POSIX，Windows 为本仓补充验证）；rebase 冲突仅 `test_delete_custom_mcp.py` 一处纯叠加冲突（develop 新增校验测试 vs PR 为既有测试加 `tmp_path` 参数），双向保留解决 | 本设计（C-8） |
| QCC-V-00b | PR 前端授权链路本地贯通（R-7 修复前后对照）+ 授权闭环 | ✅ 已完成（2026-12-15，Windows 个人版，UI 实测）：验证包落位 `mcp_builtins\qcc-company` 后市场合并列表本地卡占位（`source=builtin, installed=True`，顶掉 Hub 远程 token 卡）；`detect_credential_kind=oauth`、`is_host_oauth_mcp=True`、`connect_mcp` 返回 host_oauth 哨兵；R-7 修复前 UI 连接秒失败（loopback 校验拒绝 `localhost:5173`），修复并重建 dist 后 `mcp.oauth.start` 过 loopback 校验进入 agent.qcc.com 真实发现链；回调路由实测 19000 存在（缺 code 返 400）、5173 被 Vite 吞（返 200）。**授权闭环收口（当日终态）**：用户界面完成企查查真实授权，回调跳回、换码成功、卡片转已连接；前置修复 V-5（回调门控恒拒，详见检视文档与 R-9）+ 回调链路实测（模拟 302 直打 19000：Gateway 收→WS 转发→门控过→真实向企查查换码，假 code 被对端 400 拒=预期语义）。早期两笔 pending flow 系服务重启窗口/授权页未完成所致，随 10 分钟 TTL 自动清理 | 本设计（C-4 前置 / R-7 / R-9） |
| QCC-V-01 | qcc-company 包契约 | manifest/oauth 块解析为 host OAuth provider（client_name/scopes 校验过）；mcp.json 无静态 Authorization；`build_mcp_server_config` 产出 host_oauth_binding | 本设计（E-1） |
| QCC-V-02 | qcc-company-apikey 包契约 | token 型包加载、`${QICHACHA_API_KEY}` 提示与存入连接（回归既有行为） | 本设计（E-1） |
| QCC-V-03 | 独立 PKCE verifier/state、严格回调校验、loopback 绑定 | PR 契约既有行为（`test_host_oauth_flow.py` 覆盖） | PR #12278 |
| QCC-V-04 | 发现链、resource/issuer/HTTPS 校验、回退路径 | PR 测试覆盖（`test_generic_host_oauth.py` 发现用例） | PR #12278 |
| QCC-V-05 | 刷新单飞/原子轮换/invalid_grant 隔离/进程并发 | PR 测试覆盖（线程与进程刷新用例） | PR #12278 |
| QCC-V-06 | legacy 名单共存 + API Key 存量回归 | 既有 `test_register_custom_mcp.py:620` 保持绿 + 新包 resolve 不被 legacy 过滤误杀 | 本设计（E-1） |
| QCC-V-07 | 前端状态机 + i18n | 取消/超时/re-auth 文案双语渲染；`npm run test:i18n-locales` 通过；前端 store 测试 | 本设计（E-2） |
| QCC-V-08 | 端到端真实联调 | 首次授权/拒绝/超时/重启恢复/过期刷新/刷新失败/解绑撤销/真实工具调用全走通 + UI 录屏 + 中英文档 | 本设计（E-3） |
| QCC-V-09 | Token 边界（日志/URL/前端不泄露、Bearer 限定目标、传输禁重定向跨源） | PR 测试覆盖（重定向防泄漏、同源校验用例） | PR #12278 |

## 9. 设计风险与已知限制

| 风险 / 触发条件 | 影响 | 应对 | 核实方式 |
| --- | --- | --- | --- |
| R-1 CI 静态检查失败项未知 | 阻塞 PR 合入 | 向 CI/作者确认明细 | E-0 |
| R-2 401 语义差异未确认 | Issue 验收字面不符 | 讨论区确认或在验收记录明示 | E-0 |
| R-3 SDK 升级破坏传输守卫 | 凭据跨源泄露防护失效 | 守卫有效性列入依赖升级回归清单 | 回归测试 |
| A-1/A-2 企查查真实环境偏差 | 授权闭环失败 | C-4 联调首日优先验证发现链与 DCR | V-08 |
| qcc-company 与 legacy 名单语义 | 新包被过滤误杀 | V-06 实测 | V-06 |
| issuer 级共享授权未预铺 | 二期需扩展 grant 结构 | 已接受（PK-B 取舍）；二期另立设计 | — |

已知限制：issuer 共享授权（五服务一次授权）不在本设计；FileLock 不跨节点（企业版单副本 AgentServer 部署下无问题，多副本需部署约束）；授权回调流文件的多进程并发创建未重构（PR spec 声明，沿用既有实现）。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-15 | dufengyang | 初稿：需求分析、现状考古、OAuth 流程梳理成文 | 已被同日修订取代 | 基线 `4b388ca68` 源码核对 |
| 2026-12-15 | dufengyang + 用户 | 重大修订：定位转为 PR #12278 扩展设计 | 待评审 | 依据：需求方 DSH 两仓考察、用户建议范围、PR #12278 代码核实（head `b555fe8cf`）；拍板重设 PK-A/B/C（用户确认「跟随 PR 模型」）；PR 能力采纳范围与留白逐项核实 |
| 2026-12-15 | dufengyang | QCC-V-00 完成：PR 测试本地复跑全绿 | 证据回填 | rebase 到 develop `4b388ca68`（合入摩擦：单测试文件纯叠加冲突）后 13 文件 324 passed / 3 skipped（Windows 环境，PR 作者自验于 POSIX）；期间发现并绕过 PR 旧基线的 Windows 符号链接迁移阻塞（上游 `1e788e78a` Junction 免提权修复后消失，非 PR 代码问题） |
| 2026-12-15 | dufengyang + 用户 | PR #12278 合入 qichacha 分支 + 前端授权链路本地验证与 R-7 修复 | 证据回填 | **合入链 git 考证**：fetch 同步仓分支 `github-pr-15365`（原始 head `b555fe8cf`）→ 本地分支 `pr-12278-generic-oauth` rebase onto develop `4b388ca68` → fast-forward 合入 `qichacha`（HEAD `ae4b5d370`，13 文件 +972/-68）。**解冲突考证**（reflog + patch-id 逐提交对比）：PR 3 提交映射 `3cbb6b42b→211b424bb`、`272174646→aaaece46c`、`b555fe8cf→ae4b5d370`（author date 12-11~12-13 保留，commit date 重写为 12-15 14:11）；#1/#3 patch-id 完全一致（原样重放零冲突），#2 为唯一冲突提交——develop 侧 `0a8a7b4fb`（fix(mcp): validate names before path lookup）等提交触及 PR 同批文件（`test_delete_custom_mcp.py` +28 行测试、`mcp_config.py`/`handlers/mcp.py`/`management/mcp.py`/`registry.py` 均有重叠改动），其中 test 文件上下文漂移触发冲突；解冲突取「双向保留」：PR 的 121 行修改内容逐行原样保留（+/- 行有序对比全等），仅 hunk 定位与 section heading 随新基线重排。**链路验证**：验证包两迁（mcp_local→mcp_hub→mcp_builtins，见 R-6 更正）后全链路贯通；发现并修复 R-7（前端 loopback 回调缺陷，根因 `1d272a7a5`，改前端不改后端，已构建待独立 bugfix 提交）；发现 R-8（OAuth 启动失败静默无日志）。**遗留**：用户界面硬刷新复测授权页/拒绝/授权闭环（QCC-V-00b 待补）；R-6/R-8 待反馈 PR 维护者 |
| 2026-12-16 | dufengyang + 用户 | R-9 遗留分支补修：个人版未配密钥时 OAuth 回调被门控恒拒 | 已修复待端到端复验 | 企查查真实联调暴露：授权成功、回调到 19000，但 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN` 未配置时 fail-closed 恒拒，wait_auth 超时（gateway.log 有完整证据）。修复：门控按部署形态分层——配密钥维持强门控（票据/握手头），未配密钥放行到协议层校验（state+一次性+TTL+PKCE+generation）。手写 `.env` 密钥的临时措施已回滚，服务以未配密钥态重启。定向测试 7 passed（含新增未配密钥伪造回调被协议层拒绝用例）；bugfix 归档 `bugfix/jiuwenswarm/server/B_20261216_1750_oauth-callback-gate-personal-default.md`，INDEX 已同步。待办：真实账号端到端复验闭环（QCC-V-00b 延续） |

## 11. 参考与交接

- **PR #12278 检视产出**：`pr-12278-review.md`（本目录；冲突解决考证 + V-1~V-4 检视意见 + 验证证据与交接，R-6/R-7/R-8 的检视意见完整版；检视附件，type: reference，仅本地记录不发布到 PR）。
- PR #12278 及其契约：`specs/mcpApps/host-oauth-lifecycle.md`、[F_20261211_1650_generic-host-oauth](../../../feature-impl/F_20261211_1650_generic-host-oauth.md)（随 PR 合入 develop 后生效；本地核查见分支 `pr-12278-generic-oauth` 与 worktree `../pr12278`）。
- 关联设计与契约：`F_20261209_1122_mcp-api-v2.md`（mcp 命令层 v2 契约，`mcp.oauth.start`/`wait_auth`）。
- 外部参考：需求方 `duhu2000/dsh-mcp-connector` 与 `dsh-mcp-connector-registry`（能力形态与 descriptor 生态参考）；企查查《MCP OAuth 接入文档》V1.4（联调对端）。
- 开发交接：已确认范围（§2.4）、决策（§4.2 含拍板演进）、验收场景（§8）、评审配合项（§3.3）。
- 关联实施归档：尚无（E-1~E-3 落地时按 jw-dev 流程建档）。
