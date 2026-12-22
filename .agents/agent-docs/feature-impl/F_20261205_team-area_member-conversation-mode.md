---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 团队成员对话模式设计方案
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_01_member-conversation-mode
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: team-area_member-conversation-mode
path_date: '2026-12-05'
modules: []
id: F_20261205_team-area_member-conversation-mode
migration_previous_sources:
- migration_source: jiuwenswarm/channels/web/frontend/src/components/teamArea/docs/features/F_01_member-conversation-mode.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: b91203806cd2c9a9bfad4ad5a842d77c10f91e80
  migration_sha256: 46b664a56e2d7cdfec59268283d379c27b7257cdbe8a29fa982e0d99cd9e5747
migration_source: jiuwenswarm/channels/web/frontend/src/components/teamArea/docs/features/F_01_member-conversation-mode.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: b91203806cd2c9a9bfad4ad5a842d77c10f91e80
migration_sha256: 46b664a56e2d7cdfec59268283d379c27b7257cdbe8a29fa982e0d99cd9e5747
---

# 团队成员对话模式设计方案

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-12-05 |
| 范围 | swarm Web 前端：团队面板单成员视图（`src/components/teamArea/`）、成员执行事件的去重合并（`src/features/teamMemberExecutionMerge.ts`）及其接入点、历史工具结果成败判定 |
| 方案成熟度 | 已确认（按任务要求实现，复用现有组件与团队 @ 协议） |
| 计划条目 | 无独立计划；本文即唯一记录 |
| 设计依据 | core `parse_interact_str` 的收件人规则；swarm `_is_member_addressed` 的成员直投判定 |
| 关联 feature | 无 |
| 验证摘要 | 前端单测、`tsc` 通过；本地重建后浏览器实测，见第 7 节 |
| Refs | 未关联 issue |

## 2. 背景、目标与范围

### 2.1 背景与问题

单成员视图原先只有聚合列表：收发消息、工具调用、最终回复分成三块，读不出先后顺序，也不能直接和该成员说话。
要和某个成员交流，用户只能回主对话手写 `@成员 …`。

实现过程中还发现两处既有缺陷，对话模式按时间排序后会直接暴露出来，所以一并修复：

- 刷新或重连后，worker 重放缓冲帧（`runtime_event.replayed`）。成员的 final / tool_call 重放帧往往没有
  `timestamp`（带 `output_phase_id` 的帧被后端改写成 `completed_at`），前端退回到达时刻，于是出现一份时间等于刷新时刻的
  重复 final，工具调用也被改写成刷新时刻，顺序错乱。
- 在成员输入栏写「参考 @另一个成员 的结论」，core 会把正文里词首的 `@x ` 也当作收件人，消息被拆给多个成员。
- 历史恢复把没有 `success` 字段的工具结果判为失败。Claude / Codex 成员落盘的 MCP 工具结果只有 `result` 文本，
  刷新后成功的 `send_message` 卡片会显示「失败」，实时帧走 `normalizeToolResultPayload` 时则判为成功。

### 2.2 目标与关键场景

| 场景 | 当前行为 | 目标行为 |
| --- | --- | --- |
| 打开单成员视图 | 只有聚合列表 | 右上角可切换「列表 / 对话」，选择全局记住 |
| 对话模式 | 不支持 | 与主对话同一套时间线组件，按时间展示用户消息、成员间消息、工具组、最终回复、文件产出 |
| 在对话模式底部输入 | 不支持 | 以 user 身份 @ 该成员，只投递给他一人；回显前先显示待确认气泡 |
| 刷新后查看成员事件 | final 重复、工具时间错乱 | 无重复，工具保持原始时间 |

### 2.3 本次范围与非目标

- 本次包含：视图切换与记忆、对话投影、输入栏、执行事件去重合并、正文 @ 转义。
- 本次不包含：附件 / 图片上传、按成员分别记住视图、后端协议改动。

## 3. 设计约束、假设与待决问题

