---
id: B_20261214_1205_team-execution-events-indexed-store
title: 团队成员执行事件去掉 300 全局截断并改为按成员索引存储
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/features/teamMemberExecutionMerge.ts
  - jiuwenswarm/channels/web/frontend/src/features/teamOrganization/memberToolEvents.ts
  - jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts
  - jiuwenswarm/channels/web/frontend/src/features/browserAgentActivity.ts
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/TeamMembersPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/AgentDetailModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/TeamEventGroupDisplay.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/teamMemberExecutionMerge.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/browserAgentActivity.test.mjs
designs: []
design_note: 修复团队成员执行事件全局 300 上限导致的工具调用计数不增反减缺陷，并将前端存储重构为按 id 与成员索引的结构（P0 + P1），不涉及前后端协议变更（P2 按需分页与虚拟化另行立项）。
---

# 团队成员执行事件去掉 300 全局截断并改为按成员索引存储

## 现象与影响

对应社区 issue openJiuwen/jiuwenswarm#8097（GitHub #15086）：长会话或多轮团队协作中，成员计数汇总（`AgentTeamActivityCard` / `MemberCountSummary`）里成员的“调用工具数”在后续轮次结束后反而比前一轮减少（例如第 2 轮实际新增 3 次工具调用，展示值却减少 2 次）。

## 根因与修复决策

### 根因

1. **全会话共用平铺数组 + 全局 300 上限截断**：
   - `sessionStore.ts` 中 `setTeamMemberExecutionEvents` 将全会话事件 `.slice(0, 300)` 截断；
   - `teamMemberExecutionMerge.ts` 中 `upsertTeamMemberExecutionEvent` 默认 `limit = 300`。
   - 成员计数汇总（`TeamEventGroupDisplay.tsx` 的 `countMemberActivity`）直接按 `executionEvents.filter((e) => e.member_id === memberId && e.kind === 'tool_call').length` 计数。当新事件将旧的 `tool_call` 记录挤出 300 条窗口时，该成员的工具调用计数就会不增反减，且一个高频成员会挤掉其他成员的早期事件。
2. **平铺数组上的高频扫描耦合**：
   - 每次流式增量都会扫描全量数组去重、复制新数组引用，导致所有成员卡片的 `useMemo`、浏览器活动标记 `browserAgentActivity.ts` 的 `.some(...)` 以及 `useWebSocket.ts` 流式 delta 查找 `.find(...)` 全部随事件总数线性退化。

### 修复决策（P0 + P1）

1. **新增按 id 与成员索引的 `ExecutionEventStore`（`teamMemberExecutionMerge.ts`）**：
   - 维护 `byId`、`idsByMember`、`eventsByMember`、`orderedIds`、`toolKeyIndex`、`toolCallIdIndex`、`finalIndex`、`cursorByMember`（为 P2 分页预留）、`toolCountByMember`、`hasBrowserToolEvent`。
   - 去掉默认 300 截断（默认 `limit = Number.MAX_SAFE_INTEGER`），保留显式传入 `limit` 的调用兼容；保留既有 `toolKey`、60s `final` 窗口、`replayed` 合并与半截 replay final 清理语义。
   - 写入/更新单条事件时仅替换受影响成员的切片引用，其余成员切片保持引用稳定；`final` 去重按时间窗先行剪枝并经 `WeakMap` 缓存归一化文本；`mergeRestoredExecutionEvents` 和批量恢复 `executionEventStoreFromList` 经局部可变草稿一次性聚合物化，消除批量恢复的 O(N²) 拷贝退化。
2. **更新 `sessionStore.ts`**：
   - `SessionRuntime` 新增 `teamMemberExecutionStore`，`addTeamMemberExecutionEvent` / `setTeamMemberExecutionEvents` 走索引写入与批量构建，去掉 `.slice(0, 300)`。
   - `runtime.teamMemberExecutionEvents` 挂在共享 prototype 的不可枚举惰性 getter 上（结果按 `WeakMap<ExecutionEventStore, ...>` 缓存），保证全仓无关 `{ ...runtime, X }` 更新不会触发整表物化，且在多次读取同一 store 时复用投影数组引用。
3. **O(1) 浏览器活动标记（`browserAgentActivity.ts`）**：
   - 改为读取 `runtime.teamMemberExecutionStore.hasBrowserToolEvent`（写入时置位、清空时复位），并保留无 `teamMemberExecutionStore`（如测试直接 `setState` 注入平铺数组）时的回退逻辑。
4. **消费侧切换为按成员/按索引读取**：
   - `TeamMembersPanel.tsx` 与 `AgentDetailModal.tsx` 通过 `selectMemberExecutionEvents` 订阅当前成员切片（`AgentDetailModal` 计数直接读 `toolCountByMember`），避免无关成员流式增量触发重算。
   - `useWebSocket.ts` 流式增量改读 `teamMemberExecutionStore.byId[id]`，文件事件去重改查 `eventsByMember[memberId]`（并保留无 store 回退）；`resolveMemberToolOwner` / `memberToolUpdateEvent` 经 `toolCallIdIndex` 按 O(1) 查工具归属成员（`useWebSocket.ts` 与 `memberToolEvents.ts` 不再每帧触发整表物化）。
   - `ChatPanel/index.tsx` 与 `TeamEventGroupDisplay.tsx` 传入并优先使用 `executionStore`（直接读 `toolCountByMember` 与成员切片，`AgentTeamActivityCard` 默认空数组复用 `EMPTY_EXECUTION_EVENTS` 常量，无 store 回退分支排除 `tool_update_only` 与主口径对齐），仅在存在人类成员时再投影 `humanMemberDeliveries`。

## 回归证据与适用范围

- `npm run test:team-member-chat`：28/28 通过（含新增 6 个回归用例，覆盖 >300 事件跨成员/单成员不截断、无关成员切片引用稳定、索引去重与半截 replay 清理、浏览器标记 O(1) 置位与重建、批量恢复不截断、草稿构建等价性与 `toolCallIdIndex` O(1) 归属查询）。
- `npm run test:browser-agent-activity`：6/6 通过（含新增 2 个回归用例，覆盖 `sessionStore` actions 驱动的浏览器活动标记置位/清零、>300 事件不挤掉旧成员工具调用且无关成员引用不变、以及无关 runtime 更新不触发惰性 getter 整表物化并复用投影引用）。
- `tests/teamOrganization.test.mjs`（定向过滤执行事件与组织成员相关用例 `member tool|child final-only|isolates tool|execution`）：5/5 通过（注：全量 `test:team-organization` 在未改动基线上已有 28 条与 composer Stop / org_root_background 相关的既有失败，与本次改动无关）。
- 相邻套件回归：`test:organization-leader-identity`（6/6）、`test:team-task-progress`（64/64）、`test:browser-display`（6/6）、`test:browser-reopen`（31/31）全绿。
- 前端构建：`npx tsc --noEmit && npm run build` 通过。
- 适用范围：纯前端 P0 + P1 优化；P2（后端 `team.history.get` 按成员倒序分页与前端成员过程列表虚拟化）不在本次改动范围。
