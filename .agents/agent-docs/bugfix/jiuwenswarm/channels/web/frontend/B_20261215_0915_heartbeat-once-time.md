---
id: B_20261215_0915_heartbeat-once-time
title: 一次性心跳任务阻止提交夏令时跳过的时间
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components
files:
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/heartbeatScheduleConvert.ts
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/HeartbeatTaskDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/heartbeatScheduleConvert.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/heartbeatOnceUI.test.mjs
designs: []
design_note: 恢复单次心跳按表单时区保存用户所选时刻的既有约定，保持调度接口和有效时刻的转换规则。
---

## 复现与影响

在 Web 心跳任务中选择单次、`America/New_York`、2027 年 3 月 14 日 02:30。当地当天从 01:59 跳到 03:00。修复前，创建按钮可用，回调收到的排班转换为 `run_at=1805009400`，换回纽约时间为 03:30。用户没有选择这个执行时间。[GitCode openJiuwen/jiuwenswarm Issue #8003](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8003)

![同一时区、日期和时间下，左侧原表单可以提交，右侧修复后的表单提示重新选择](heartbeat-once-time.png)

## 根因与处理

表单原先只校验必填和过期。对不存在的本地时刻，时区偏移迭代能返回时间戳，但按相同时区换算后与输入不符。单次心跳现在将转换结果按所选时区还原，并核对日期和时分。无法还原时沿用无效输入的返回值 0，抽屉提示重选并禁用提交。切换时区或时间后重新判断。秋季重复时刻可以还原，沿用原有选择。共享转换器、Cron 表达式与间隔调度均保持原行为。

## 验证

- 在开发分支与 `v0.2.10` 的前端源码上加入回归测试，转换用例得到错误时间戳，抽屉用例发现按钮仍可用。
- 修复后 `npm run test:heartbeat-schedule-convert` 通过 14 项，`npm run test:heartbeat-once-ui` 通过 8 项。覆盖纽约和伦敦跳时、跳时前后、秋季重复时刻、切换至 UTC 后提交及已有过期校验。
- `test:heartbeat-cron-validation`、`test:heartbeat-status-text`、`test:heartbeat-automation`、`test:cron-schedule-editor` 和 `test:i18n-locales` 合计通过 37 项。
- 在本地 Chrome 挂载真实抽屉，用固定表单检查创建和编辑。中英文提示均可见，跳过的时刻没有触发提交。纽约 03:30、纽约秋季 01:30 和 UTC 02:30 均可提交，回读时间与选择一致。验证范围到提交回调及其排班参数，未向生产调度器创建任务。