- 已确认约束：发送沿用主会话的 `sendMessage` 通道和团队 @ 协议，不新增后端接口。
- 关键假设：core 的收件人正则为行首 `^@(\S+)\s+` 与正文 `(?<!\S)@(\S+)\s+`。已用 python 对 core 实际函数核对，转义后的正文只解析出目标成员。
- 待决问题：无。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
  store["sessionStore<br/>team.event 消息 + teamMemberExecutionEvents"] --> proj["buildMemberConversationItems<br/>（纯函数投影）"]
  proj --> list["ChatTimelineList workItems<br/>（与主对话同一组件）"]
  input["MemberChatComposer"] --> query["buildMemberMentionQuery<br/>@成员 + 正文 @ 转义"]
  query --> send["App.sendMessage（主会话通道）"]
  send --> core["core parse_interact_str → UserInbox.direct"]
  ws["useWebSocket 实时 / 重放帧"] --> merge["upsertTeamMemberExecutionEvent"]
  hist["team.history.get 恢复"] --> mergeR["mergeRestoredExecutionEvents"]
  merge --> store
  mergeR --> store
```

箭头表示数据流向。投影只读 store 里已有的数据，不额外请求。

### 4.2 关键决策

#### D-01 复用主对话的时间线组件

- 选择与依据：`ChatTimelineList` 新增的 `workItems` 参数接收调用方构造的 `RenderItem[]`。成员最终回复投影为
  `team-member-<成员>@final-…` 的 system 消息，`MessageItem` 已有逻辑把它渲染成带头像和名字的队友气泡。
- 代价：投影须产出与主对话一致的 RenderItem 形态。

#### D-02 发送即团队 @，不新增协议

- 选择与依据：发送 `@<成员> <正文>`，core 生成 `OperatorMessage(target)` 并经 `UserInbox.direct` 直投该成员，
  与用户在主对话里手写 @ 完全等价。
- 正文里的 @ 前插入 U+2060（WORD JOINER，不可见），让两条收件人正则都不再匹配。前面是 ASCII 单词字符的 @（邮箱）不转义；
  标点、中文后面的 @（如「，@x」）虽不会被 core 当作收件人，但主对话的提及 chip 会匹配，所以同样转义。
  `MessageItem` 的提及 chip 跳过带转义的 @，回显比较前去掉转义字符，待回显气泡使用同样转义过的正文。

#### D-03 执行事件按逻辑身份合并

- 工具调用 / 结果按 `(member, kind, tool_call_id)` 合并，保留最早时间和最先的 id。
- final 内容相同：任一方是重放帧时不看时间，否则只在 60 秒窗口内合并；同 id 是流式增量，不算重复。
- 历史恢复与内存实时事件合并时，同样套用上面两条规则，历史的时间优先。
- 历史恢复的工具结果成败改用实时帧同一个 `normalizeToolResultPayload` 判定，没有显式 `success` 时按状态与错误标记推断。

### 4.3 替代方案与排除理由

| 候选 | 差异 | 排除原因 |
| --- | --- | --- |
| R-01 新建一套成员对话组件 | 独立渲染 | 与主对话样式和行为分叉，重复维护 |
| R-02 新增「发给成员」后端接口 | 绕开 @ 协议 | 任务要求优先复用现有协议；@ 已能直投 |
| R-03 只按 id 去重 | 实现简单 | 实时、重放、历史三条路径的 id 互不相同，无法消除重复 |

## 5. 详细设计

### 5.1 模块责任

| 模块 | 职责 |
| --- | --- |
| `memberDetailViewMode.ts` | 视图模式读写，localStorage 键 `jiuwen.teamMemberDetailViewMode`，存储不可用时退回 `list` |
| `memberConversation.ts` | 纯函数：消息 / 执行事件 → RenderItem；`buildMemberMentionQuery` 与 `escapeInlineMentions` |
| `MemberChatComposer.tsx` | 输入栏；回车发送、输入法组字不触发；发送失败保留草稿；成员不可达时禁用 |
| `TeamMembersPanel.tsx` | 切换按钮、`MemberConversation`；维护待回显消息 |
| `App.tsx` | `handleSendTeamMemberMessage`：经主会话 `sendMessage` 发出 |
| `teamMemberExecutionMerge.ts` | 执行事件 upsert 与历史合并规则（D-03） |
| `useWebSocket.ts` | 成员帧取 `timestamp` → `completed_at` → 当前时刻，重放帧标 `replayed` |
| `teamHistoryPanelRestore.ts` | 历史工具结果的成败与实时帧同一套判定 |

### 5.2 投影规则

- user → 该成员：用户气泡（右侧）；开启新一轮 turn。
- 其他人与该成员之间的消息：保留 team.event 卡片。
- 调度器的空正文交接：居中系统提示。
- 连续工具调用：合并为一个工具组，与结果按 `tool_call_id` 配对；成员已停止时，无结果的调用显示为已结束。
- 最终回复：队友气泡；已作为成员消息出现过的、标题为「成员回复」的、60 秒内同文的，都不重复显示。
- 文件产出（`kind=file`）：队友气泡，只带文件卡片。
- 待回显消息：发送后立即显示，收到发送时刻之后（允许 5 秒时钟偏差）的同文 team.event 后消失。
- 同一发言者连续发言只在第一条显示头像。

## 6. 影响面与实施设计

- 修改：`ChatTimelineList`（`workItems`）、`ToolPanel`（透传回调、恢复合并改用 `mergeRestoredExecutionEvents`）、
  `sessionStore`（去重改用 upsert，新增 `replayed` 字段）、`MessageItem`（@ 高亮跳过转义）、i18n `team.memberChat.*`。
- 兼容：不改协议和持久化格式；`replayed` 只存在于内存。
- 用户文档：无现成的团队面板用户说明，未同步。

## 7. 验证设计、执行记录与结论

| 编号 | 场景 | 方式 | 结果 |
| --- | --- | --- | --- |
| V-01 | 投影顺序、工具组、头像、回显、文件产出、@ 转义（含标点后的 @、邮箱） | `npm run test:team-member-chat`（`teamMemberChat.test.mjs`） | 通过 |
| V-01b | 输入栏：回车发送、失败保留草稿、Shift+Enter 与输入法组字不发送、不可达时禁用 | 同上（`teamMemberChatComposer.test.mjs`，jsdom） | 通过 |
| V-01c | 历史工具结果没有 `success` 时判为成功，显式失败或错误状态仍判失败 | `npm run test:team-history-panel` | 通过 |
| V-02 | 重放 final 去重、半截 final 清理、工具取最早时间、历史合并 | 同上（`teamMemberExecutionMerge.test.mjs`） | 通过 |
| V-03 | 现有测试回归 | 引用相关源文件的 33 个 `test:*` 脚本，在当前树与基线提交上分别运行并比对 | 30 个脚本两侧结果一致（含基线已有的失败，如 `test:team-organization` 的 28 项）；`test:team-organization` 中引用 `ToolPanel` 渲染回调的用例随新增属性补了绑定。`test:webui-components`、`test:task-full-duplex` 在基线副本里没能完整跑起来，当前树各有 1 项失败，分别是启动动画用例和 `designerDuplex` 测试桩缺少 `isModelCatalogPending`，后者在基线代码中已存在，两者都与本次改动无关 |
| V-04 | 类型 | `npx tsc --noEmit -p .` | 通过 |
| V-05 | 真实页面 | 本地重建重启后，在测试会话中操作 | 视图模式刷新后保持；刷新后 final 不重复、`send_message` 卡片显示完成；正文带「，@另一成员」时只有目标成员收到并回复，另一成员视图中没有这条消息，正文 @ 不渲染为 chip；主对话没有多余的待回复占位 |

结论：单元层面覆盖了投影、发送串构造和合并规则；真实页面验证限于本地环境，没有覆盖多浏览器标签页并发发送。

## 8. 风险与已知遗留

- 输入栏只支持纯文本，不支持附件。
- 视图选择全局记住，不按成员区分。
- 启动失败但未离队的成员仍可发送，行为与在主对话 @ 它一致；只有已离队或正在退出的成员禁用输入栏。
- U+2060 会随正文保存进成员上下文；它不可见，但如果成员原样复制正文，结果里也会带上它。
