---
id: F_20261130_1549_tool-undo-drawer
title: 工具撤销清单的摘要与命令详情
type: F
author: Song Haoran

modules: ["jiuwenswarm/channels/web", "jiuwenswarm/server/runtime"]
files: ["jiuwenswarm/channels/web/frontend/src/features/toolRevert/OperationRow.tsx", "jiuwenswarm/channels/web/frontend/src/features/toolRevert/toolRevertApi.ts", "jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json", "jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json", "jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.tsx", "jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertDrawer.tsx", "jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.css", "jiuwenswarm/channels/web/frontend/tests/toolRevertOperationRow.test.mjs", "jiuwenswarm/channels/web/frontend/tests/toolRevertDrawer.test.mjs", "jiuwenswarm/channels/web/frontend/src/features/toolRevert/RevertPlanView.tsx", "jiuwenswarm/channels/web/frontend/tests/toolRevertResult.test.mjs", "jiuwenswarm/channels/web/frontend/package.json", "jiuwenswarm/server/runtime/tool_revert_runtime.py", "jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py", "tests/unit_tests/test_tool_revert_runtime.py", "jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx", "jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/AuthorizationPrompt.tsx", "jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/InteractionSlot.css", "jiuwenswarm/channels/web/frontend/tests/toolRevertPanel.test.mjs", "jiuwenswarm/channels/web/frontend/tests/permissionAnswerTransport.test.mjs", "jiuwenswarm/common/schema/message.py", "jiuwenswarm/extensions/tool_revert/extension.py", "jiuwenswarm/extensions/tool_revert/extension.yaml", "jiuwenswarm/server/worker/management_adapters.py", "jiuwenswarm/server/runtime/agent_adapter/interface_deep.py", "jiuwenswarm/server/runtime/agent_adapter/interface_code.py", "tests/unit_tests/test_tool_revert_session_rounds.py", "tests/unit_tests/test_tool_revert_web_requests.py", "tests/unit_tests/test_tool_revert_gateway_plugin.py", "docs/zh/项目与会话管理.md", "docs/en/Project-Session-Management.md"]
designs: ["D-20261129-1937-tool-undo"]
path_time: '15:49'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261130_1549_tool-undo-drawer.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: tool-undo-drawer
path_date: '2026-11-30'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261130_1549_tool-undo-drawer.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 54df9d8d71bfbf41e1d8abbac2f77d505579a948
  migration_sha256: 7cf8bbfe06518775a6210366396d73ae9b9f4bc19c00eecf93814106d340f5eb
- migration_source: .agents/agent-docs/features/F_20261130_1549_tool-undo-drawer.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 54df9d8d71bfbf41e1d8abbac2f77d505579a948
  migration_sha256: 7cf8bbfe06518775a6210366396d73ae9b9f4bc19c00eecf93814106d340f5eb
migration_source: .agents/agent-docs/features/F_20261130_1549_tool-undo-drawer.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: 54df9d8d71bfbf41e1d8abbac2f77d505579a948
migration_sha256: 7cf8bbfe06518775a6210366396d73ae9b9f4bc19c00eecf93814106d340f5eb
---

# 工具撤销清单的摘要与命令详情

