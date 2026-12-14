# 同一 pptx-craft 技能的整流程与分段调用兼容

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_30 |
| 日期 | 2026-12-14 |
| 关联规约 | S_02_skill-routing-and-registration.md、S_04_node-contract.md、S_12_model-disclosure-and-delivery.md |

## 复现

Relay 的 `0477463655` 把标准技能和 HTML 流水线都放在 `pptx-craft`。在多技能目录下，
将其放在第二个根目录，并让其他技能声明分段。新建 PPT 时检查 Flash、Deep 的工具说明和实际取得的 CLI 目录。

## 根因

旧包可注册为 `ppt`。但指南无条件套用了独立包的加速关键词要求，工具参数和其他技能的批次示例又引导调用不存在的 prep。
执行器默认取得首个根目录，可能与实际发现的外部技能位置不同。

## 修复与回归

复用分段声明和现有根节点入口。无分段版保留 query 路由，错误的阶段选择只返回纠正信息。
分段版继续支持批次、独立阶段和整流程。使用选中记录解析资源，保留已有恢复输入。
标准流程仍由 skill_tool 加载当前 SKILL.md。

回归见 `test_accelerator_model_integration.py` 和 `test_segment_tool_boundary.py`，
覆盖两种语言、两套 rail、其他技能分段、无效及禁用清单、资源目录、query 与 __full__ 调用、拒绝不支持的阶段选择。

## 旧版流式入口在首个阶段前降级

10 月 17 日版编排节点在普通阶段和跳过文档解析时均调用 `should_suppress_subplan_start_banner`。
提交 `8913883405` 删除了这个接口。根节点在首个阶段开始前抛出 AttributeError，随后进入子 Agent 降级。

恢复可选回调，复用执行器按阶段名称查找恢复状态的逻辑。首次执行照常展示横幅，恢复时只隐藏进行中阶段的重复开始横幅。
`test_resume_skip_completed.py` 覆盖首次执行、恢复、递归绑定和子节点异常降级。
