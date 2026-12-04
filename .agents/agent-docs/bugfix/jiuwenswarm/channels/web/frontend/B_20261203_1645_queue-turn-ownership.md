---
id: B_20261203_1645_queue-turn-ownership
title: 旧请求结束事件导致等待队列连续出队并取消首条消息
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/tests/beta3ScopedConflicts.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/loadProductionCallback.mjs
  - jiuwenswarm/channels/web/frontend/tests/webClientRuntimeAck.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
designs: []
design_note: 修复既有等待队列按序执行契约，无独立设计；复用普通聊天请求身份，不改变 Goal 或 Gateway 协议。
---

# 旧请求结束事件导致等待队列连续出队并取消首条消息

## 现象与影响

Issue #7660 的 Code 单 Agent 用例先执行旅游攻略，再将 hello 和天气查询入队。
2026-12-03 测试报告中，两条消息到达 AgentServer 的间隔仅 468ms；hello 被 Gateway
取消，total_chunks=0，且没有进入 runner 的记录。队列计数从 2 很快降到 0，首条消息未执行。

## 当前契约与修复决策

普通等待队列一次只启动一条消息，下一条须等待当前消息结束。已有发送路径会同步置 busy，
但首轮迟到的空 final 又把会话置为 idle，触发下一次 drain；Gateway 的新普通消息会取消
旧请求，因此提前出队最终造成消息丢失。

- 普通发送取得 request_id 时记录当前 owner，并记住被该发送实际替代的旧请求，登记发生在
  processing_status(true) 之前；保留至多 256 个旧身份，避免长期运行时无界增长。
- 旧身份的普通 final 和 processing_status(false) 不得关闭新轮或继续出队；附件尚在上传、
  新发送尚未分配 request_id 时同样不接受上一轮的结束事件。
- 只拒绝实际被本地新普通发送替代的请求，不把任何不同 request_id 一概判旧。历史恢复、
  后端将补充输入准入为普通消息等路径允许独立 request_id，保持已有行为。
- Goal steer 不替换物理 owner；Goal 的专用终态、后台消息与成员输出继续按既有分支处理。

未采用固定延时或单纯增加 busy 标记：迟到事件仍可能越过它们。未去掉 Gateway 的自动取消：
该语义负责普通新消息替换旧任务，问题发生在前端错误地发出了下一条消息。未扩大到跨仓依赖
修改；前端应独立防止已替代请求的结束事件改变当前轮状态。

相关历史记录 B_20261130_2154_goal-stream-terminal-busy 处理 Goal 终态，本记录修复普通聊天
队列，保留其物理流与逻辑 Goal 分离的约束。

## 回归证据与适用范围

2026-12-03，Windows / Node 24，使用分支锁定的前端依赖，在真实 React hook、store、
WebClient 上替换原生 WebSocket 传输，重放协议事件：

- 新增 8 项：Work/Code × 旧空 final/旧 idle × 新消息待启动/已运行。两个目标分支的修复前
  版本均 8 项失败；修复后全部通过。验证 hello 完成前天气查询不会发送、三个回复均保留、
  队列最终清空，且没有前端 interrupt 请求。
- webSocketStreamBoundary 整文件：develop 64/64；releases/0.2.10 61/61。
- interrupt-settle：develop 7/7；releases/0.2.10 8/8。
- session-input：develop 124/129；releases/0.2.10 129/134。对应原始分支的同环境对照
  各有完全相同的 5 项失败：两项 forwarding error、一项 MoA disconnect、两项历史
  reconciliation guidance；本修复没有新增失败。Goal、历史恢复和补充输入的兼容场景通过。
- 两分支的 Vite 生产构建通过；未运行本仓禁止的本地类型检查或格式化。
- 额外执行 runtime-ack 套件，develop 29/30、release 10/28，未通过。develop 的失败为
  测试提取 App 回调时缺少 isAuthRequiredError 绑定；release 有请求夹具未发送及超时等
  失败。该入口不加载本次修改的 hook，其 WebClient、App、store、测试和依赖文件与
  各自基线源码一致；这些结果不计入通过项，也不扩展本次队列修复范围。

测试命令：node --test tests/webSocketStreamBoundary.test.mjs、npm run test:session-input、
npm run test:interrupt-settle。修复前对照使用目标分支原始 hook，其他源码及依赖保持一致。
诊断日志与精确基线保存在本地 artifacts/issue7660-fix-20261203，不提交运行产物。

## 遗留与重验条件

