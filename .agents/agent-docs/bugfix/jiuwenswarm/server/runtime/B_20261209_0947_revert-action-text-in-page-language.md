---
id: B_20261209_0947_revert-action-text-in-page-language
title: 中文页面的撤销单和结果里动作说明、结果消息仍是英文
type: B
author: Song Haoran

modules: [jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/tool_revert_runtime.py, tests/unit_tests/test_tool_revert_web_requests.py]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 撤销动作文字按页面语言显示

本文用到的词：
- **动作说明**（`detail`）：撤销单上每个动作后的补充，例如模型给的反向命令在哪个目录执行、恢复环境时哪些包回到哪个版本。
- **结果消息**（`message`）：动作执行后的说明，例如命令为什么没有执行、失败时的报错。

例子（2026-12-09 实测，中文界面）：撤销一个带反向命令的 bash 调用，结果页显示
「已执行命令 pwd > /tmp/…/临时状态.txt given by the model; runs in /tmp/…/reverse/inventory」。

## 现象与影响

Core 在记录和撤销单里只存英文。`tool_revert_runtime.model_view` 在中文页面翻译了操作的阻碍原因，没有处理动作，
所以动作说明和结果消息（如 `` `…/pip install foo==1.0` failed: ERROR: … ``）原样出现在中文的撤销单和结果里。

## 根因与修复决策

Core 新增了这两类文字的中文对照（Core 修复记录 `B_20261209_0946_revert-action-text-in-chinese`）：
动作说明用 `presentation.detail_text`，结果消息改为 `reasons.py` 的模板常量、用 `reason_text` 翻译。

`model_view` 在中文页面对撤销单和结果的每个动作做同样的转换。例子显示为
「已执行命令 pwd > /tmp/…/临时状态.txt 模型给出；在 /tmp/…/reverse/inventory 执行」；pip 失败显示为
「`…/pip install foo==1.0` 执行失败：ERROR: …」。命令、路径和工具自己的回复（如定时任务删除工具的 `status = deleted`）不变。

确认撤销时网页只回传撤销单编号和动作编号（`plan_id`、`cancelled_actions`、`verified_actions`），翻译后的文字不会回到 Core，
撤销单的一致性校验不受影响。英文页面不做转换。

## 回归验证

`tests/unit_tests/test_tool_revert_web_requests.py::test_action_details_and_messages_reach_the_page_in_its_language`：
一个结果里有模型给的命令、失败的包恢复、定时任务工具的回复。中文页面前两个译为中文、命令与路径保留，工具回复不变；英文页面全部原样。
`model_view` 换回修复前的版本时中文用例失败。本文件全部 5 个用例通过。
