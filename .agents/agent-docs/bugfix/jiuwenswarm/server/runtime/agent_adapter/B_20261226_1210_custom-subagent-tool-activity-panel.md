---
id: B_20261226_1210_custom-subagent-tool-activity-panel
title: 自定义子智能体工具调用与结果不在 Web 右侧面板显示
type: B
author: yangtao
author_email: waiti518@163.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/code_agent_rail.py
  - jiuwenswarm/agents/harness/common/rails/custom_subagent_tools_hook.py
  - jiuwenswarm/server/hooks/user_hook_rail.py
  - jiuwenswarm/server/worker/lifecycle.py
  - tests/unit_tests/agentserver/test_custom_subagent_activity_wiring.py
designs: []
design_note: 修复子智能体活动事件上报与自定义子智能体工具解析，未设独立设计文档。
---

# 自定义子智能体工具调用与结果不在 Web 右侧面板显示

## 现象

Issue #8971：在单 Agent 模式下委派给自定义子智能体（如 `code_review_agent`）后，主对话里能看到子智能体执行过工具，但右侧“子智能体”面板只显示“思考”行，工具调用与工具结果均不出现；刷新会话后依然缺失。与之相对，内置浏览器/计算机子智能体（#8637 已修）和 general-purpose 子智能体可以正常显示工具。

## 根因

1. 右侧面板的 `chat.subagent_activity` 来自子智能体流中的 `tool_call` / `tool_result` 事件。general-purpose 继承根 Agent 的 `JiuSwarmStreamEventRail`，browser/cua 在构造 `SubAgentConfig` 时显式挂载了 `SubagentToolActivityRail`；自定义子智能体在 `_agent_def_to_subagent_config()` 中构造的 `SubAgentConfig` 没有任何 rail，只有 ReAct 推理产生的思考分片被 `ActivityProjector` 投影到面板。
2. 代码模式（PTC）下自定义子智能体由 `CodeAgentRail` 的 `AgentTool._create_sub_agent()` 创建，同样没有挂载 `SubagentToolActivityRail`。
3. 在 0.2.12 与 develop 锁定的 openjiuwen 版本中，`DeepAgent.create_subagent()` 会把 `spec.tools` 直接交给 `create_deep_agent()`，后者只接受 `Tool` / `ToolCard` 实例；`_agent_def_to_subagent_config()` 仍传入工具名字符串（如 `Read`、`Grep`、`*`），导致 agent 模式自定义子智能体在 spawn 阶段即抛出 `'str' object has no attribute 'name'`，无法进入实际工具执行与活动上报。该问题在 release 基线隔离实例复现时先于面板缺失暴露，是同一自定义子智能体路径的前置阻塞。
4. 通配符场景的 `disallowed_tools` 依赖挂在 `SubAgentConfig` 实例上的宿主标注传递到 spawn 时解析；配置用户 hooks 时 `UserHookRail._propagate_hooks()` 会用 `dataclasses.replace()` 克隆 spec 以挂载继承 hook，只复制声明字段，标注丢失，通配符展开不再排除禁用工具。

## 修复决策

1. `_agent_def_to_subagent_config()` 返回的 `SubAgentConfig` 挂载 `SubagentToolActivityRail()`，与 browser/cua 保持同一上报语义；general-purpose 继续继承根 rail，不重复加挂，避免重复活动事件。
2. `AgentTool._create_sub_agent()` 为代码模式自定义子智能体传入同样的 `rails=[SubagentToolActivityRail()]`，不覆盖 `create_deep_agent()` 自动补齐的默认 rails。
3. 新增 `custom_subagent_tools_hook.py`，在 worker 生命周期安装 `DeepAgent.create_subagent` 包装钩子：仅对含工具名字符串的自定义 `SubAgentConfig` 生效，spawn 时从父 Agent 的 `ability_manager.list()` 读取实时工具卡片（包含初始化阶段才注册的 SysOperation 文件/检索工具），把自定义子智能体定义里的显示名或内部名映射为 `ToolCard`，过滤 `DISALLOWED_FOR_SUBAGENTS`（包含 `task_tool`、`subagent_spawn` 等实际委派工具名），并按定义排除 `disallowed_tools`（`tools: *` 通配符展开时同样生效）。空 `tools` 保持为空，内置子智能体不会继承父工具；代码模式 `AgentTool` 的空工具列表也不再回退为通配符。解析结果幂等写回同一 `SubAgentConfig`，不影响显式传入的 `Tool` / `ToolCard` 列表。宿主侧克隆 spec 统一走 `clone_subagent_spec()`，`UserHookRail._propagate_hooks()` 在挂载继承 hook 克隆 spec 时保留禁用工具标注。
4. 只读自定义子智能体使用 `Read` / `Grep` / `Glob` 工具名即可解析为 `read_file` / `grep` / `glob` 并限制在只读集合内。

## 验证

- release（`releases/0.2.12`，隔离实例 `i8971rel`，Web 端口 6173）：修复前自定义子智能体 spawn 报 `'str' object has no attribute 'name'`（已留存 worker 日志）；修复后真实网页新会话委派 `code_review_agent`，WebSocket 收到 `chat.subagent_activity` 的 `tool_call` 与 `tool_result`（glob/grep/read_file 成对出现），右侧面板展开可显示工具行与结果；重新打开该会话（刷新恢复）后工具记录仍完整展示。
- develop（隔离实例 `i8971dev`，Web 端口 7173）：同样场景收到 6 组 `tool_call` / `tool_result`（含返回错误文本的 `read_file` 片段），面板按调用顺序展示工具与结果文本，无重复活动条目，重开页面后仍可看到完整记录。
- 后端单测：`test_custom_subagent_activity_wiring.py` 覆盖 rail 挂载、显示名/通配符/disallowed 解析、通配符与 `disallowed_tools` 组合、配置用户 hooks 后克隆 spec 仍保留禁用工具标注、空工具列表保持为空、委派工具名排除、幂等解析、代码模式 AgentTool rail 挂载；develop 该文件 16 passed（本机 Windows 无 bash，`test_subagent_hooks.py` 中 4 个依赖 bash 的用例无法在本机验证）。
- 前端测试：release `npm run test:subagent-activity`（14 passed）、`test:subagent-store`（41 passed）、`test:subagent-history`（57 passed）；develop 三套分别为 14 / 41 / 60 passed。
