---
id: B_20261202_1811_team-turn-end-history-replay-timeline
title: 集群轮末历史回放抹掉实时 team 成员消息时间线
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/services/sessionLive.ts
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/tests/sessionLive.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 前端历史回放合并策略修复，复用现有 team 消息形态与 history 恢复路径，无独立设计文档。
---

# 集群轮末历史回放抹掉实时 team 成员消息时间线

## 现象

GitCode #7453：集群（Team）会话轮次收尾后，实时渲染的
`chat-panel-team-member-message` 时间线被整段替换成历史回放的平铺 assistant
消息。用例 `test_input_bar_mode_select_001` 在轮结束后断言该 testid，15s 内
`element(s) not found`；同一构建下 `test_work_team_038/094` 等轮末断言同类失败。

2026-11-30 构建证据：`chat.final`（20:24:56.257）后 trace 仅有一帧
`chat-panel-team-member-message`（20:24:56.276），下一帧 20:24:56.281 已消失；
20:24:56.833 前端发起 `history.get`，回放完成后 20:24:58.284 的 DOM 为
用户行 + 任务用时 + 平铺 assistant 行，team 卡片计数 0。后端 team 模式、LLM
回复、`team.idle` 和 span 均正常。

## 根因

1. 轮末 `chat.final` / `chat.processing_status(false)` 后，前端刷新
   `session.get_metadata`；`webClient` 在快照带 `history_required` 时派发
   `runtime.history_required`。
2. `App.tsx` 的监听器触发 `history.get`，历史恢复完成后调用
   `replaceHistoryMessages`；该 action 直接替换整个 `messages` 数组。
3. 现有 `retainBubblesArrivedDuringHistory` 只保留「历史开始后新到」的气泡，
   且依赖企业版 team live 订阅；个人版 `idsAtStart` 为 null，当前轮已渲染的
   live team 气泡不会被保留。
4. 历史回放把这一轮还原成平铺 assistant 消息，`chat-panel-team-member-message`
   不再存在。

## 修复

新增纯函数 `mergeLiveTeamMessagesDuringHistory(restored, current)`：

- 只取当前用户轮之后的 live 消息，识别 `team-leader-*`、`team-member-*`、
  `team.leader:`、`team.event:` 形态；
- 与历史回放的平铺消息按归一化正文匹配，命中则原位替换，避免重复气泡；
- `team.event:` 正文按真实信封锁 `event.content`（兼容 `payload.event.content`
  与旧扁平 `content`），实时广播与历史还原用同一文本口径；
- 匹配与同正文去重都限定在历史侧最后一个非补充输入用户轮内，避免跨轮同正文
  把气泡搬到上一轮或误吞本轮气泡；
- 去重只参考进入循环前的历史快照，并按「发送者身份 + 归一化正文」比较；本轮刚
  替换或追加的 live 气泡不作为后续去重目标，同一轮内两个成员都回「收到」或
  leader 复述成员答案时两条时间线都保留；
- 没有对应平铺消息才追加；历史已有同一发送者的同正文 team 消息时不重复；
- 非 team 会话无 team 消息时原样返回，不改动正常历史恢复。

`App.tsx` 的两处历史恢复完成回调（`onReady` / `onEmpty`）都在
`retainBubblesArrivedDuringHistory` 之后调用该函数，再交给
`replaceHistoryMessages`。

## 验证与适用范围

2026-12-03 验证：

- `node --test tests/sessionLive.test.mjs`：17/17 passed，覆盖 leader/成员/真实
  team.event 信封替换平铺行、与历史还原成员行去重、旧扁平 team.event 兼容、
  非 team 不变、无匹配追加、同 ID 不重复、上一轮 team 气泡不复活、跨轮同正文
  只替换本轮行、上一轮同正文 team 气泡不吞本轮气泡、空白归一化，以及同轮两个
  成员同正文、leader 复述成员正文、异成员历史 team 行不吞本轮气泡。工作区无
  `node_modules` 时用 `node:module.stripTypeScriptTypes` 生成与
  `test:session-live` 相同路径的产物后执行该命令。
- 红绿对照：旧实现上 5 条同正文用例失败（12/17），修复后 17/17；此前 4 条
  team.event 信封与跨轮用例也已在修复前源码上验证为红。
- 本次未重跑 `npm run build`（工作区无 `node_modules`）；改动为纯函数与类型，
  语法已由 Node 类型剥离加载验证，tsc/vite 构建待有依赖环境确认。
- 未启动完整服务跑原用例；`test_input_bar_mode_select_001` 与
  `test_work_team_038/094` 的真实 UI 回归待测试实例验证。

遗留：

- 如果轮末时 live team 消息已不在当前 runtime（例如更早被其他路径移除），本函数
  无法恢复；后续可再评估「历史恢复阶段把 leader final 还原为 team 形态」或
  「轮末正常完成不触发整段 history 覆盖」。
- 0.2.10 分支需单独 cherry-pick 本节修复。
