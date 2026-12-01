---
id: B_20261201_1753_cron-expression-tab-draft
title: 定时任务切换执行计划标签时恢复手写 Cron 表达式
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/ScheduleEditor.tsx
  - jiuwenswarm/channels/web/frontend/tests/cronScheduleEditor.test.mjs
designs: []
design_note: 补齐执行计划编辑器的标签页草稿行为，沿用已有表单和调度协议。
---

# 定时任务切换执行计划标签时恢复手写 Cron 表达式

## 现象与影响

在定时任务抽屉输入 `0 0/30 9-18 * * ? *`，切到「按间隔」再切回「Cron表达式」，原输入被替换为 `0 0 */1 * * * *`。表单仍可保存，导致定时任务按每小时运行。[GitCode #7585](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7585)

## 关联设计与当前行为

`CronTaskDrawer` 用 `cronExpr` 表示当前表单的执行计划，保存时由 `CronPanel/index.tsx` 将该值传给 `cron.job.create` 或 `cron.job.update`。`ScheduleEditor` 已经为周期、按间隔和单次三个可视化标签保留各自的输入。手写表达式也需要在当前抽屉的标签切换之间保留。

## 根因与修复决策

切换到可视化标签时，`ScheduleEditor` 会将生成的表达式写入父表单。表达式标签原先只有显示开关，输入直接绑定父表单，因此切回来会展示已替换的计划。

在编辑器内记录用户手写的文本，以及编辑已有任务时无法转成可视化计划的初始表达式。回到表达式标签时把草稿写回现有表单字段，输入框、校验和提交共用该值。用户只查看生成式时，表达式标签会继续跟随可视化编辑。`null` 表示当前没有手写草稿，清空后的空字符串也是草稿。

## 回归证据与适用范围

- Windows 10 22H2。已安装 0.2.9 的前端资源和 `develop@93779fbc7` 均复现。使用同一浏览器和环回样例网关，修复前后 `cron.job.create.cron_expr` 分别为 `0 0 */1 * * * *` 与 `0 0/30 9-18 * * ? *`。修复后任务列表回显原始表达式，已有任务重新编辑时也能恢复。
- 在 `jiuwenswarm/channels/web/frontend` 运行 `npm run test:cron-schedule-editor` 可复验 4 个组件用例。未修复基线 1 通过、3 失败，修复后 4 项全部通过。与确认交互、提交守卫、Cron 表达式校验、提前唤醒、心跳校验和实时状态用例合跑，51 通过、0 失败。
- 额外运行的 `cronHistoryReplay.test.mjs` 和 `test:cron-run-notifications` 在干净基线和候选上分别出现同样的 SVG loader 和 `window.addEventListener` 测试环境错误。

## 资料同步

提交范围限执行计划编辑器、组件回归测试及其 npm 入口和本记录。现有用户文档描述任务创建与调度方式，切换标签的草稿保留属于该流程中的表单修复。