未重跑事故 WHL 的真实模型及浏览器全量用例；本证据证明实际前端组装链的队列时序。
原分支的 5 项会话测试失败保留，远端 CI 状态另行核对。跨仓空事件默认映射 final 的兼容
路径未修改。请求身份、恢复协议或队列发送路径变化时，需重验上述竞态与恢复兼容场景。

## 2026-12-03 评审修正

针对 !11669 的两条、!11670 的三条行内意见，以及摘要中的准备窗口建议，进一步复核并修正：

- 请求身份采用 getPayloadRequestId，并回退 readOutputOrder(payload).requestId；只在
  output_order 中携带单号的旧 final、idle、execution.error 和 chat.error 同样不能释放新轮的队列。
- 普通发送在占位前保留前任状态，分配单号时记录前任身份和流光标。发送拒绝、超时或同步
  transport 异常时，只有失败尝试仍持有该轮 revision / owner 才能撤回自己的替代登记，
  恢复仍运行的前任；晚失败不能抹掉更新的发送。已观察到前任终态时不将它重新置忙。
- 普通新发送在 dispatch 边界 flush 并关闭旧正文游标，使新 delta 建立独立气泡；失败回滚
  可以恢复旧游标。旧 final 仅按 request 身份或对应输入的边界收尾旧消息，保留其最终正文，
  无 delta 的 final 也插回旧输入下。append / patch_segment 保留独立或定向消息语义；
  replace_turn 仅合并该旧轮的输出，并迁移其补充输入引用。
- scoped 收尾不改变新轮的 currentStreamId、isProcessing、thinking 或全局错误；旧
  execution.error / chat.error 只把错误留在旧输入。chat.error 的守卫位于全局 thinking、
  reasoning、MoA 和错误状态修改之前。旧 idle 收尾自己的消息；旧 final 不完成新轮压缩。
- 新发送尚未分配单号时，前任 final 仍可收尾自己的正文，但不释放正在准备的发送占位。
  即使该准备或后续发送失败，已经完成的前任也不会被回滚逻辑重新激活。

将原 8 个场景扩展为 48 个：原 PR 版本两分支均为 8 通过、40 失败；修正后 48 项全部通过。
真实 hook / store / WebClient 整文件回归为 develop 104/104、release 101/101；chat-store-streaming
两分支均 12/12。session-input 仍分别为 124/129、129/134，失败清单与原始目标分支及前一版
PR 完全一致。测试仍使用模拟 WebSocket 传输，不能替代事故 WHL 的真实模型和浏览器验收。
本轮两分支 Vite 生产构建均通过；此前 runtime-ack 的失败记录属于前一版验证，本轮未重跑，
不作为本轮通过证据。

## 2026-12-03 交错输出回归修正

对上一版 !11669 `3abfaa894` / !11670 `df432828e` 的只读复核发现两处新增回归：
准备窗口的旧 idle / execution.error / chat.error 在 16ms delta 缓冲刷新前清空光标，丢失末段；
普通替换发送等待确认时，旧 delta 创建了新气泡，失败回滚不恢复原气泡，导致最终回复重复并
落在失败输入下。五项原始复现两分支均为 1 通过、4 失败，原始目标分支均 5 项通过。

- 提取单一的请求输出归属判断，供输出查找、旧 delta 插入及旧终态收尾共同使用。
- 旧 idle / error 收尾前，仅刷新属于该 request 的待处理 delta，再清理旧消息光标。
- 被替代普通请求的在途 delta 回写自己的输出段；尚无输出时插回原输入下。此路径先于
  foreground 恢复和 execution_id 更新，保留新轮光标、thinking、revision、执行身份及队列。
- 为被替代请求保留输出段 ID，终态及回滚时清理，并与 256 项旧身份上限共同淘汰。
  失败回滚读取该段的最新正文；工具边界前已结束的段不重新启动，边界后的在途正文另起段。
- 不把任意不同单号的输出都归为旧轮；Team、Goal、跨会话与自动运行继续使用现有专用路径。

新增 16 项真实 hook / store / WebClient 协议回放：有/无既有 delta、拒绝/超时、顶层/
output_order 单号、旧新输出交错、工具边界、准备窗口四种终态。上述上一版 PR 两分支均
2 通过、14 失败；当前 16/16 通过。整文件 develop 120/120、release 117/117；两分支
chat-store-streaming 均 12/12。session-input 仍分别 124/129、129/134，失败名称与原始
目标分支同环境对照相同。两分支 Vite 生产构建均通过；未运行静态检查或格式化。

本地证据位于 artifacts/issue7660-regression-fix-20261203；此前只读复核位于
artifacts/issue7660-audit-20261203。不提交运行产物，未重跑事故 WHL 的真实模型或浏览器全量
用例；远端 CI 与本地回放分别记录，既有 session-input 失败和未重跑的 runtime-ack 不计入通过项。

