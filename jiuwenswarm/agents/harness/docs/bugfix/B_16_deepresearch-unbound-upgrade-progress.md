# B_16 · 完整报告已交付却显示任务执行中断

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_16 / deepresearch-unbound-upgrade-progress |
| 修复日期 | 2026-12-01 |
| 关联缺陷 | BUG20261129421298 隔离回归发现的进度问题 |
| 关联规约 | [DeepResearch 四阶段快照](../specs/S_06_deepresearch-todo-persistence.md) |

## 现象与修复

真实 `glm-5.3` 完整报告升级请求 `f82dc254-e4a1-4ebf-9f1e-5e51576a6962` 已成功交付 HTML 和 Markdown，页面仍显示「任务执行中断」。没有父待办时，大纲正文能到达前端，但缺少大纲生命周期事件，主 Agent 模式同时抑制了用于收尾的阶段快照。前端把残留的未完成进度解释为中断。

启动时固定父待办归属。未绑定父待办时，主 Agent 模式使用当前请求的四阶段快照和大纲真实生命周期事件。进度不回写会话待办，研究文件仍交给主 Agent。失败未产出报告时不发全完成快照。

## 回归证据

`test_unbound_main_agent_closes_outline_and_stages_across_resume` 覆盖等待大纲确认、续跑成功和 SDK 失败。`test_main_agent_process_owner_is_persisted_and_not_rebound_on_resume` 覆盖有父待办和无父待办的状态固定。原实现分别缺少大纲完成事件和无父待办标记。`test_race_does_not_mark_stages_complete_if_report_preparation_fails` 覆盖停止与自然完成竞速时的产物失败。

在 JiuwenSwarm `e697ad2c06` 和 RelayClaw `2f0120691a` 的本地候选上，JiuwenSwarm 五份相关 pytest 测试共 714 项通过。用受控 SDK 输入生成的 22 条网关事件经过 Relay 事件适配、状态归集和 Web 组件渲染后，四个阶段、大纲和三个章节均完成，进度标题显示「任务执行完成」。候选变更的验证使用事件回放，真实模型请求为修复前的现象证据。

首次提交后以真实 `glm-5.3` 验收 SQLite 报告，同会话请求 `4fff0e35-946a-4de0-bca6-7983f9e148a3` 的四阶段完成快照抵达时，Relay 套用了独立研究的提前收流逻辑。随后抵达的文件和实际终帧被当作过期消息。两仓配套修复使用 `source="deepresearch_main_agent"` 区分研究进度与整体请求结束。新 Relay 能兼容旧的独立研究快照，应先于发送新标记的 JiuwenSwarm 版本更新。
