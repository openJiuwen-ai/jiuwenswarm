---
id: B_20261231_1025_heartbeat-interval-input-draft
title: 心跳间隔输入清空后回填最小值导致输入拼接，非整数草稿被静默改写
type: B
author: mengliang0116
author_email: mengliang6@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/HeartbeatScheduleEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/HeartbeatTaskDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/heartbeatInterval.ts
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/heartbeatScheduleConvert.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/fixtures/heartbeatIntervalUIExports.ts
  - jiuwenswarm/channels/web/frontend/tests/heartbeatInterval.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/heartbeatIntervalUI.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/heartbeatScheduleConvert.test.mjs
designs: []
design_note: 纯前端交互缺陷修复，沿用 HeartbeatPanel 既有表单值与提交门禁，无独立 D。社区 issue 与修复 PR 为事实源：GitCode issue #9293 / PR !13681。
---

# 心跳间隔输入清空后回填最小值导致输入拼接，非整数草稿被静默改写

## 现象与影响

心跳任务编辑抽屉的间隔输入框（`HeartbeatScheduleEditor`）把草稿直接绑定为受控数字值，每次 `onChange` 立即把空值或非法值回填为最小值。原值为 30 分钟时，用户清空输入框会立刻变回 `1`，再输入 `5` 实际得到 `15`，任务按 15 分钟静默提交，界面没有任何提示。

早期版本另有同类静默改写：输入 `1.5` 或 `1,000` 被删除非数字字符后解析成 `15` / `1000` 分钟并正常提交。本次一并收敛为「保留原始草稿 + 行内校验提示 + 禁止提交」，带前后空白的粘贴值（如 ` 5 `）在解析时忽略空白，不再误判为格式错误；行内提示通过 `aria-describedby` 关联输入框。

## 关联设计与当前契约

沿用既有契约：`scheduleFormToDto` 以 `intervalSeconds` 为唯一提交源；`HeartbeatTaskDrawer` 的 `canSubmit` 由必填校验与新增的间隔校验共同门控。本次新增 `heartbeatInterval.ts` 纯函数模块作为解析与校验的单一来源，并在 `HeartbeatScheduleFormValue` 增加草稿字段 `intervalMinutesText`。

行为变更：存量任务若间隔低于当前 `limits.min_interval_seconds`，编辑时不再显示按最小值修正后的数字，而是提示低于最小值并禁用提交，用户需先改成合法值才能保存。该行为更安全，属预期变更。

## 根因与修复决策

根因：输入框无独立草稿态，受控值直接回填最小值；校验只在提交后依赖 DTO 归一化，前后端均无格式错误提示。

修复决策：

- 间隔输入改为文本草稿态（`type="text"` + `inputMode="numeric"`），清空或暂不合法时保留原文，不丢失焦点、不回填最小值。
- `parseHeartbeatIntervalMinutesText` 忽略首尾空白后仅接受纯数字且 `minutes * 60` 为安全整数的值；小数、逗号、单位文本判为 `invalid`，不再移除非数字字符。
- 仅当草稿解析为合法整数且不低于 `minHeartbeatIntervalMinutes` 时才同步 `intervalSeconds`；空值/格式错误/低于最小值分别显示 `required` / `invalid` / `min` 行内提示，并设置 `aria-invalid` 与 `aria-describedby`。
- `HeartbeatTaskDrawer` 提交前复用同一校验，存在间隔错误时禁用提交按钮，`scheduleFormToDto` 路径不可绕过。
- 中英文 locale 同步新增 `heartbeat.schedule.interval.required`、`invalid`、`minHint`。
- 拒绝备选：保留删除非数字字符的归一化——`1.5` 会被静默放大成 15 分钟，与本缺陷同类。

## 回归证据与适用范围

2026-12-31 本地验证（结论级）：

- `npm run test:heartbeat-interval` 3/3 通过（含首尾空白、全空白、小数/逗号/单位、安全整数溢出）。
- `npm run test:heartbeat-interval-ui` 5/5 通过（清空后输入 5 提交 5 分钟、非整数草稿保持原文且禁止提交、带空白草稿可提交且提示关联到输入框、低于最小值边界、切换排班类型保留草稿）。
- `npm run test:heartbeat-schedule-convert` 13/13、`npm run test:heartbeat-once-ui` 7/7、`npm run test:i18n-locales` 10/10 通过。
- 未运行浏览器端真机验证；草稿校验覆盖在 JSDOM UI 测试内完成。

外部链接：GitCode issue #9293（现象与复现步骤）、PR !13681（代码评审与流水线记录）。

## 防错模式与资料同步

间隔输入的草稿必须原样保留，只有能解析为合法整数分钟且达到下限时才同步提交值；解析仅容错首尾空白，中间出现小数点、逗号或单位字符必须判为格式错误并阻止提交，禁止用「删除非数字」方式归一化。
