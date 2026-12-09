---
id: B_20261209_0843_revert-panel-and-request-errors
title: 撤销面板的取消与入口、标点和原因的语言、请求错误码
type: B
author: Song Haoran

modules: [jiuwenswarm/channels/web, jiuwenswarm/server/runtime]
files: [jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.tsx, jiuwenswarm/channels/web/frontend/src/features/toolRevert/RevertPlanView.tsx, jiuwenswarm/channels/web/frontend/src/features/toolRevert/toolRevertApi.ts, jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json, jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json, jiuwenswarm/channels/web/frontend/package.json, jiuwenswarm/channels/web/frontend/tests/toolRevertPanel.test.mjs, jiuwenswarm/channels/web/frontend/tests/toolRevertResult.test.mjs, jiuwenswarm/server/runtime/tool_revert_runtime.py, jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py, tests/unit_tests/test_tool_revert_web_requests.py, tests/unit_tests/test_tool_revert_runtime.py, docs/zh/项目与会话管理.md, docs/en/Project-Session-Management.md]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 撤销面板的取消与入口、标点和原因的语言、请求错误码

下文的例子：页面语言是中文，用户勾选操作 #1（写了 `report.md`）后点「撤销所选」。

## 现象与影响

- **取消后对话框又弹出来**：撤销单还在生成时点「取消」，对话框先关上。等撤销单生成好，对话框又自己弹出来。这张没人看过的单一直停在"待确认"。
- **第一次请求失败后入口消失**：进入聊天时 `revert.rounds` 如果失败（例如刚好断线），撤销按钮就隐藏，直到切换聊天才会再出现。
- **标点写死**：结果里的"，失败""：已提交"写死了中文标点，英文页面也用中文标点；原因括号固定用半角。
- **原因是英文**：不可撤销原因和没撤成的原因来自 core，都是英文。中文页面上看到的是 "it is still running"。
- **错误码都一样**：撤销请求出错时都返回 `REVERT_REFUSED`。格式不对的请求、core 拒绝、服务内部出错分不出来，内部出错也只记一行警告，没有调用栈。
- **死代码**：core 已删除结果 `kept`、`not_empty`（core 的 B_20261209_0251），前端还在处理这两种结果。

## 关联设计与当前契约

- 撤销设计见 agent-core 的 D-20261129-1937-tool-undo。
- 撤销单要等人确认才执行。人关掉的撤销单由前端调用 `revert.decline` 作废。
- core 的原因以英文保存。`openjiuwen.harness.revert.reasons.reason_text` 把它们翻成中文；这个模块的说明里写明，宿主按这个函数给人看原因。
- core 拒绝时抛出 core 的 `ValidationError`（状态码 `DEEPAGENT_INPUT_PARAM_ERROR`），原因在异常消息里。

## 根因与修复决策

1. **取消后又弹出**
   - 根因：生成撤销单的请求回来后，直接打开对话框，不管用户是否已经取消。
   - 修复：每次生成撤销单记一个序号。关闭对话框、离开聊天都会让序号作废。序号作废后才回来的撤销单不显示，并调用 `revert.decline` 作废。
2. **入口消失**
   - 根因：第一次请求失败时，页面把它当成"后端没有撤销"。
   - 修复：失败时不下结论，入口暂时不显示；等下一轮结束（`busy` 由真变假）再问一次。得到回答后不再自动询问。
3. **标点**：改用语言文件里的模板。新增 `toolRevert.result.modeOutcome`、`actionOutcome`、`message`、`reasonSeparator` 四个键：中文用"，""：""（）""；"，英文用 ", "": "" ()""; "。
4. **原因的语言**
   - 页面语言是中文时，`tool_revert_runtime.model_view` 用 core 的 `reason_text` 翻译两处：清单里每项操作的 `reason`（按 "; " 拆开逐条翻译，再用"；"连接），以及撤销单和结果里的 `blockers`。
   - core 没有收录的原因保持原文。
   - 为此 `_interface_language` 改名为公开的 `interface_language`。
5. **错误码**
   - 格式不对的请求（pydantic 校验失败）返回 `BAD_REQUEST`。
   - core 拒绝返回 `REVERT_REFUSED`。
   - 其他异常返回 `REVERT_FAILED`，并记录调用栈。
   - `REVERT_UNAVAILABLE` 不变。
6. **删除 `kept`、`not_empty`**：同时删掉它们的语言键和对应的旧结果用例。

没有改的两项：
- **开关关闭时的请求**：每次切换聊天仍会发一次 `revert.rounds`。如果在页面里缓存"已关闭"，服务端打开开关并重启后，要刷新页面才能看到入口。每次切换只多一个很小的请求，所以保留。
- **`OperationRow` 按英文前缀判断操作类型**：清单的标题靠匹配 core `planning.summary` 的英文开头（如 `delete the environment `）。要去掉这种匹配，需要 core 的 `OperationView` 提供结构化的动作类型，属于 core 接口改动，没有在这次做。同样原因，展开后的"撤销方式"一行仍是英文。

## 回归证据与适用范围

**前端**（`npm run test:tool-revert`，28 项通过）
- 新增 `tests/toolRevertPanel.test.mjs`。这个文件把面板和 `webClient` 打包在一起，替换 `webClient.request` 来模拟后端：
  - 撤销单生成中途取消：对话框保持关闭，迟到的撤销单被作废。
  - 第一次请求失败：入口不显示；下一轮结束后再问一次，入口出现；之后不再自动询问。
- `toolRevertResult.test.mjs`：
  - 新增英文页面的用例：英文标点和 "; " 分隔。
  - 中文括号的期望改为全角。
  - 删除旧结果 `not_empty` 的用例。
- 用旧代码打包面板跑新文件：两项都失败。一项是"对话框保持关闭"失败，一项是请求次数仍为 1。

**其他前端检查**：`npm run test:i18n-locales` 7 项通过；`tsc --noEmit` 通过。

**后端**
- 新增 `tests/unit_tests/test_tool_revert_web_requests.py`：
  - 拒绝、内部出错、格式不对分别返回三种错误码。
  - 中文页面上，清单原因和撤销单原因都被翻译；core 没收录的原因保持原文；英文页面不变。
- `test_tool_revert_runtime.py` 中网关请求用例的变化：
  - 假管理器改用 core 的方式拒绝。
  - 格式不对的请求改为期望 `BAD_REQUEST`。
- 结果：
  - 三个撤销测试文件共 22 项通过。另有 2 项失败，是工作区里别的会话尚未提交的权限用例，不在本次提交内。
  - 用旧代码跑新文件：3 项都失败。

**没有做的验证**：真实页面验收。

## 防错模式与资料同步

- 异步请求回来后要更新界面时，先确认用户没有在等待期间取消，或者离开当前对象。
- 给人看的拼接文字连同标点一起放进语言文件。
- 已同步的资料：
  - 用户文档中英文：错误码，原因按页面语言显示。
  - 看板特性文档 F_20261130_1549 增加一节。

## 遗留与后续

- core 的 `OperationView` 提供结构化动作类型之后，`OperationRow` 改用类型判断，"撤销方式"一行也可以翻译。
