---
id: B_20261209_0849_revert-gateway-plugin-proxy
title: 撤销的 Gateway 插件改用公共转发、不再改协议枚举、复用开关解析
type: B
author: Song Haoran

modules: [jiuwenswarm/extensions/tool_revert]
files: [jiuwenswarm/extensions/tool_revert/extension.py, tests/unit_tests/test_tool_revert_gateway_plugin.py, docs/zh/项目与会话管理.md, docs/en/Project-Session-Management.md]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 撤销的 Gateway 插件改用公共转发、不再改协议枚举、复用开关解析

下文的例子：页面在聊天 `s1` 里点「撤销所选」，发出 `revert.apply`。

## 现象与影响

撤销插件（`jiuwenswarm/extensions/tool_revert/extension.py`）把页面的 `revert.*` 请求转给 AgentServer。它有三处自己造的轮子：

- **自己转发**：插件先调 `fetch_agent_unary` 拿结果，再自己调 `send_response` 回给页面。Gateway 已经有做这件事的公共函数 `proxy_unary_request`，专家团队插件就在用。自己转发的结果：
  - 这次请求没有 Gateway 的请求追踪记录；
  - AgentServer 返回失败却没带错误码时，页面收到 `BAD_REQUEST`（`fetch_agent_unary` 的默认值），看起来像是页面发错了。
- **改协议枚举**：绑定时用 `ensure_protocol_member` 往 e2a 的 `ReqMethod` 里加四个成员。其实不需要：web 通道收到不认识的方法时，自己会登记（`web_connect._parse_req_method`），`proxy_unary_request` 也接受字符串方法。改全局枚举是一个多余的副作用。
- **开关解析写了两份**：插件的 `is_enabled` 自己解析 `JIUWENSWARM_TOOL_REVERT`，AgentServer 侧在 `tool_revert_runtime.tool_revert_enabled` 里又解析一遍。以后改一处、漏一处，两个进程对"开没开"会有不同的答案。

用户看到的行为没有变化，问题在于维护和排查。

## 关联设计与当前契约

- 撤销设计见 agent-core 的 D-20261129-1937-tool-undo。
- Swarm 侧 `revert.*` 的入口、开关和错误码见 [F_20261130_1549](../../../../feature-impl/F_20261130_1549_tool-undo-drawer.md) 和用户文档《项目与会话管理》的撤销一节。
- 专家团队插件（`jiuwenswarm/extensions/expert_teams/extension.py`）是同类插件的现成写法：用一个 `StrEnum` 装方法名，交给 `proxy_unary_request` 转发。

## 根因与修复决策

1. **转发**：照专家团队插件的写法，改用 `proxy_unary_request`。
   - 超时仍是 600 秒，因为撤销要跑反向命令、重装包。
   - 会话仍取 `params.session_id`，没有时用连接上的会话。
   - `default_error_code` 设为 `INTERNAL_ERROR`：AgentServer 的撤销接口每次失败都带错误码，没带说明是服务端自己出了问题，不该说成页面请求不对。
   - 顺带得到：请求追踪；AgentServer 不可达时回 `SERVICE_UNAVAILABLE`，超时回 `AGENT_SERVER_TIMEOUT`（这两个码以前也有，现在由公共函数负责）。
2. **协议枚举**：删掉 `ensure_protocol_member`，四个方法名放进插件自己的 `_GatewayMethod`（`StrEnum`）。
3. **开关**：`is_enabled` 直接调 `tool_revert_runtime.tool_revert_enabled`。这个模块顶层只导入标准库，Gateway 进程导入它不会带进 core 或 AgentServer 的其他模块（已核对 `sys.modules`）。

没有改的：方法注册不加 `local_only=True`。现在请求先经 Gateway 的路由判断，`revert.*` 不在转发名单里，最后落到插件。这和改动前一致，加 `local_only` 会改变路由顺序，不属于这次的范围。

## 回归证据与适用范围

新增 `tests/unit_tests/test_tool_revert_gateway_plugin.py`，8 项：
- 绑定后注册四个方法；`revert.plan` 发出的请求方法、会话（取 `params` 里的 `s1`，不取连接上的）、用户和参数都对，成功结果原样回给页面。
- AgentServer 的 `REVERT_REFUSED` 和原因原样回给页面；没带错误码的失败回 `INTERNAL_ERROR`。
- `revert.apply` 的超时是 600 秒。
- 绑定后 e2a 的 `ReqMethod` 里没有 `revert.plan`。
- 开关取 `1`、` On `、`0`、空串时，插件和 AgentServer 的判断一致。

结果：
- 新代码：8 项通过。连同其他撤销测试和专家团队测试共 62 项通过；另有 2 项失败，是工作区里别的会话尚未提交的权限用例，不在本次提交内。
- 旧代码：3 项失败——成功回包的字段、无错误码时的 `INTERNAL_ERROR`（旧代码给 `BAD_REQUEST`）、协议枚举（单独运行时失败；同一进程里先跑别的用例，枚举已被旧代码改过，这一项会跳过）。

没有做的验证：真实页面验收。

## 防错模式与资料同步

- 新插件转发单个请求时，先找 `proxy_unary_request`；协议包没有的方法名用插件自己的 `StrEnum`，不改协议枚举。
- 同一个开关在两个进程里读，只保留一个解析函数。
- 已同步：用户文档中英文补上 Gateway 自己返回的三个错误码。

## 遗留与后续

无。
