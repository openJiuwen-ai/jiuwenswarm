---
id: B_20261209_1031_revert-reason-list
title: 中文页面里含分号的撤销原因仍显示英文
type: B
author: Song Haoran

modules: [jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/tool_revert_runtime.py, tests/unit_tests/test_tool_revert_web_requests.py]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 撤销列表的原因逐条翻译

本文用到的词：
- **原因**：撤销列表里一个操作为什么不能撤，或撤销后留下什么。Core 存英文原句，页面是中文时由 `model_view` 翻译。

例子（2026-12-09 检视发现，中文界面）：撤销过一次调用后，列表里那次撤销操作显示
「it is a revert; a revert cannot be reverted」，而不是「撤销不能再撤」。

## 现象与影响

Core 的清单只给拼好的 `reason`（多条原因用 `"; "` 连接）。`model_view` 按 `"; "` 拆开逐条翻译，
但有 7 条原因自身就带 `"; "`（例子中的这条，以及中断、未声明 side_effect、另一个会话同时运行等）。拆成两半后都匹配不上，原样显示英文。

## 根因与修复决策

只拿到拼接后的字符串，分不清哪个分号是分隔符。Core 的清单现在逐条给出原因（`OperationView.reasons`，
Core 修复记录 `B_20261209_1029_revert-reason-list`，其中也修正了程序输出被误译的问题）。

`model_view` 改为逐条翻译 `reasons`，再用「；」拼成页面显示的 `reason`。例子显示为「撤销不能再撤」。
没有 `reasons` 的旧版 Core 仍按 `"; "` 拆分，行为与修复前相同。

## 回归验证

`tests/unit_tests/test_tool_revert_web_requests.py::test_reasons_reach_the_page_in_its_language`：一个操作有两条原因，第一条含 `"; "`。
中文页面显示「撤销不能再撤；未备份 a.txt 的原内容」，英文页面原样；没有原因列表时按旧方式拆分。
`model_view` 换回修复前的版本时中文用例失败。撤销相关的 34 个用例中 32 个通过，另 2 个失败来自本仓库未提交的权限改动，与本修复无关。
