---
id: B_20261215_1433_mcp-env-resolver-empty-store
title: 凭证库为空时 ${VAR} 占位符不回退系统环境变量，连接器把字面量发出去
type: B
author: joker320
author_email: 1289657568@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/server/handlers/mcp.py
  - jiuwenswarm/server/management/mcp.py
  - tests/unit_tests/agentserver/mcp/test_mcp_config_placeholder.py
designs: []
design_note: 对齐 build_mcp_credential_resolver 与 connect_mcp 预检既有口径的一致性局部修复。
---

# MCP 凭证解析空库回退系统环境变量修复记录

## 现象与影响

issue #8477（Windows 桌面客户端 0.2.10）：自定义连接器请求头配 `Authorization: Bearer ${API_TOKEN}`，用户只在系统环境变量里配置 API_TOKEN、凭证库未给该连接器存过任何 token 时：连接前凭证预检通过（不弹凭证填写窗），实际请求却把 `Bearer ${API_TOKEN}` 原样字面量发给服务端，认证失败。由 MR !12229 检视意见发现——该 MR 新增表单文案"值取自本机同名环境变量"会引导用户走进这条路径。

## 关联设计与当前契约

无独立 D。`${VAR}` 解析契约：build_mcp_credential_resolver 的 docstring 自述 "CredentialStore(name) ∪ os.environ"——凭证库优先、系统环境变量兜底；占位符两处都无值时保持字面量（_resolve_string 的 `or m.group(0)`）。connect_mcp 预检（registry.py 自定义 MCP 分支）以 `key not in stored and not os.environ.get(key)` 判缺失，认系统环境变量。

## 根因与修复决策

同一"凭证是否已配置"判定两处口径漂移：空库早退 `if not stored: return None`（7ebebe3fe，2026-08-27 引入）在凭证库整个为空时不创建解析器，env 兜底整体失效——当时预检不认 env、会弹凭证窗，流程自洽；5b8267705（2026-12-01）预检改为认 os.environ 放行后未同步解析侧，裂缝成立。修复：去掉空库早退，resolver 始终按库优先、os.environ 其次取值；None 仅保留空 name 与凭证库不可用两种情形。拒绝备选：预检同步收紧成必须入库存值——系统环境变量是产品文档明示支持的配置方式，收紧属功能回退。影响面：无占位符的 MCP 零变化（无 `${}` 不触发替换）；不新增安全暴露面（库非空时任意 `${VAR}` 本就可读系统环境变量）。团队网关路径同口径受益：resolve_managed_mcp_url（team_mcp_auth.py 的 TeamGateway 组装）此前空库时因占位符解析不了返回 None、网关被静默跳过，现在 env 有值即可正常构建——与 #8477 的口径统一属正向延伸，排查团队 dynamic-token 问题时需知晓此变化。

English: build_mcp_credential_resolver no longer returns None on an empty credential store; ${VAR} placeholders now always resolve via store ∪ os.environ, matching connect_mcp's precheck which already counted env vars as provisioned (#8477).

## 调用点收敛（2026-12-16 桌面实测补充）

只修 build_mcp_credential_resolver 不够：桌面实测（env-only 配 `Bearer ${VAR}` 头连本地认证门控 demo）暴露 4 处旁路调用点仍发字面量——① probe_mcp_live_connection 内联了一份带旧 `if stored:` 空库守卫的 resolver 复制品，连接探测 401；②③ management/mcp.py 与 handlers/mcp.py 的 _pre_check_mcp_http_auth 孪生调 build_mcp_server_config 不传 credential_resolver，保存期探测 401；④ fetch_mcp_tools_via_temp_connection 只走 store-only 的 resolve_placeholders，连接成功后详情页拉工具 401。四处全部收敛到共享的 build_mcp_credential_resolver，并各补一条空库+env 场景的接线回归。教训：口径类修复必须审计全部旁路调用点（内联复制品是最常见漂移源），单测锁零件语义 ≠ 调用链接对，桌面实测做完才能判"修复已生效"。

English: desktop testing exposed four call sites bypassing the shared resolver (probe_mcp_live_connection's inline copy with the old empty-store guard, both _pre_check_mcp_http_auth twins built without a resolver, fetch_mcp_tools_via_temp_connection resolving store-only); all four converged onto build_mcp_credential_resolver, each locked by a wiring regression.

## 回归证据与适用范围

基线 upstream/develop a18758f19。`pytest tests/unit_tests/agentserver/mcp/test_mcp_config_placeholder.py tests/unit_tests/agentserver/mcp/test_mcp_config_by_names.py tests/unit_tests/common/test_mcp_config_yaml.py tests/unit_tests/agents/swarm/test_enterprise_team_mcp_config.py` 84 passed：改写锁定旧行为的 none_when_no_store_entry 用例（空库 env 回退 + None 仅剩空名/库不可用），新增 http 头端到端断言（auth_headers 拿到 Bearer 实际值、未配置占位符保持字面量）。调用点收敛后 test_mcp_config_placeholder 增至 19 passed（16 语义 + 3 接线：probe / temp-connection fetch / 预检孪生在空库+env 下都拿到实际值）。桌面实测 2026-12-16 全绿：HTTP header env 回退连接成功（demo 服务端收到 Bearer 实际值）、负向链路（库/env 均无值 → 连接预检判缺 → 凭证弹窗 → 错值干净报 401 不弹绿）、URL query token 解析、stdio env 同名直通、编辑保存回归。build_mcp_credential_resolver/_resolve_string、凭证预检判缺失逻辑或上述 4 处调用点变更时重跑回归。

## 防错模式与资料同步

同一语义判定（"凭证是否已配置"）在预检与运行时解析两处必须共用口径，口径变化需同步双端；本次由 test_mcp_config_placeholder.py 的用例把口径锁死。共用口径还必须收敛到唯一实现——本轮 4 处旁路（内联复制品、缺参调用、store-only 旧路径）就是口径漂移的实例，修口径类缺陷时先 grep 全部调用方。本文档为 `${VAR}` 解析契约（库 ∪ env、无值保持字面量）的留档锚点。

## 遗留与后续

- credential.py 的 resolve_placeholders 仅从库替换、不查 env，属另一条落盘入口的解析路径；fetch_mcp_tools_via_temp_connection 已在 build 阶段补共享 resolver 兜底，但其余直接调用方是否需要同口径留待观察。
- registry.py 的 _entry_missing_tokens（市场包 form-B 令牌门控）仍只查凭证库不认 env；自定义连接器不经过此路径，市场包如需 env 兜底需另行统一口径。
- _pre_check_mcp_server（handlers/management 双份，市场/内置安装链路调用）HTTP 分支直接手搓 McpServerConfig：headers 塞进 params.headers（openjiuwen 客户端只读 auth_headers）且不做占位符解析，带鉴权头的 HTTP 预检可能形同虚设，需单独核实是否有调用方依赖。
