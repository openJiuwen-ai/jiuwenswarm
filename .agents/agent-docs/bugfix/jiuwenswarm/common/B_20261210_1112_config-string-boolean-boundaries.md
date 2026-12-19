---
id: B_20261210_1112_config-string-boolean-boundaries
title: 配置读取边界的字符串 "false" 被解析为 true
type: B
author: liujiayu75
author_email: liujiayu29@huawei.com
designs: []
design_note: 沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。
modules:
  - jiuwenswarm/common
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/agents/harness/common/memory
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/handlers
  - jiuwenswarm/server/management
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/common/config_panel/tui_models_handlers.py
  - jiuwenswarm/common/hooks_config.py
  - jiuwenswarm/agents/harness/common/memory/dreaming/sweeper.py
  - jiuwenswarm/agents/harness/common/memory/external_memory_builder.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/handlers/mcp.py
  - jiuwenswarm/server/management/mcp.py
  - jiuwenswarm/server/runtime/mcp/state_store.py
  - tests/unit_tests/common/test_config_string_boolean_boundaries.py
  - tests/unit_tests/agentserver/mcp/test_mcp_state_store.py
  - tests/unit_tests/agentserver/mcp/test_mcp_dual_source_routing.py
  - tests/unit_tests/agentserver/memory/test_external_memory_builder.py
  - tests/unit_tests/agentserver/test_session_swarmflow_config.py
---

# 配置读取边界的字符串 "false" 被解析为 true

## 现象与影响

多个配置读取入口使用 Python 内置 `bool(value)` 转换开关值。`bool("false")`、`bool("0")`、`bool("no")`、`bool("off")` 都为 `True`，因此以字符串形式进入的配置会把“关闭”读成“开启”：

- `react.subagent_runtime.enabled: "false"` 仍启用持久化子 Agent 工具；
- 扁平模型 payload 的 `verify_ssl: "false"` 保存为 `true`，自签名/内网 HTTPS 端点连接失败，Web 与 TUI“测试连接”也会强制校验证书；
- MCP `enabled`、sandbox `use_random_token`、hooks `disable_all_hooks`、team `enable_swarmflow`、memory dreaming / external memory 开关被静默反转；
- 所有入口都不报错，只表现为“配置写了但不生效”或开关行为相反。

普通未加引号的 YAML 由 PyYAML 解析为 Python `bool`，通常不触发；问题主要出现在带引号的 YAML、JSON/RPC 参数、HTTP query、环境变量替换，以及前端/扩展构造的扁平 payload。

## 关联设计与当前契约

无独立设计。仓库已有 `coerce_config_bool(value, default)`（`jiuwenswarm/common/config.py`），支持 `"true"/"1"/"yes"/"on"` 与 `"false"/"0"/"no"/"off"/""`，无法识别的值回退到调用方默认值。本修复只把配置读取入口接到该函数，解析契约不变。

关联 Issue #8061。TeamSkills `force` 的同类问题已由 #11891 修复，本记录不重复覆盖；#5725、#5881、#5716 属其它入口，另行跟踪。

## 根因与修复决策

根因是配置边界缺少统一的字符串布尔解析：配置值来源可能是 JSON、RPC、HTTP query、env 或带引号 YAML，但读取处直接使用 `bool(value)`，按“非空即真”判断。

修复决策：

- 所有列出入口改用 `coerce_config_bool(value, default)`，`default` 保持该配置项原有缺省值；
- `None` 的处理保持入口原有语义：原先回退默认值的仍回退默认值，原先 `bool(None)` 即为关闭的（MCP `enabled`、mem0 `rerank`、jiuwen `infer_turns`）显式 `null` 仍为关闭；真实 `bool`、`int`、`float` 行为不变；未知字符串不再按真值规则静默转换为真；
- MCP `enabled` 区分“键缺失”（默认 `True`）与“键存在但为 null/字符串”（按解析结果），保持原有缺失语义；`command.mcp` add/update 的 `_normalize_mcp_payload` 在进入 `upsert_mcp_server` 前也会归一 `enabled`，Web 与 management 两条主链路的归一同样改用 `coerce_config_bool`，否则字符串会在 handler 层先被反转；直连更新 config.yaml 的 `upsert_mcp_server_in_config` 在写入前把字符串/`null` 归一为布尔，启动时的 `extract_enabled_mcp_server_entries` 也兼容历史 YAML 中的 `"false"`；`get_mcp_servers()` / `get_mcp_server_config()` 在共享读取出口统一归一 `enabled`，command.mcp 与 management 的 list/show/tools/add/update/enable/disable 判断也显式使用同一解析函数，避免读取、展示和重载判定口径分裂；`state_store.upsert_mcp_record` 与 `record_to_mcp_entry` 分别在 state.json 写入/读取边界归一 `enabled`，兼容历史字符串值且避免 `record_to_mcp_entry` 的 `bool()` 预反转；
- `verify_ssl` 的保存路径与 Web/TUI“测试连接”路径使用同一解析函数，两侧结果一致；
- team swarmflow 在 `_resolve_session_swarmflow_config` 收敛 request params、persisted metadata 和 config.yaml 三个来源，避免上游先把 `"false"` 转成 `True`，`team_manager` 再解析已无意义；`_persist_swarmflow_gate_snapshot` 的持久化镜像与 TUI 配置回显也使用同一解析，避免面板显示与生效值不一致；
- dreaming 的环境变量与 YAML 值共用同一词汇表（`"on"` / `"off"` 不再出现 env 与 YAML 结果不一致）；
- external memory 的 `rerank` / `infer_turns` / `save_assistant_turns` 同样接入：键缺失保留原默认值（`rerank` / `infer_turns` 为 `True`），显式 `null` 保持原有“关闭”语义。

