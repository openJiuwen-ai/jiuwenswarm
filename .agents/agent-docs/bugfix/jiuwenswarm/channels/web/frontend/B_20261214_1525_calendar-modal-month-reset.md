---
id: B_20261214_1525_calendar-modal-month-reset
type: B
title: 日期范围日历翻月后关闭再打开不回当前月，翻页状态跨开关残留
author: gunner_heart

date: 2026-12-14
designs: []
design_note: 按既定缺陷修复队列（第二轮盲区检视批7 B-L9④）执行，无新增设计文档。
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx
  - jiuwenswarm/channels/web/frontend/tests/personalContextAddContentDateRange.test.mjs
---

# 日期范围日历翻月后关闭再打开不回当前月，翻页状态跨开关残留

## 现象与影响

「添加内容」编辑抽屉的自定义时间范围日历弹窗（CalendarRangeModal）：打开时停在所选日期所在月（如 fixed 区间 2026-12-01 则初始停在 2026年12月）；点 `<`/`>` 翻月后关闭弹窗，再次打开时日历停在**上次翻到的月份**，不回到所选日期所在月。用户需要自己再翻回来才能看到已选区间，选择区间越久远（翻得越多）这个偏差越明显。同一次抽屉会话内每次开关都保留上次翻页位置，抽屉关闭重开才复位。

## 根因与修复决策

根因是组件生命周期与弹窗可见性脱节。旧实现里 CalendarRangeModal **常驻挂载**，由 `open` prop 控制可见性（`open=false` 时仅 `return null`），翻月状态 `leftMonth` 收在该组件的 useState 里——`return null` 只是不渲染 DOM，组件实例与 state 都还在，重开时 useState 不会重新初始化，于是翻页位置跨开关保留。

修复决策：把可见性判断收回调用方，改**条件渲染**——调用点从 `{calendarOpen && ...}` 之外的常驻组件加 open prop，改为 `{calendarOpen && (<CalendarRangeModal ... />)}`。挂载即初始化：每次重开组件重新 mount，`leftMonth` 的 useState 初始化函数重新执行，从当前所选日期推导月份，天然回位。两个调用点（custom 区间 `calendarOpen`、飞书区间 `feishuCalendarOpen`）同改；组件签名删去 `open` 字段与 `if (!open) return null` 分支。与 B-L9②（tooltip 状态收回按钮组件）同属一类「状态生命周期与可见性脱节」的修复模式：与其依赖隐藏路径清理状态，不如让挂载/卸载本身承担状态生命周期。

## 回归证据与适用范围

- 扩充 `npm run test:personal-context-date-range`（tests/personalContextAddContentDateRange.test.mjs，新增第 4 用例）：打开日历断言初始月含「12月」→ 翻 2 月断言月份实际变化 → 点弹窗内关闭按钮断言 modal 卸载（`querySelector` 为 null）→ 重开断言月份回位「12月」。红绿双向：红证 stash AddContentDrawer.tsx 打旧码基线——重开后停在「2026年 10月」而非「12月」断言失败（1/4 红，恰好复现缺陷本义）→ 修复后 4/4 绿。
- 回归：`npx tsc --noEmit` 0 错误。UI 复现：esbuild 打包 AddContentDrawer（与测试同 mock 链）+ Edge headless CDP 截图——基线重开红框标注「2026年 10月」，修复重开绿框标注「2026年 12月」且已选区间高亮正常（demo/drive-calendar-range.mjs）。
- 用例注意：`.pc-drawer__close` 在抽屉头部与日历弹窗头部各有一个（同名类），测试须限定 `.pc-drawer__calendar-modal .pc-drawer__close`——querySelect 命中抽屉级按钮会把整个编辑抽屉关掉。
- 适用范围：仅 CalendarRangeModal 的挂载方式变化；组件内部渲染、选区逻辑（pick/区间高亮/错误提示）与确认关闭行为不变。用户可见行为变化：重开日历总是停在所选日期所在月，不再残留上次翻页位置。边界行为：start 为空或无效时 useState 初始化回退 `new Date()`（当前月）——用户清空日期输入后重开日历回位当前月而非上次所选月，属组件既有回退语义，条件渲染只是让该回退在每次打开时生效。