## 2026-12-03 独立后台输出归属修正

复核 !11669 `80a4ec93f` / !11670 `82460cbb3` 发现：已启动的 Heartbeat / 跨会话请求在
普通输入 A 后才输出正文、随后 B 替代 A 时，A 的迟到 final 会将独立后台回复纳入 owned，
覆盖正文并关闭流式标记。两个原始目标分支的对应场景通过，PR 两分支均失败。

requestOutputContext 现在从输入匹配、普通输入边界和输出归属中排除带 automation /
crossSession 的消息。独立后台输入不截断普通轮的兼容回退边界；独立输出即使处于同一
时间区间也不能被普通 final、idle 或 error 收尾。输出查找、旧 delta 回写、失败回滚及
replace_turn 共用该判断，不增加协议或并行身份模型。

新增 18 个真实 hook / store / WebClient 场景覆盖两类后台 × 七种终态/落地动作，以及后台
输入交错后的旧 delta、失败回滚和带/不带 output_order 的兼容。上述上一版两分支均为
2 通过、16 失败；当前 18/18 通过。完整流式套件 develop 138/138、release 135/135；
chat-store-streaming 均 12/12；session-input 仍为 124/129、129/134，保留与原始目标分支
相同的 5 项失败。两分支 Vite 生产构建通过，未运行静态检查或格式化。

证据保存在本地 artifacts/issue7660-background-fix-20261203；此前只读复核位于
artifacts/issue7660-final-audit-20261203。不提交运行产物，真实模型/浏览器全量验收及
runtime-ack 仍未重跑，新提交远端 CI 不计作本地通过证据。

## 2026-12-03 连续失败回滚链修正

复核 !11669 `eab6d1906` / !11670 `ef2151735` 发现：A 运行时 B、C 两次普通替换都失败，
若 C 先失败会恢复 B，但 B 的后续失败被 C 的 revision 挡住；若 B 先失败，C 后续又恢复
已失败的 B。A 的 final 只收尾正文，前台仍 busy，下一条队列消息无法发送。两种顺序在
原始目标分支均通过，在上述 PR 两分支均失败。

- 普通发送记录 pending / admitted / failed 结果及前任快照；非当前发送失败也登记结果。
  当前失败恢复时沿前任引用跳过失败尝试，撤销有效恢复目标的过期登记。失败单号仍保留
  过期标记（沿用 256 项上限），其迟到开始、final、idle 和 error 不得再改写恢复后的新轮。
- 恢复到仍等待确认的旧尝试时，归还当前 revision，使其后续失败能够继续回滚；尚有效的
  更新 owner 或附件准备窗口仍由既有 owner / revision 条件保护，不被较旧失败覆盖。
- RPC 成功、runtime.accepted(true)、processing_status(true) 结束该发送的回滚资格。
  单号仅在 output_order 上的启动帧同样确认准入；已记录终态的请求也不能被迟到 RPC
  失败重新激活。ACK 超时不撤销已获得服务端准入的物理流。
- 仅保留未完成普通发送或仍为 owner 的失败记录；准入删除登记并断开前任引用，恢复和
  换 owner 时清理非当前失败记录。Goal steer 不进入普通发送回滚链。
- 若有效原请求已结束，先记录失败提示，再按现有队列/暂停守卫继续发送；仍运行的原请求
  则恢复其最新正文和光标，等待自己的终态，不提前出队。

新增 36 项真实 hook / store / WebClient 回放：两次/三次替换的全部失败排列，原请求终态
在失败前/中/后，拒绝与超时混合，RPC/事件准入，附件准备与后续 dispatch，以及无前任和
终态后的迟到 RPC 失败。上述上一版两分支均 4 通过、32 失败；当前 36/36 通过。
完整流式套件 develop 174/174、release 171/171；chat-store-streaming 均 12/12；
session-input 仍为 124/129、129/134，失败名称与原始目标分支相同。两分支 Vite 生产构建
均通过，未运行静态检查或格式化。各失败排列还验证恢复后两轮队列推进，以及旧失败
单号的顶层/output_order 开始、final、idle 和两类 error 不会提前释放队列。

证据位于本地 artifacts/issue7660-cascade-fix-20261203，前述只读复核位于
artifacts/issue7660-current-review-20261203。未重跑真实模型/浏览器全量验收或 runtime-ack，
这些未执行项与既有失败不计入通过证据；远端 CI 另行核对。

