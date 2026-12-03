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
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webClientRuntimeAck.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/teamLiveRecovery.test.mjs
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/dispatcher.py
  - tests/unit_tests/agentserver/test_worker_question_recovery.py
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

## Live SSE 独立重连的假空闲修复

复查在 develop `80ccfd61e` 和 0.2.10 `eaf629df6` 上确认：A 完成后，live SSE 单独断开，
B 的开始帧在无订阅窗口未交付；总连接仍为 ready。重连后的 B 正文已经 streaming，但旧收尾窗口
仍拦截输出恢复与 busy metadata。两个分支的真实 HTTP 客户端、完整 hook、App metadata 回调受控对照
均为基线恢复 busy、候选仍 idle；补齐真实 Runtime execution 身份后，修复前候选仍按预期失败。

修复沿用 runtime.snapshot 内部事件，不凭陌生观察者请求或单个 busy 布尔值猜测新轮：

- 普通完成在 ProcessingRoundGuard 保留所属 execution、原始开始的 owner 和收尾 token；
  只有快照证明另一个正在执行的 owner，且查询仍匹配本地轮次和收尾 token，才解除旧保护。
- 同 Worker 的旧 cursor、同 owner、旧 owner 的 child、观察者、待恢复或缺少身份的快照仍被阻止。
  Worker 换代时序号不跨代比较，但仍要求不同的已确认执行与输入身份。
- HTTP metadata 与 WS cursor recovery 都携带查询捕获版本；live SSE 单独重连后自动读取 metadata，
  recovery_pending 最多重试三次。订阅关闭会中止所属查询，不重发 chat.send。
- 快照恢复同时更新停止目标和轮次归属，A 的迟到终态不能结束恢复后的 B。
  暂停、取消及生命周期收尾会更新单调 token，不能被先前已发出的查询穿透。

两个分支前端相关回归分别 146 / 125 项通过，其中独立 live 恢复 12 项、身份与 token 用例 11 项、
WS 新旧执行对照 2 项。独立 live 测试覆盖新执行、Worker 换代、pending 重试、旧 owner/child、观察者、
无身份、暂停/终态交错和关闭订阅；混合执行列表中的 Goal/Team 旁路订阅不被选为前台 owner。
使用真实 HTTP/SSE 与完整 hook，没有真实模型调用。develop 另含上游会话错误生命周期 4 项。
缺少可靠执行身份的旧快照继续保持保护，等待真实开始帧或既有全连接恢复对账，不放宽普通 busy 回包。
原环境完整 swarmflow 验收和上游记忆耗时策略仍是上文记录的独立边界。

## 问题恢复的 claim 失败保护

远端 develop `80ccfd61e` 的 UT 报告确认两个 claim-failure 失败，原因是 `recoverable_control()` 返回空
既可能表示已解决，也可能表示回答正在投递。之前的恢复过滤把两者混同，提前移除了问题正文。
清理前现在再次读取 Runtime 快照：属于该请求/execution 的非终态执行仍等待该 control 时，保留问题正文；
快照或查询能力不可用时也不做破坏性清理。问题当前不可恢复时仍不下发卡片，投递失败后可再次恢复；
回答成功后继续清理失效问题并释放已返回的请求槽位。

扩展原用例覆盖普通轮次/已 idle 轮次、完整日志/帧全部淘汰四种组合，再验证成功回答后不重放、可复用请求 ID。
修复前四种组合均失败，修复后两个分支后台各 226 项通过，包含完整问题恢复、Team/Cron 快照、Worker 恢复、
生命周期、Coordinator 与消息队列回归。本轮两个分支 Vite 构建通过；旧 WHL/浏览器证据的适用范围不变。

## 观察身份与业务归属的修正

对 develop `af5473b63` / 0.2.10 `275d65d54` 的补充审计发现：完成帧属于观察 execution，
或开始帧只有业务 request_id 时，恢复集合可能只记住观察身份，将仍在收尾的旧业务 execution 当作新轮。
真实 HTTP/SSE 客户端和完整 hook 的两个反例均重新置忙，turnRevision 从 1 增为 2；同输入在上一版 PR 保持 idle。
此结果修正上文恢复归属检查已充分的结论，不影响已验证的 Worker 轮次结算与记忆耗时边界。

- 正常完成同时保留开始请求的 ownerRequestId，后续可通过 dispatch / execution 映射恢复缺失的旧业务执行身份。
- 已结算历史只用于排除旧执行；放行必须有当前 revision 的业务 owner 证据，更早轮次不能替当前观察流提供依据。
- 根据快照识别 Team observation_only 与 Goal attach，观察执行和观察请求不能充当当前业务 owner。
  只有观察身份、无法解析业务归属时保持收尾保护；实际新业务 B 的归属可确认时仍恢复 B 的 busy 和停止目标。
- 新旧轮、查询版本、单调收尾 token、Worker/cursor、暂停取消和 child 排除条件继续生效。

新增 10 个身份场景，修复前 9 项失败；新增 HTTP 反例和旧/新业务分离场景中，3 项在修复前失败。
修复后两个分支各自保留的原始反例脚本均 2/2 通过，确认没有放宽输入或改写旧探针预期。
正式测试覆盖 16 项完整 HTTP/SSE 恢复、5 项 WS cursor 归属对照，以及历史 owner、Goal owner、旧 child、
仅 request_id、dispatch 缺失、业务映射缺失与 canonical turn_request_id 的正反场景。

合入当前 develop 目标后，本轮前端分别 163 / 142 项通过，后台各 226 项通过，两个分支 Vite 构建通过。
Cron 完整 hook 继续只补测试资源 loader。真实 Core drain 挂起对照再次确认：handler 仍 active、账本仍 running 时，
目标基线快照 busy=true，当前候选 busy=false。此轮没有调用真实模型，没有部署到原测试环境；
旧浏览器/WHL 证据仍不当作当前安装验收，远端 CI 按实际 head 单独核对。
