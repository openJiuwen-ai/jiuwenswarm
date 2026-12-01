# B_15 · 精简报告升级恢复 DeepResearch 技能

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_15 / deepresearch-upgrade-skill-expiry |
| 修复日期 | 2026-12-01 |
| 关联缺陷 | BUG20261129421298 |
| 关联规约 | [技能生命周期](../../../../server/runtime/skill/docs/specs/S_05_agent-skill-rails.md) |

## 现象与根因

精简报告交付后，升级请求可能恰好触发会话技能过期。主 Agent 的工具过滤随后移除
`deepresearch_execute`。服务端已校验过升级动作和来源报告，但这个信号此前只在报告工具开始执行后使用。
复用的 Flash 执行任务还可能继承上一条请求的 ContextVar，因此升级动作从适配器的当前会话请求快照读取。

## 修复

结构化升级请求在首次模型调用前复核同一会话的来源报告。技能未激活时，用 AbilityManager
调用 `skill_tool`，沿用现有权限、审批续跑和技能状态回调。工具仍在启动时校验同一份来源。
明确失败或被门禁否决的技能加载不写入激活状态。普通聊天沿用原过期规则。

## 验证

`test_brief_upgrade_restores_expired_skill_before_first_model_call` 使用真实 AgentCore
循环和工具过滤，替换模型和 SDK I/O。基线首个模型调用缺少报告工具。修复后第一次实际模型
调用即可看到报告工具，SDK 启动一次。用例同时覆盖旧请求 ContextVar、交互审批续跑、来源报告变化、技能读取失败和普通消息。