**操作记录**对应一次工具调用。**撤销记录**描述一次已执行的撤销，关联原操作编号。能否勾选由 core 返回的 `revertible` 决定，遵循 [agent-core 工具撤销设计](https://gitcode.com/openJiuwen/agent-core/blob/d9b35d900264495db0c601b8b82a5255ada13c99/.agents/agent-docs/designs/active/D-20261129-1937-tool-undo/design.md#L195)的 D-08 和 S_20 不变量 9。

以操作 #3 新建 `work/logs.log` 为例，清单收起时显示「#3 新建 work/logs.log」。点击摘要可展开已记录的工具参数、改动路径和可执行的撤销方式。复选框独立于展开控件。摘要取自已有记录，同一会话里的历史操作也适用。详情显示 core 保存的参数摘要，长命令受该字段的长度限制。

用户撤销 #3 后，清单保留「#6 撤销 #3」及后端给出的不可撤销原因。该行仍可展开查看改动的 `work/logs.log`，复选框禁用。界面仅为可选的记录展示撤销方式。

## 清单位置

![示例清单展示新建报表、创建依赖环境和修改订单文件三次操作](../../../docs/assets/images/session/tool-revert-drawer.png)

点击聊天栏顶部的撤销按钮，清单在按钮下方 8 像素处展开，空间足够时两者右边缘对齐。打开右侧任务栏或拖动分隔线时，清单跟随按钮移动。聊天栏较窄时，清单缩窄并在栏内两侧留出 8 像素。清单过长时可在面板内滚动。

## 首次验收（2026-11-30）

`npm run test:tool-revert` 通过三个界面用例，分别覆盖展开命令与勾选的独立性、终态记录的文件详情与禁选、拖动分隔线后的面板定位与尺寸。生产构建通过。独立测试实例重启后，从页面地址取得的入口脚本与本地构建一致，经同一地址的 WebSocket 调用 `revert.rounds` 成功。该探测仅读取清单。

## 结果未知的调用（2026-12-08）

调用在返回前中断时（Worker 被强制停止、本轮被取消），core 现在照样列出它，并给出 `interrupted`。
以第 2 轮的 #2 为例：bash 写了 two.txt，还没返回 Worker 就被杀了。重启后，清单显示「#2 运行 printf」和「执行中断」标签，
下方说明「执行中断，改动结果未知：这次 bash 调用没来得及返回结果，系统不知道它改了什么，无法安全撤销」，复选框禁用，也不会被「撤销本轮」选中。
仍在运行的调用 `status` 也是 `intended`，但 `interrupted` 为假，显示「执行中」标签和「结束后才知道它改了什么」。
其他不可撤销的操作仍显示后端给出的原因。缺陷与根因见 agent-core `B_20261208_0104_interrupted-call-unlisted`。

验证：`npm run test:tool-revert` 新增两个用例（中断行、运行中行），共 5 个通过；生产构建通过。在临时实例上强杀 Worker 后，
用无头 Chrome 打开真实页面的撤销抽屉，显示与上面的描述一致。

## 依赖包撤销写明逐包变化（2026-12-08）

agent-core 修复了"撤销一次包升级，卸载了之后独立安装的包"（`B_20261208_0123_package-revert-removes-later-install`）。
修复后，虚拟环境和 npm 项目只装回或卸载这次调用改过的包。看板随之调整两处：

- 确认单：恢复依赖的动作在环境名后显示后端给的 `detail`。例如只撤升级 foo 的 #2 时显示「恢复依赖 `work/.venv` foo 1.1 → 1.0」，
  撤安装 bar 的 #4 时显示「恢复依赖 `work/.venv` uninstall bar 2.0」。动作带 `data-testid="tool-revert-plan-action"`。
- 清单标题：后端的撤销摘要变成 `restore the packages of .venv: foo 1.1 → 1.0`。标题只取冒号前的环境名，仍显示「#2 变更 .venv 中的依赖包」；
  展开后可以看到完整摘要。

验证：`npm run test:tool-revert` 新增一个用例（依赖包行的标题与展开内容），共 6 个通过；生产构建通过。
在临时实例上用无头 Chrome 操作真实页面：只勾 #2 时确认单如上，执行后 `pip list` 为 foo 1.0、bar 2.0；再单独撤 #4，bar 被卸载，foo 仍是 1.0。

## 撤销留下一部分时如实显示（2026-12-08）

agent-core 修复了"撤销结果把留下的部分算作完成"（`B_20261208_0220_revert-result-counts-kept-parts-done`）。
core 现在给出三样新东西：动作结果 `not_empty`（调用新建的目录里还有别的东西，目录保留）；被连带操作的 `pulled_by`、`shared`、`irreversible`；
执行后操作的 `partial`，以及清单里的 `reverted_partly`。看板据此调整：

- 确认单：每项标「已选」或「连带」。连带项写原因，例如人只勾 #1、#2 后来也改了 `work/status.txt` 时，显示
  「连带：它在 #1 之后也改了 work/status.txt，撤销 #1 必须先撤销它」。#2 在工作区外有撤不回的效果（例如已发出的通知）时，
  再显示「撤不回：它在工作区外的效果（如已发出的通知、请求）确认后仍然有效，撤销只恢复它在工作区里的改动」。
- 结果弹窗：操作状态分「已撤销」「部分撤销」「未完全撤销」，连带项在状态后写原因。做了的动作写成「已删除 `work/reports/report.csv`」；
  没做的动作写清是哪个动作、为什么，例如「删除 `work/reports`：没有执行，已保留，目录非空（里面还有不是这次调用创建的东西）」。
  有撤不回效果的操作另起一行「仍然有效、撤不回：它在工作区外的效果没有撤销（原因）」。整单只在 core 返回 `completed` 时显示「全部完成」。
- 清单：部分撤销的操作标黄色「已被 #N 部分撤销」，完全撤销的仍是「已被 #N 撤销」。

确认单和结果弹窗的正文从 `ToolRevertPanel.tsx` 移到 `RevertPlanView.tsx`，界面测试可以单独渲染它们。

验证：`npm run test:tool-revert` 新增 6 个用例（结果弹窗的非空目录与空目录对照、连带项的确认单与结果、清单的部分撤销标签），共 12 个通过；
`node --test tests/i18nLocales.test.mjs` 通过；生产构建通过。在临时实例上用无头 Chrome 操作真实页面，确认单与结果弹窗的文字如上；
具体回执与模型收到的说明见上面的 B 记录。

## 目录权限恢复与读不回的外部文件（2026-12-08）

agent-core 修复了两个问题：只改了已有目录的权限时撤销什么都不做却报告成功（`B_20261208_0911_directory-permission-revert-does-nothing`），
以及工作区外的文件调用后读不回时操作从清单消失（`B_20261208_0910_outside-file-unread-after-call-unlisted`）。
core 新增动作种类 `mode`（`detail` 形如 `0700 → 0755`，现在 → 恢复后），并让读不回的那次调用照常出现在清单里、不可撤、带原因。看板据此调整：

- 确认单：`mode` 动作写成「恢复 work/archive/ 权限：0700 → 0755」。
- 结果弹窗：恢复成功写「已恢复 work/archive/ 权限：0700 → 0755」；失败写「恢复 work/archive/ 权限：0700 → 0755，失败 (chmod failed: Operation not permitted)」，
  操作状态为「未完全撤销」，整单「部分完成」。
- 清单：文件工具（`write_file`、`edit_file`）没有记录到工作区路径时（写在工作区外），标题用它写的文件，例如「#2 变更 …/outside/b.txt」，
  不再只写「调用 write_file 工具」。不可撤时照常禁用复选框，显示「原因：<core 给出的原因>」。

验证：`npm run test:tool-revert` 新增 4 个用例（权限的确认单、成功结果、失败结果，读不回的外部文件行），共 16 个通过，新增的 4 个在修改前都失败；
`npm run test:i18n-locales` 与生产构建通过。真实页面上的确认单、结果弹窗和清单文字，以及回执、磁盘检查和模型收到的说明，见上面两份 B 记录。

## 定时任务删除回执、待确认结果与留下的部分（2026-12-08）

agent-core 修复了四个问题，记录在 core 的 `B_20261208_1017` 至 `B_20261208_1020`：定时任务删除未成功仍报告全部完成、统一 cron 工具建的任务不可撤、
反向命令丢失工作目录、全局包清单读不到或第二个包管理器被忽略。其中两处需要 WorkSwarm 配合：

- 删除回执：撤销 `cron_create_job` 时 core 调删除工具，按回执的 `status` 判断。`CronTools.delete_job_receipt` 返回
  `{"job_id", "status", "deleted", "message"}`：网关确认删除为 `deleted`；网关说没删、或本地查不到该任务为 `not_deleted`；
  请求走没有确认的传输、只提交了为 `pending`（任务可能还在）。后端通过 `delete_job_receipt` 提供这份回执。后端和 `CronTools` 的普通 `delete_job` 均返回布尔值，按原约定 `pending` 算 `True`。
- 模型工具的返回类型与后端方法分开。官方锁定版的 `cron_delete_job` 直接透传布尔值；含 Revert 的 Core 中，该工具和 `cron(action="remove")` 都返回包含 `job_id`、`status`、`deleted`、`message` 的字典。例如 `status="pending", deleted=false` 表示请求还在等待确认，调用方应读取字段。
- 看板：
  - 结果弹窗里，动作结果为 `pending` 时写「已提交，待确认（效果可能还在）」，操作仍可再撤，整单「部分完成」。
  - 已撤销和未完成的动作都显示 core 给的 `detail`（例如反向命令的「runs in …/inventory」），已撤销的再显示 `message`（例如「gateway confirmed the job was deleted」）。
  - 清单里可撤、但撤后仍会留下一部分的操作（例如一条命令用了 npm 和 brew，brew 的清单读不到），显示「撤销后仍会留下：<core 给出的原因>」。

验证：`npm run test:tool-revert` 新增 4 个用例（网关未确认的删除显示待确认、网关确认的删除显示已撤销及回执、网关拒绝的删除显示失败、清单里留下的部分），共 20 个通过；
`npm run test:i18n-locales` 7 个通过；生产构建通过。Python：cron 运行时 91 个、工具发现 28 个、撤销运行时与网页请求处理 188 个通过。
真实页面上的看板文字，以及网关任务存储、磁盘与包清单的核实，见 core 的四份 B 记录。

## 命名

2026-12-07 起，功能在代码中由 undo 改名为 revert（含义同 `git revert`：任选操作反转效果，新记一条，历史不改写）：
目录 `features/toolRevert`、请求 `revert.*`、开关 `JIUWENSWARM_TOOL_REVERT`、样式与测试标识 `tool-revert-*`、测试命令 `npm run test:tool-revert`。
界面文字"撤销"、本文件名和编号不变。core 侧的名字对照见 agent-core `F_20261130_0350_tool-undo`。

### 2026-12-08 模型确认卡键盘操作

确认卡的详情开关、拒绝和同意各自使用原生按钮。Tab 切换焦点，Enter 或空格激活焦点所在的按钮。详情开关只折叠或展开，决定按钮通过原有确认接口提交。

### 2026-12-08 模型确认卡的语言

模型申请撤销时，确认卡按网页设置的语言出文本。`tool_revert_runtime._new_manager` 把读取网页语言的函数作为 `display_language` 传给 core，
每次弹卡时读取。例：网页切到中文后，确认卡写「删除定时任务 inventory-control」，按钮是「同意撤销」；模型收到的撤销说明仍按 Agent 语言。
契约见 agent-core S_20「模型工具」。

### 2026-12-08 确认单的后续改动提示

路径在原操作之后被修改时，确认单用带边线的提示区显示路径和保留规则。正文沿用对话框文字色，警告色用于浅底和边线。复选框默认关闭，勾选后才执行该路径的撤销动作。

在真实 5173 页面预览外部文件的撤销单，验证了鼠标点击提示和空格键均可操作复选框。默认浅色和测试用深色配色下，提示文字与路径的对比度均高于 4.5:1。

同日被下面的「人为改动只标注」取代：复选框和"默认保留"去掉，提示区的样式（边线、浅底、正文色）沿用给新的标注。

### 2026-12-08 会话接线交给 core

撤销留在 agent-core（其设计 D-14），swarm 只做接线。
- 每轮开始前，`tool_revert_runtime.attach` 只做这些：检查开关；为会话建管理器（存储位置、页面语言、撤销命令检查）；工作目录变了就关掉撤销；然后调 core 的 `RevertManager.attach`。
- 由 core 处理的：热重载后重挂 rail、agent 重建后把 rail 搬过去、同一目录只让一个会话记录。agent 重建后不再换新管理器。
- 自动权限模式：`_auto_permission_check` 作为 `command_check` 传给 core，把原调用的 shell 工具名和反向命令传给被包住的权限 rail。Bash 和 PowerShell 各自匹配当前会话的拒绝规则，检查异常时动作失败并返回原因。
  例：deny 规则匹配 `rm -r *` 时，撤销命令 `rm -r cache` 不执行，撤销结果"部分完成"并写明原因。修复记录见 agent-core `B_20261208_1611_reverse-command-skips-wrapped-permission-rules`。
- 验证：`tests/unit_tests/test_tool_revert_runtime.py` 11 项通过；新增的三项（重建后搬 rail、同目录第二个会话显示原因、自动权限模式的 deny 规则）在旧代码上失败。

### 2026-12-08 人为改动只标注

agent-core 统一了撤销逻辑（其设计 D-07 修订，S_20 不变量 7、15、16）：撤销把对象放回调用前，智能体之后有人做的改动照样覆盖或删除，
只标在对应动作的 `overwrites` 上；`RevertApproval.include_changed` 删除。看板据此调整：

- 确认单：去掉"之后被改过"的复选框，只有命令还能取消勾选。会覆盖人为改动的动作下面加提示区，例如删除 `work/reports` 的动作下写
  「有人为改动，撤销会覆盖或删除：work/reports/drafts（新加）」；环境里的包写成「work/.venv 中的包 requests（新加）」。
- 结果弹窗：做了的动作下写「覆盖或删除了之后的人为改动：…」。`kept`、`not_empty` 只会出现在旧结果里，文字加注「旧版撤销」（2026-12-09 起 core 不再产生，前端也不再处理，见本文末节）。
- 请求：`revert.apply` 不再发 `include_changed`；网关移除路由字段 `session_id` 后，按 `RevertApproval(plan_id, cancelled_actions=[], verified_actions=[])` 验证其余字段；传入 `include_changed` 或拼错字段名时返回错误。
- 存在完整调用前备份的外部文件可提交恢复，成功与否以写回后的核对为准，清单里不再有那条原因；行测试的不可撤例子改用"没备份成"的原因。

验证：`npm run test:tool-revert` 22 个用例通过（确认单的标注与无复选框、结果的覆盖说明、旧结果的 `not_empty` 文字）；
`tests/unit_tests/test_tool_revert_runtime.py` 11 项通过（当时的断言为忽略旧字段，现已更新为拒绝）。真实页面验收未做。

### 2026-12-08 读不回的外部路径加提示

工作区外路径调用后的状态没有记下时（声明路径合计超过 1 GiB、超过 1 万个条目或读不了），core 照样撤销，并在动作上带
`unchecked`（原因原文，例如 `more than 10000 entries`）。看板据此提示，不列为人为改动：

- 确认单：该动作下写「调用后的状态没有记下，无法确认之后有没有人改动；撤销仍会恢复到调用前」。
- 结果弹窗：做了的动作下写「调用后的状态没有记下，无法确认是否覆盖了之后的人为改动」。
- 原因不在看板上显示：core 的原因是英文，看板翻译原因的事另行处理；给模型的说明（结果弹窗里的"下一轮开始时，模型会收到这段说明"）
  带有按智能体语言翻译的原因。

验证：`npm run test:tool-revert` 23 个用例通过（新增确认单和结果的提示）；变异检查 2 项（去掉确认单或结果的提示）都被发现；
`npm run test:i18n-locales` 7 项、`tsc --noEmit` 通过。真实页面验收未做。

### 2026-12-08 长路径和共用工作区

确认单和结果中的长路径及覆盖提示可以展开查看全文。只展开路径不会提交撤销。会话共用工作区时，`revert.rounds` 用可选的 `reason_code` 区分工作区占用和其他不可用原因。看板用当前界面语言提示仍可编辑，以及这期间的操作不会进入本会话的撤销记录。下一轮成功取得锁后恢复记录。

### 2026-12-09 工作区锁随轮次放开、定时任务与 code 模式

上一节的"下一轮成功取得锁"原先要等持锁的聊天被删除或服务重启，因为 swarm 从不放锁。现在：

- 一轮结束时放开锁；人发起的撤销执行完也放开。
- 定时任务的运行不接入撤销。
- code 模式和 agent 模式一样接入撤销。

例：聊天 A 跑完一轮后，同一项目里的聊天 B 下一轮就能记录；只有两轮同时运行时，B 的那一轮才不记录。
修复和验证见 [B_20261209_0831](../bugfix/jiuwenswarm/server/runtime/B_20261209_0831_revert-lock-cron-code-mode.md)。

### 2026-12-09 面板的取消与入口、标点与原因的语言

- 撤销单生成中途点了取消，迟到的撤销单不再弹出，并会被作废。
- 第一次请求清单失败时，入口先不显示，下一轮结束后再问。
- 结果里的标点和括号改由语言文件提供。
- 中文页面上，core 的原因由 `reason_text` 翻成中文。
- 撤销请求的错误码分成 `BAD_REQUEST`、`REVERT_REFUSED`、`REVERT_FAILED`。
- 旧结果 `kept`、`not_empty` 的处理已删除。

`npm run test:tool-revert` 现为 28 项。修复和验证见 [B_20261209_0843](../bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md)。