develop 同步上游 `254f9abab`，解决同一启动帧处理块的冲突，保留新轮错误标记清理及
普通发送准入两项行为。合并后重跑：流式套件 174/174、chat-store-streaming 12/12、
session-error-lifecycle 4/4、Vite 生产构建通过；session-input 仍 124/129，失败名称与
原始目标分支对照相同。旧请求终态及错误在修改会话级错误标记之前返回，不影响新轮。

## 2026-12-03 附件准备与发送顺序修正

复核 !11669 `8d6f6af82` / !11670 `d068d3964` 发现：B 等待附件持久化时，C 已发送并
准入；B 后续才发出且失败，会夺取 owner 却保留上传前的 revision。失败回滚被版本守卫
挡住，C 的终态又被视为过期，导致 Agent 队列停住或 Team 一直忙碌。前述 8 个交错场景
在目标分支均通过，在上述两版 PR 均失败。

- 同一会话的普通输入按提交顺序完成附件/素材准备并发出。后续输入只等待前一次实际分配
  发送单号或准备失败，不等待 RPC 确认或模型完成；这是为保持提交顺序所做的等待。
- 准备链按会话隔离，分配发送单号时释放，finally 兜底释放；Goal steer 继续使用专用
  输入生命周期，不进入普通准备链。
- 等待结束后刷新有效前任快照。前次准备从未发出就失败时继承其前任，避免恢复乐观 busy；
  若后台新请求已更新 owner，则以当前 owner 为准。连续失败仍复用既有回滚链。
- 先发请求的开始帧不能清掉后续准备中的占位标记。匹配当前请求的 idle 即使缺少开始帧，
  也会记为已结束并清理发送标记，防止迟到 RPC 失败恢复更早任务。

新增 24 项真实 hook / store / WebClient 回放。上述两版 PR 均 2 通过、22 失败；当前
24/24 通过，完整流式套件 develop 198/198、release 195/195。覆盖 Agent/Team、开始帧
有/无、拒绝/超时、准备失败释放、连续失败、前任结束/仍运行、后台新请求准入、会话隔离、
Goal steer 绕过及匹配 idle 后迟到 RPC 失败。

两分支 chat-store-streaming 均 12/12，develop session-error-lifecycle 4/4；session-input
仍分别 124/129、129/134，失败名称与原始目标分支的 5 项相同。两分支 Vite 生产构建均
通过，未运行静态检查或格式化。证据位于本地 artifacts/issue7660-preparation-fix-20261203；
前述只读复核位于 artifacts/issue7660-postfix-review-20261203。真实模型/浏览器全量验收和
runtime-ack 未重跑，既有失败及新提交远端 CI 不计入本地通过项。

## 2026-12-03 成功停止后的在途普通发送失效

复核 !11669 `f7e72e06c` / !11670 `806b1d197` 发现：B 等待附件持久化、C 等待 B 的准备链时，
用户暂停/取消已收到成功回执；B 后续失败却会释放 C 并发出 chat.send。取消场景的 C 已标为
stopped，仍被发送。Agent/Team × 暂停/取消 4 项在目标分支及前一版 PR 均通过，上述两版均失败。

- 跟踪尚未完成的普通发送，以成功且实际停止的 chat.interrupt_result 为边界，将在途输入
  标为 stopped，清理接受/时间戳等待标记，释放准备链。暂停后的 resume 不自动重送这些
  尚未准入且已停止的输入；用户可显式重新提交，原消息及附件仍保留。
- 等待前任、附件 RPC 返回、实际分配单号、chat.send 回应及异常路径均检查停止标记。
  已终止或被后继替代的请求保留过期身份，迟到 ACK、超时、开始/终态和错误不能恢复旧轮或出队。
  Agent 可续跑的当前原流保留身份；Team 则停止前台流，通过下一条输入继续。
  已在途的上传 RPC 不强制中止，但后续文件上传及 chat.send 被阻止。
- 成功回执后新提交的普通输入使用新的准备链，不等待旧上传；失败的停止、work_stopped=false
  的暂停不作废输入。处理中的新普通输入存在时，历史 replay 停止记录不参与当前生命周期。
- 新增浏览器内的 sendStopRevision 供 App 保护草稿恢复，成功停止和 Runtime 重建均分配新的
  代次。发送失败回调只有仍处于原代次时才恢复草稿，避免迟到回调覆盖新草稿或重建的会话。
- 仅处理普通发送；会话之间隔离，Goal steer 保留专用路径。测试夹具补齐 release 已有的
  normalizeComposerSkillOrder 依赖，生产技能归一化逻辑未改动。

