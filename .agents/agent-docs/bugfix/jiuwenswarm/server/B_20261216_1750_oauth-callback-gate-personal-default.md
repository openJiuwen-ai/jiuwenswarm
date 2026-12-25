---
id: B_20261216_1750_oauth-callback-gate-personal-default
title: 个人版未配共享密钥时 OAuth 回调被内部 token 门控恒拒，授权闭环卡在 wait_auth 超时
type: B
author: dufengyang
author_email: dufengyang@h-partners.com
modules:
  - jiuwenswarm/server
files:
  - jiuwenswarm/server/management/mcp.py
  - tests/unit_tests/gateway/test_mcp_remote.py
designs:
  - D-20261215-1106-qcc-mcp-oauth
design_note: R-9 修复（IPC 票据透传）只打通了"配密钥"路径；本缺陷是其遗留的"个人版默认未配密钥"分支。门控分层决策未独立立项，随本修复一并记录。
---

# 个人版未配共享密钥时 OAuth 回调被内部 token 门控恒拒，授权闭环卡在 wait_auth 超时

## 现象与根因

企查查 OAuth 卡片（host OAuth，PR #12278 链路）点击连接后，浏览器跳转
agent.qcc.com 授权页并显示授权成功，但回调未落到卡片——前端 wait_auth
一直等待，flow 10 分钟 TTL 过期后显示失败。

`gateway.log` 证据（回调实际已到达 Gateway 19000）：

```
[MCP OAuth] callback failed: gateway internal actions require a
connection-level token (set JIUWENSWARM_GATEWAY_INTERNAL_TOKEN
on both Gateway and AgentServer)
```

链路：浏览器 302 → Gateway 19000 `/mcp/oauth/callback` → Gateway 经内部
action `command.mcp oauth_callback` 转发 AgentServer 换码 → **门控拒绝** →
flow 停在 pending → wait_auth 超时。

根因：`_command_mcp_oauth_callback`（`management/mcp.py`）的
`X-Jiuwen-Gateway-Internal` 连接级门控在 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN`
**未配置**时 fail-closed（`not expected` 即拒）。该密钥是企业部署的运维
配置项，个人版默认安装不生成、`.env` 模板也不含——R-9 的 IPC 票据修复
（supervisor 信封透传）只打通了"配了密钥"的路径，"未配密钥"分支把合法
回调也拦在门外：协议层（state/一次性/TTL/PKCE）本可独立完成授权校验，
却没有机会执行。

影响面：所有 host OAuth 型 remote MCP 包（canva 内置 provider 例外——
其回调走 Gateway 进程内的 provider 注册表，不经 AgentServer 内部 action）。

## 修复决策

门控按密钥是否配置分层：

- **配置了密钥**（企业部署）：维持原连接级强门控不变——握手头/IPC 票据
  比对，不匹配即 fail-closed。纵深防御保留。
- **未配置密钥**（个人版默认）：放行到协议层校验。`complete_oauth_flow`
  （`oauth_flow.py` `complete`）自身携带 OAuth 回调的完整授权证据：

  | 保护 | 实现 |
  |---|---|
  | state 随机不可爆破 | `secrets.token_urlsafe(32)` 查 pending flow 表 |
  | state 比对 | `hmac.compare_digest`（常量时间） |
  | 一次性消费 | pending→processing→complete，重放抛 already completed |
  | 时效 | flow TTL 10 分钟自动清理 |
  | 换码防伪 | PKCE verifier 仅服务端持有，伪造 code 换不出 token |
  | 解绑竞态 | generation 比对，旧回调无法复活凭据 |

  伪造/重放的 callback 在协议层抛 `McpOAuthError`，错误冒泡为 `ok=False`
  (`MCP_INTERNAL`)，凭据不落盘；只有持有真实 state 的合法回调才走到
  `_persist_grant` 加密写入。

考虑过的备选：

1. **保留 fail-closed，靠文档指引个人版手配 `.env` 密钥**——已实测可行
   （写入 token 后重启、回调闭环通过），但把部署配置当安全前提违背
   "个人版开箱即用"的产品定位，且用户无从知道该设密钥（错误文案藏在
   授权失败之后）。拒绝。
2. **个人版默认自动生成持久密钥**（init 时写入 `.env`）——需要处理
   既有工作区的升级注入、多实例隔离与密钥轮换，收益与复杂度不匹配：
   协议层校验已足够。拒绝（企业部署仍可显式配置获得强门控）。
3. **区分 oauth/token 分别门控**——不成立：该门控拦的不是 MCP 凭证类型
   （API Key 型无回调不经此路径），是 Gateway→AgentServer 内部转发通道；
   需要分层的是"部署形态"（是否配密钥），不是"凭证类型"。已在正文澄清。

## 验证

- `pytest tests/unit_tests/gateway/test_mcp_remote.py
  tests/unit_tests/agentserver/test_gateway_internal_ticket.py`：
  **7 passed**（2026-12-16，Windows）。
  - `test_server_oauth_callback_branch_is_async` 更新：未配密钥分支由
    fail-closed 断言改为放行断言（协议层兜底）。
  - 新增 `test_server_oauth_callback_unconfigured_falls_back_to_protocol_gate`：
    未配密钥时伪造回调（state 未知）在协议层被拒，凭据不落盘。
  - IPC 票据 4 项回归全绿（票据属性/握手头路径不受影响）。
- 真实链路（qichacha 分支本地，企查查 OAuth 卡片）：
  - 修复前：授权成功 → 回调被拒（gateway.log 上述报错）→ 超时失败。
  - 手配密钥验证通道（已回滚）：写入 `.env` 后重启，回调闭环通过。
  - 修复后未配密钥的端到端回调用真实账号重新连接验证（待用户执行，
    服务已于 17:44 以未配密钥态重启）。

按仓库约束未运行格式化/静态检查。

## 遗留

- 企业部署文档需要补充 `JIUWENSWARM_GATEWAY_INTERNAL_TOKEN` 配置指引
  （配了即启用强门控；不配走协议层校验）——归运维/部署文档，不在本模块。
- R-6（mcp_local 根不被 credential 解析识别）、R-8（OAuth 启动失败静默
  无日志）仍待反馈 PR #12278 维护者，见 design.md §3.3。
- 若未来个人版引入不可信多用户共享 AgentServer 的形态，应重估协议层
  兜底是否充分（当前单用户桌面/个人版假设下 state 机制足够）。