## 回归证据与适用范围

0.2.11 回移基线：`upstream/releases/0.2.11@9d240e4c5`。

定向测试：

```text
tests/unit_tests/common/test_config_string_boolean_boundaries.py
43 passed

tests/unit_tests/agentserver/mcp/test_mcp_state_store.py
24 passed

tests/unit_tests/agentserver/mcp/test_mcp_dual_source_routing.py
tests/unit_tests/agentserver/memory/test_external_memory_builder.py
tests/unit_tests/agentserver/test_session_swarmflow_config.py
97 passed

tests/unit_tests/test_config.py
tests/unit_tests/common/test_hooks_config.py
tests/unit_tests/common/test_config_string_boolean_boundaries.py
269 passed, 1 deselected
```

其中 `test_fresh_workspace_init_does_not_create_logs_in_working_directory` 在 Windows 非交互 pytest 环境中因初始化确认读取 stdin 得到 EOF 被排除；该用例不在本次配置布尔改动路径内。

新增覆盖：

- `"false"` / `"0"` / `"no"` / `"off"` / `""` 与 `"true"` / `"1"` / `"yes"` / `"on"` 在 subagent runtime、`verify_ssl`、sandbox token、hooks、dreaming、MCP、swarmflow 各入口的解析结果；
- `verify_ssl` 扁平 payload 保存路径与 Web/TUI 测试连接入口；
- MCP 字符串 `enabled: "false"` 写入 state.json 后保持禁用；历史 state.json 中的字符串 `"false"` 经 `record_to_mcp_entry` / `get_mcp_servers()` 读取后仍为禁用；
- `command.mcp` 与 management 的 `_normalize_mcp_payload` 不再把字符串 `"false"` 预先反转为 `True`，显式 `null` 与旧 `bool()` 语义一致保持禁用；
- 历史 YAML / state.json 条目经 `get_mcp_servers()` / `get_mcp_server_config()` 读取后 `enabled` 已为布尔值；字符串 `"false"` 不出现在 command.mcp 的启用列表，enable 动作将其旧状态读为 `False` 并触发 reload；management 路径使用相同的旧状态与重载判断；
- 直连更新 config.yaml 时字符串 `"false"` 落盘为布尔 `false`，启动筛选不会注册历史 YAML 中的 `"false"` / `null` 条目，键缺失仍默认启用；
- mem0 `rerank` 与 jiuwen `infer_turns` 的显式 `null` 保持关闭，键缺失仍为默认启用；
- swarmflow 的 config.yaml、request params、persisted metadata 三个来源均不被字符串反转；
- swarmflow 持久化镜像与 TUI 回显在 `"false"` 下保持关闭。

未覆盖：真实浏览器/TUI 界面点击；接口层解析已由 handler 和配置读取函数覆盖。整包 `tests/unit_tests/common` 与 memory 目录在本地还有 5 个文件因已安装 `openjiuwen` 缺少 `SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY` 无法收集，与本变更无关，未计入验证结果。

## 防错模式与资料同步

配置/外部输入中的布尔开关必须使用 `coerce_config_bool(value, default)`，不能用 `bool(value)`；默认值按配置项原有语义传入，不要统一写成 `False`。内部已类型化为 `bool` 的参数和“非空即真”的容器判断不属于该模式。

本次同步新增本 B 记录并运行文档索引生成；未修改 spec，因为配置项、默认值和对外行为契约未变，只是修正字符串解析。

## 遗留与后续

`owner_scopes.py` 的 `avatar_mode` 请求元数据仍未接入统一解析，按 Issue #8061 的范围边界保留原状。R-12（扁平模型 `supports_vision` / `custom_headers` 丢失）和 R-10（TUI `models.list` 返回 `null`）是独立缺陷，未在本变更中处理。
