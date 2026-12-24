---
id: B_20261224_1111_swarmflow-gate-config-get-empty-identity
title: 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略
type: B
author: taoliankuan123
author_email: 467460833@qq.com
modules:
  - jiuwenswarm/server/runtime/gateway_adapter
  - jiuwenswarm/enterprise/team
  - tests/unit_tests/agentserver
  - tests/unit_tests/server
files:
  - jiuwenswarm/server/runtime/gateway_adapter/config_adapter.py
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/enterprise/team/swarmflow_policy.py
  - tests/unit_tests/agentserver/test_config_panel_reads.py
  - tests/unit_tests/agentserver/test_session_swarmflow_config.py
  - tests/unit_tests/server/test_gateway_adapter.py
designs: []
design_note: 修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。
---

# 管理面 swarmflow 条件策略下 web 欢迎页工作流开关不显示

## 现象与影响

GitCode issue #8769：管理面 swarmflow 配置的「匹配范围」不是全员（如
`user_id in ('test')`）时，test 用户登录 web，欢迎页不显示 swarmflow
工作流开关；「匹配全员」时开关正常。会话内 swarmflow 执行不受影响
（chat 链路按真实请求身份解析策略），只有欢迎页首屏开关瞎了。

## 根因

web 欢迎页开关可见性的权威信号是 `config.get` 响应里的
`swarmflow_allowed`（前端 `App.tsx` → `parseSwarmflowGate`，键为
`"false"` 即隐藏），由 server 层 `overlay_swarmflow_gate` 在响应上叠加。
该叠加调用 `resolve_enterprise_swarmflow(None)`——`request=None` 的契约
语义是「空 OwnerIdentity，仅命中无条件策略」：

- 「匹配全员」= 无条件行（match_expr 为空）→ 空身份也命中 →
  `allowed=true` → 开关显示；
- `user_id in ('test')` = 条件行 → 空身份不命中 → policy=None →
  fail-closed `swarmflow_allowed="false"` → 开关隐藏。

匹配器本身（`coerce_match_expr` → `e2a.match_expressions.matches`）、
策略存储（`team_swarmflow_policy`）与管理面下发均无问题，缺陷只在
config.get 这一步没有把请求身份传进策略解析。

第二个缺口：身份即使想传，`request_identity` 也取不到——gateway 对
`config.get` 等非会话代理请求不写 routing metadata，身份按协议约定承载在
envelope 独立 `user_id` 字段（`proxy_unary_request` →
`e2a_from_agent_fields(user_id=...)`；WS 分发时由认证连接注入，gateway
侧注释声明其为「路由/观测唯一权威」），而 `request_identity` 只读
`metadata`/`params`。仅修第一处会在第二处继续判空。

## 修复

1. `config_adapter.overlay_swarmflow_gate(channel, request)`：签名增加
   request 形参，策略解析改传真实请求；`_config_get_with_gate` 闭包透传
   `ConfigAdapter.handle` 的原始请求（issue #8769）。该执行面 overlay 服务
   gateway 代理到 AgentServer 的 runtime 通道，不服务 web 控制面首屏
   （见修复 3 的路径判定）。
2. `enterprise/team/swarmflow_policy._resolve_request_identity`：metadata
   未携带 `user_id` 时回退 e2a envelope 的独立 `user_id` 字段；metadata
   里的 user_id 仍优先（会话请求两路身份一致，回退不改变既有语义）。
3. `server/control/config_service`（检视意见采纳，2026-12-24）：web
   CONFIG_GET 实际走 front 路由 `MethodRouter → handle_config_request`
   控制面，不经执行面 ConfigAdapter。新增
   `_overlay_swarmflow_gate_for_request`：CONFIG_GET 响应在
   `_get_panel_shared()` 之后按请求身份调
   `resolve_enterprise_swarmflow(request)`，叠加
   `swarmflow_allowed`/`swarmflow_default_enabled`（语义镜像 worker
   overlay：企业版 only、解析异常 fail-closed、to_thread 工作线程无事件
   循环故 asyncio.run 安全）。get_panel 的共享发射维持空身份基线——
   `_PANEL_READS` 合并缓存要求 payload 身份无关，per-user 键不能内嵌。

## 验证

- `tests/unit_tests/agentserver/test_session_swarmflow_config.py`：新增
  envelope user_id 回退命中条件策略、metadata user_id 优先序两例。
- `tests/unit_tests/agentserver/test_config_panel_reads.py`：overlay 四个
  既有用例补 request 形参；新增全链路两例（桩 `get_team_swarmflow_policy_service`
  + `run_team_store` 直调，隔离部署 DB 配置）——`user_id in ('test')` 对
  test 用户 `swarmflow_allowed="true"`、对其他用户 fail-closed 且不下发
  default 键。
- `tests/unit_tests/server/test_gateway_adapter.py`：新增接线用例，
  断言 `ConfigAdapter.handle` 的 config.get 把原始请求透传给 overlay；
  用例 docstring 明确范围——web 控制面 CONFIG_GET 不经执行面
  ConfigAdapter，该用例只覆盖代理路径透传契约（检视意见采纳）。
- `tests/unit_tests/agentserver/test_config_panel_reads.py`：新增控制面
  CONFIG_GET 用例四例（web 实际生效入口的回归）——原始请求透传给
  策略解析、共享面板空身份基线被请求级覆盖且不污染共享 dict、解析异常
  覆盖基线 fail-closed、个人版不叠加不新增键。
- 命令：`uv run pytest tests/unit_tests/agentserver/test_session_swarmflow_config.py
  tests/unit_tests/agentserver/test_config_panel_reads.py
  tests/unit_tests/server/test_gateway_adapter.py -q --no-cov`
  → 160 passed（2026-12-24 检视修复后复跑；此前记录的
  `test_upload_chunk_concurrent_same_name_does_not_clobber` 存量失败实为
  本机 .venv 落后于分支 agent-gateway pin 所致，`uv sync` 对齐后通过，
  非 Windows 平台问题）。

## 遗留与关联

- 三处 config.get 门禁实现（执行面 worker overlay、gateway 本地 handler、
  控制面 config_service）均已按请求身份修复；gateway 本地 handler 在
  agent-gateway 仓同名 fix 分支。
- 关联 issue：GitCode #8769；同一身份契约参考 gateway 侧
  `proxy_unary_request` 的 envelope.user_id 声明。
