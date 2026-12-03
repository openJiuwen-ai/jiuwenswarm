---
id: B_20261203_1615_team-round-status-owner
title: Team 终态恢复与下一轮状态归属修复
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
designs: []
design_note: 修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/channels/web/frontend/src/features/interruptSettleGuard.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webClientRuntimeAck.test.mjs
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/dispatcher.py
---

# Team 终态恢复与下一轮状态归属修复

## 现象与根因

关联 Issue #7298，develop PR !11638 与 releases/0.2.10 PR !11639。

记忆异步写入的 drain 可以在明确轮次终态后继续等待。Worker 不能把 handler 仍 active 等同于业务仍执行；
已结算轮次的旧 busy 快照也不能经 metadata/runtime recovery 把前端重新置忙。
Worker 的 round_settled、前端收尾保护与状态帧的 worker/sequence 去重共同修复这一链路。

复查另发现两种交错：A 完成后 B 已开始，A 的另一份终态又结束了 B；
历史重试期间 A 完成被处理，B 的真实开始却被 loading 分支丢弃，旧收尾保护因此一直挡住 B。

## 修复决策

- ProcessingRoundGuard 有界记录各会话的已结算身份和当前开始序号。只有已知旧身份或旧序号证明帧过期时才拒绝；
  结合 request/turn_request_id、可用 round/execution 身份与 Worker 代次，不凭陌生 request_id 否定合法观察订阅。
- 本地新发送尚待确认时，旧终态不能结束它；同一持久请求开启新 round 后仍可正常结束。
- processing 状态先校验归属，再更新收尾窗口和 activeExecutionId。拒绝的旧帧不能改写新任务的停止目标。
- 历史加载只屏蔽消息呈现与队列等副作用；合法开始/完成仍推进状态并同步会话列表。
- 保留普通 chat.final 的段边界语义、组织后台/补充输入/Goal 的原有所有权判断以及真实新工作的 busy。

不恢复按 request+布尔值吞掉独立状态帧的旧去重，也不按任意 chat.final 强制 idle。
缺少可识别身份的旧协议帧维持兼容行为；不能仅凭传输请求 ID 猜测逻辑轮次。

## 验证与边界

新增回归先在修复前候选上观察到两项预期失败，均是后台 busy 被前端改成 idle。
实际 WebClient、状态 handler、会话路由、metadata 回调、chatStore 与 event gate 串联覆盖：

- history retry、旧终态、新旧 round 复用同一 request、旧观察流、发送前后确认与 Worker 更换；
- 当前观察流终态、canonical turn_request_id、无身份兼容帧、未见过的旧序号与会话隔离/运行态重置；
- 原完成后 stale busy 不再复活、真实新轮次可开始/完成、拒绝旧终态后 activeExecutionId 保持正确。

修复前候选为 develop 9e56921ce / 0.2.10 6949d3a62。修复后后台各 184 项通过；前端分别 113 / 96 项通过，
覆盖 Team/Cron 快照、Worker 恢复、生命周期、Coordinator 与消息队列。Cron 完整 hook 的原入口与基线同样缺 SVG loader，
其 15 / 14 项通过临时资源 loader 夹具验证，未改变产品模块或逻辑。
两个分支 Vite 打包与 WHL 构建/安装通过，各核对包内和安装后的 285 个后台/前端资源文件。
16 组修复前后对照中，新版本 8 组均符合预期。安装后浏览器 8 组覆盖两个分支、普通/历史恢复及 239ms/1010ms
延迟配置，断言旧终态确实在新轮开始后到达；新轮保持 busy、刷新仍 busy、完成后 idle，记忆收尾仍在等待。
浏览器验收使用生产 InputArea/client/callbacks、安装后的 Worker 与真实 Core drain，业务生产器和 WS 边界受控；
未部署或重放原测试机完整 LLM/swarmflow 任务，不将本地机制验证写成原环境验收。

## 资料同步与遗留

既有 B_20261128_1659_team-sidebar-spin-idle-sync 的 metadata 旁路继续有效；
本次只让生命周期穿过 loading，队列/计划续发等呈现副作用仍在 loading 时返回。
没有新增公共协议、配置或用户文案。Core 的记忆 drain/HTTP 耗时策略不在本修复中调整。

## CodeCheck 与行内评审复查

本轮在 develop `3d7c840728` 与 0.2.10 `5f4a52fadc` 上继续修复：

- G.CTL.03：先归类 execution_terminal，再合并段终态与轮终态，单个 if 的布尔条件由 4 个降为 3 个，保留原终态行为。
- 统一通过 bool 归一化显式 is_processing，开始、结束与 stream claim 使用同一口径；缺少字段不视为完成。
  is_complete 仍须显式为 True，拒绝 1 或字符串等非布尔完成声明，避免扩大轮终态判定。
- 轮级 idle 保留 ask_user 问题，恢复订阅再查询 Runtime 的控制权。问题已答后移除旧交互并释放非 active 槽位；
  旧帧不能清理另一 execution 复用同一 control_id 的新问题。普通 execution/段终态继续沿用既有清理语义。
- 在标记收尾窗口前复用 isRestoredOutputReplay，过滤已恢复输出覆盖的无 replayed 标记旧帧；
  当前轮的较新输出序号、合法观察流与历史加载期间的真实终态仍正常处理。
- 生命周期校正与完成副作用分别幂等。同轮多个独立 idle 均可校正状态，但压缩结算与队列排空只执行一次；
  loading 期间不消耗完成副作用的执行资格，真实下一轮仍能再次执行。

修复前后台新增用例 13 项失败，前端新增用例 3 项失败，均为目标行为断言失败。
本轮修复后两个分支后台各 200 项通过，前端分别 117 / 100 项通过，含完整状态 handler 的副作用验证。
Cron 完整 hook 延续上文仅补 SVG 资源 loader 的临时夹具，未更改其产品逻辑。
上文 WHL/浏览器证据属于前一轮候选；本轮未将其充作新提交的安装或原远端业务验收。
