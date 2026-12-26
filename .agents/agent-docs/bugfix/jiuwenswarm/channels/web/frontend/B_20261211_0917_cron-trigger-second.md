---
id: B_20261211_0917_cron-trigger-second
title: 编辑定时任务时保留 Cron 表达式的触发秒数
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel
files:
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/ScheduleEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/scheduleConvert.ts
  - jiuwenswarm/channels/web/frontend/src/types/cron.ts
  - jiuwenswarm/channels/web/frontend/tests/cronScheduleEditor.test.mjs
designs: []
design_note: 沿用定时任务抽屉已有的七段 Cron 表达式和编辑表单，修复编辑时丢失触发秒数的问题。
---

# 编辑定时任务时保留 Cron 表达式的触发秒数

在 JiuwenSwarm Web 定时任务面板打开一项每天 09:30:15 执行的任务。切到「Cron 表达式」再切回「周期」，父表单原先会把触发时刻改成 09:30:00。也可以直接在时间选择器把分钟改为 31，此时旧表单写回 09:31:00。七段 Cron 表达式的第一段决定任务在这一分钟的第几秒运行。[GitCode openJiuwen/jiuwenswarm 工单 #8001](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8001)

## 根因与修复

`cronExprToSchedule` 识别原表达式的单个数值秒字段后将其丢弃。`scheduleToCronExpr` 为所有周期、间隔和单次排班写入固定的 0。定时任务抽屉保存时直接把这串表达式传给 `cron.job.update`。

表单现在保留表达式中的有效秒数。编辑分钟、切换周期类型或间隔单位时沿用当前排班的秒数。在不同标签之间切换时，各标签恢复各自的草稿。新建排班沿用默认值 0。原文输入仍可编辑有效的自定义表达式。单次排班按任务所在时区比较到秒，以便尚未到达触发秒的任务仍可保存。

## 回归验证

2026 年 12 月 11 日，在开发分支上运行 `npm run test:cron-schedule-editor`。测试挂载实际的 React 编辑器，操作时间选择器和模式标签，读取抽屉用于提交的父表单值。同组 15 项用例在未修复的代码上通过 4 项，修复后通过 15 项。

| 操作 | 上游行为 | 修复结果 |
| --- | --- | --- |
| 打开 09:30:15 的任务，查看原文后返回周期 | 09:30:00 | 09:30:15 |
| 把分钟从 30 改为 31 | 09:31:00 | 09:31:15 |
| 把第 17 秒触发的按小时间隔改成每 5 分钟 | 第 0 秒触发 | 第 17 秒触发，切换其他草稿再返回仍保留 |
| 上海时间 09:30:14 校验当天 09:30:15 的单次任务 | 判为已过期 | 可以保存，到 09:30:15 才判为已到期 |

用例还覆盖按周、每月指定日期、每月指定星期、每年、两种间隔、原有单次排班、零秒及手写草稿。相邻的定时表达式校验 4/4、心跳定时校验 8/8 均通过。修复集中在 Web 编辑和提交前校验，沿用现有网关请求字段。
