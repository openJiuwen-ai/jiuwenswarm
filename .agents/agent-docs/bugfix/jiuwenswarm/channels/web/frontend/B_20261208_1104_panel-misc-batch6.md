---
id: B_20261208_1104_panel-misc-batch6
type: B
title: 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转）
author: gunner_heart

date: 2026-12-08
designs: []
design_note: 按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。
modules:
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx
files:
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
---

# 批6 面板杂项四缺陷

## 现象

四条互相独立的低频面板缺陷（第二轮盲区检视批6，B-M1 / B-M12+B-L10 残余 / B-L4 / B-L6）：

1. **B-M1 采集任务自定义日期手输非法文本，提交静默失败**。个人上下文「添加采集内容」的日期范围支持自由文本输入（非 `type=date`）。输入 `abc` 等非法文本可通过提交门禁（原门禁只查非空），点击提交后 `dateToStartRFC3339` 里 `new Date(NaN,...).toISOString()` 抛 RangeError——求值在 try 块之外，点击处理无 catch，症状是「点了没反应」（异常发生在请求发出前，按钮也不卡 loading）。
2. **B-M12+B-L10 残余 图视图点击等待人工节点弹出英文占位**。Swarmflow 图视图点击 `waiting_for_human` 节点直接取 `agent.human_prompt || '(SwarmFlow is waiting for your input)'`——历史恢复后的 phase 骨架数据不带 prompt，弹出的是未走 i18n 的英文占位串。树视图同场景已有懒拉对照（`ensureAgentDetail` 按需拉完整体）。B-L10 清单所列其余硬编码文案（格式化/原始/第N轮/错误/结果）已被上游 `852650dda fix(i18n)` 修掉，残余仅此英文兜底串（图视图 + 树视图各一处）。
3. **B-L4 编辑器页签互切静默丢弃草稿**。专家/专家组编辑器顶部页签一键切换直调父面板 `openGroupCreate`/`openCreate`，会 `setDraft(EMPTY)` 重置草稿——填了一半的表单点一下页签就没了，无任何确认。
4. **B-L6 技能图谱渲染循环不可见仍满帧重绘**。skills 面板持久挂载（离开导航仅 `display:none`），canvas 的 rAF 渲染循环是页面级的——面板切走后循环仍以 60fps 执行 stepSimulation+全量重绘烧 CPU。原循环只有组件卸载才会停。

## 根因

1. B-M1：提交门禁与日期转换函数的合法口径不一致——门禁只查 `customStart && customEnd` 非空，而 `dateToStartRFC3339` 假定输入严格为 `YYYY-MM-DD`；两处口径之间的空档（自由文本）没有任何拦截。
2. B-M12：图视图与树视图对「骨架数据可能缺 prompt」的处理不一致——树视图补拉完整体再取值，图视图直接读字段并回退英文硬编码。
3. B-L4：页签切换的入口复用了「新建」入口（会重置草稿），新建场景重置是本义，编辑器内切换丢弃草稿则无确认。
4. B-L6：rAF 循环的停止条件只有「组件卸载」（mounted 旗标），没有可见性维度——`display:none` 不卸载组件，rAF 也继续调度。

## 修复决策

1. **B-M1**：新增 `isValidDateInput` 纯函数（严格 `YYYY-MM-DD` 正则 + Date 回读三字段比对，拒绝 `2026-02-30` 这类回滚日期）并 `export` 供测试直连；`submitBlocked` 的 custom 分支追加合法性检查——门禁与转换函数口径一致，非法输入按钮禁用（与 :296 注释「按钮禁用与 handleSubmit 同一判定」的既有哲学一致）；字段级提示拆两态：空（沿用 `dateRangeRequired`）与填了但非法（新 key `dateRangeInvalid`），`submitAttempted` 后就近显示。不改动 `dateToStartRFC3339` 的抛错行为——门禁收紧后非法值到不了转换函数，保持转换函数单一口径。
2. **B-M12+B-L10**：图视图 onNodeClick 的 waiting 分支改异步——`agent.human_prompt` 空白且 `detail_pending === true` 时先 `loadAgentDetail` 拉完整体、从 store 重读后再取 prompt（与树视图 `handleAgentClick` 同款）；两处视图的兜底串统一改 `t('swarmflow.waitingForHumanFallback')`。
3. **B-L4**：父面板新增 `confirmEditorSwitch(dirty, proceed)` 助手——草稿与空壳 `JSON.stringify` 比较不相等时 `window.confirm`（与同文件卸载/删除入口的确认做法一致；draft 为无方法纯数据对象，键序稳定，stringify 比较可靠）；两个编辑器的 `onCreateGroup`/`onCreateAgent` 调用点包裹。守卫放在调用点而非 `openCreate`/`openGroupCreate` 本身——这两个函数还被新建菜单等入口复用，入口重置草稿是本义，不该弹确认。
4. **B-L6**：rAF 循环加 `running`/`start`/`stop` 门控 + `IntersectionObserver` 观察画布可见性——不可见暂停、重新可见恢复、卸载 disconnect；环境无 IntersectionObserver（老 jsdom 等）时保持旧行为持续运行。

## 回归证据

- 新增 `tests/personalContextAddContentDateRange.test.mjs`（3 用例）：非法日期禁用提交且不触发 RangeError；submitAttempted 后非法区间显示关联字段错误、改回合法后消除且提交恢复；`isValidDateInput` 边界（真日期/不存在日期/带空格/短格式/斜杠）。基线（stash 修复）3 红 → 修复后 3 绿。
- 新增 `tests/swarmflowWaitingPrompt.test.mjs`（4 用例）：图视图懒拉调用与 `detail_pending` 门控、i18n 兜底、两视图无英文硬编码、zh/en key 齐全。基线 4 红 → 修复后 4 绿。
- 新增 `tests/agentEditorUnsavedTabGuard.test.mjs`（3 用例）：`confirmEditorSwitch` 存在且两调用点包裹、draft/groupDraft 均与空壳比较、zh/en key 齐全。基线 3 红 → 修复后 3 绿。
- `tests/skillGraphPanel.test.mjs` 新增 2 用例（可见性门控：隐藏暂停/恢复、卸载 disconnect）并给 setup 注入 IntersectionObserver stub 与 rAF 计数 mock：基线（仅 stash 源码，保留测试）新用例 2 红、存量 6 绿 → 修复后 8/8 绿。
- 存量回归：`test:i18n-locales` 7/7、`test:agent-uninstall-confirm` 2/2、`test:personal-context-capacity` 56/56、`test:swarmflow-run-header-layout` 96 cases、`tsc --noEmit` 0 错。
- 存量既有红（与本次改动无关，stash 单文件复核确认基线同红）：`test:agent-management` 110/111（1 红：teamSkillSelectionActive 守卫正则与上游代码漂移）、`tests/personalContextAuditFeedback.test.mjs` 4/11（7 红：上游 Input 组件新增的 svg 清除按钮 dataurl 在 jsdom 解析炸）。

## 适用范围

仅 web 前端。四条修复互相独立，涉及四个不重叠的面板；`zh.json`/`en.json` 新增 3 个 key（`personalContext.addContent.dateRangeInvalid`、`swarmflow.waitingForHumanFallback`、`agentManagement.form.unsavedTabConfirm`）。B-L10 清单中已被上游 852650dda 修掉的部分不在本变更范围。