新增 41 项真实 hook / store / WebClient 流式场景，两个分支全部通过；完整套件 develop
239/239、release 236/236。覆盖 Agent 原流续跑及 Team 新输入与旧终态隔离。原 4 项在修复前
均 0/4、当前均 4/4。新增 3 项 App 草稿保护
场景修复前 1/3、当前 3/3，完整发送/草稿测试两分支均 28/28；其中流式套件还直接执行
生产 App 恢复函数，验证停止后 Runtime 保留及重建两种情况都不会覆盖新草稿。

两分支 chat-store-streaming 均 12/12，develop session-error-lifecycle 4/4，Vite 生产构建
均通过。session-input 仍为 124/129、129/134，保留原基线相同的 5 项失败；本轮额外重跑
runtime-ack 为 29/30、10/28，App personal workflow 为 16/17、13/17，失败名称与同环境
修复前 App 源码对照完全相同，未计入通过项。未运行静态检查或格式化。

证据位于本地 artifacts/issue7660-stop-fix-20261203；此前只读复核位于
artifacts/issue7660-preparation-review-20261203。未重跑事故 WHL 的真实模型/浏览器全量
验收；远端新提交 CI 与本地结果分别核对，不以继承的标签代替新提交检查结果。

## 2026-12-03 同步目标分支后的交互复验

分别同步 develop `52703a080` 和 releases/0.2.10 `618ed0012`，解决 processing 状态处理块
与上游 ProcessingRoundGuard 的冲突。被替代请求的身份过滤和旧输出收尾位于轮次守卫及
markInterruptSettled 之前，避免旧终态修改新轮的收尾窗口；保留有效新轮的执行身份更新、
普通发送准入和上游 Team 恢复逻辑。

新增的上游 ACK 测试夹具补齐普通发送依赖，并直接提取生产 isStaleForegroundTerminal
闭包执行，没有将该守卫替换为空操作。合并后完整流式回归仍为 239/239、236/236，发送/草稿
均 28/28，chat-store-streaming 均 12/12；ACK 套件为 57/57、55/55 全部通过。
interrupt-settle 分别 63/63、64/64，真实 HTTP/SSE Team live recovery 两分支均 28/28。
develop 额外 team-leader-messages 10/10、history-restore-pagination 14/14、
session-error-lifecycle 4/4；两分支 Vite 生产构建通过。

合并后 session-input 为 130/135、129/134，仍是原基线相同的 5 项失败；
App personal workflow 为 16/17、13/17，失败名称与前述同环境修复前对照相同。
上述失败和未执行的事故 WHL 真实模型/浏览器全量验收不计入通过项。

## 2026-12-03 旧终态执行身份写入隔离

复核 !11669 `0a1e34d15` / !11670 `688600250` 发现：普通旧 final / chat.error 在被
isStaleForegroundTerminal 拦住之前，resolveEventSessionId 已将旧 execution_id 写回当前
Runtime。队列虽不再提前出队，运行中的 hello 却被标成旧 guide 的执行；点击队列“立即发送”
时会携带错误的 expected_execution_id。服务端 enqueue_bound_session_input 对已结束或不存在
的目标执行拒绝补充输入。前述读代码与真实 hook 回放证据位于 artifacts/issue7660-stop-review-20261203。

在普通旧 final 路由前判定归属，仅抑制其执行身份写入，保留旧输出的原有收尾路径；Goal、
跨会话、自动化和子任务总结继续沿各自现有路径。chat.error 同样在路由前计算旧轮判定，
并复用该结果收尾旧输出。有效当前事件仍可更新执行身份，不改公共协议或服务端准入规则。

新增 18 项真实 hook / store / WebClient 回归，覆盖 Work/Code、旧 final/error、顶层及
output_order 单号、下一轮待开始/已运行，以及无旧帧的正向对照。修复前两分支均 2 通过、
16 失败；修复后均 18/18。断言旧终态不会污染或凭空恢复新轮 execution_id，天气查询仍在
队列；随后通过实际 queuedTaskId 发送入口，断言 input_mode=steer、
expected_execution_id=execution-hello，并以 runtime.accepted 验证输入被接收、移出队列，
原 hello 执行继续运行。

完整流式套件 develop 257/257、release 254/254；ACK 57/57、55/55；
Team HTTP/SSE live recovery 两分支均 28/28；develop session-error-lifecycle 4/4；
两分支 Vite 生产构建通过。session-input 为 130/135、129/134，仍保留与修复前完整名称
一致的 5 项失败，不计入通过项。证据位于 artifacts/issue7660-identity-fix-20261203。
原生 WebSocket 传输由测试替身回放；未重跑事故 WHL 的真实模型/浏览器全量验收，
新提交远端 CI 另行核对。未运行本地静态检查或格式化。
