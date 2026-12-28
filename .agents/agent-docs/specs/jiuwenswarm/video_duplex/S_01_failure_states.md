---
id: S_01_failure_states
title: 全双工状态与结构化错误契约
type: S
author: yzdnh123
author_email: yzdnh123@gmail.com
modules: [jiuwenswarm/extensions/video_duplex/frontend, jiuwenswarm/channels/web/frontend/src/applicationPlugins]
files: [jiuwenswarm/extensions/video_duplex/frontend/duplexFailure.ts, jiuwenswarm/extensions/video_duplex/frontend/duplexReceiptLease.ts, jiuwenswarm/channels/web/frontend/src/applicationPlugins/applicationFailure.ts]
---

# 全双工状态与结构化错误契约

本规约承接用户要求：先完善状态图，再迁移错误机制。图中状态由已有生命周期推进；诊断层记录已观察状态，不替代媒体、服务端任务和历史队列的控制权。失败对象在清理前捕获，包含 kind/version、领域、前后状态、操作、原因码、诊断详情及可选运行批次/会话归属。后继由明确的失败规则及实际回执确定；记录缺失不能伪装成等待确认，不凭报错虚构任务 failed 或连接 disconnected。

## 九个运行域

每个域允许初始 unknown；首次事件由权威生命周期确定状态。以下图描述当前生命周期和诊断接入的契约；自环代表失败时捕获快照，能否重试仍由原控制逻辑决定。

### 会话运行时

运行时 store 的 idle/starting/active 是媒体会话投影；任务退出取消是独立异步动作。

```mermaid
stateDiagram-v2
[*] --> idle
idle --> starting: 开启并分配新批次
starting --> active: 面板报告就绪
starting --> idle: 启动失败或用户停止
active --> idle: 主动退出或连接结束
active --> starting: 替换会话先结束旧批次
idle --> idle: 控制器未就绪，报告 not_ready
```

### 连接

启动音频与输入错误属于各自领域；只有实际建立传输和握手属于连接域。

```mermaid
stateDiagram-v2
[*] --> configuring
configuring --> initializing: 配置已取得
initializing --> connecting: 组件与设备初始化完成
connecting --> ready: 服务确认就绪
connecting --> closed: 握手失败并完成清理
configuring --> closed: 配置失败并清理
initializing --> closed: 组件创建失败并清理
ready --> awaiting_confirmation: 通信异常，等待传输确认
awaiting_confirmation --> ready: 服务确认仍就绪
awaiting_confirmation --> closed: 收到关闭事件
ready --> closed: 服务关闭或网关中断
closed --> configuring: 新批次重建
```

### 语音输入

设备权限失败从 permission 捕获，采集初始化失败从 initializing 捕获；随后清理由 stop 推进。

```mermaid
stateDiagram-v2
[*] --> vad_loading
vad_loading --> permission: 人声检测及播放初始化完成
permission --> initializing: 获得麦克风
initializing --> capturing: 采集链已初始化
capturing --> transcribing: 发起语音识别
transcribing --> capturing: 识别完成或失败并结束本轮
capturing --> capturing: 人声检测运行错误
vad_loading --> stopped: 启动失败后清理
permission --> stopped: 拒权后清理
initializing --> stopped: 初始化失败后清理
capturing --> stopped: 停止输入
transcribing --> stopped: 会话结束
```

### 模型回应

服务端回应 ID 决定本轮归属；错误快照先于响应释放。迟到的旧响应不得覆盖当前轮状态。

```mermaid
stateDiagram-v2
[*] --> idle
idle --> awaiting: 发起回应请求
awaiting --> generating: 服务创建回应
idle --> generating: 服务自动创建回应
generating --> idle: 回应完成或取消
generating --> generating: 失败事件先捕获诊断
awaiting --> awaiting: 回应尚未确认或事件解析失败
generating --> stopped: 会话结束
awaiting --> stopped: 等待期间会话结束
idle --> stopped: 空闲时会话结束
```

### 音频播放

模型回应结束与音频播放结束互相独立，播放是否完成以工作线程 drained/cleared 为准。

```mermaid
stateDiagram-v2
[*] --> initializing
initializing --> idle: 音频链初始化完成
idle --> playing: 开始播放音频
playing --> idle: drained 或 cleared
playing --> playing: 解码失败时捕获快照
initializing --> stopped: 初始化失败后清理
idle --> stopped: 停止会话
playing --> stopped: 停止会话
```

### 后台任务及控制

任务状态来自服务端事件，排序/停止请求失败不改变任务执行状态。waiting_user 是服务端状态，UI 可投影为 running。

```mermaid
stateDiagram-v2
[*] --> submitting
submitting --> queued: 接受任务并排队
submitting --> running: 服务直接开始执行
submitting --> failed: 服务确认提交失败
submitting --> awaiting_confirmation: 请求结果未确认
submitting --> rejected: 本地校验拒绝，未提交
awaiting_confirmation --> queued: 任务回执确认排队
awaiting_confirmation --> running: 查询或回执确认执行中
awaiting_confirmation --> completed: 查询或回执确认完成
awaiting_confirmation --> failed: 查询或回执确认失败
running --> awaiting_confirmation: 控制请求异常，等待状态查询
queued --> running: 服务端开始执行
running --> waiting_user: 等待原生交互
waiting_user --> running: 用户回答后继续
queued --> cancelling: 服务确认开始取消
running --> cancelling: 服务确认开始取消
cancelling --> cancelled: 服务确认取消完成
cancelling --> completed: 取消竞争中任务已完成
queued --> cancelled: 服务直接确认取消
running --> cancelled: 服务直接确认取消
waiting_user --> cancelled: 等待回答时被取消
waiting_user --> failed: 等待回答时服务报告失败
running --> completed: 服务确认完成
running --> failed: 服务确认失败
queued --> failed: 服务报告调度失败
queued --> queued: 排序或停止请求失败
running --> running: 控制请求失败
```

### 历史记录

接收成功与落盘确认分开；失败保留待重试事件，不推断模型或任务失败。

```mermaid
stateDiagram-v2
[*] --> accepting
accepting --> persisting: 服务接受事件
accepting --> accepting: 接收失败，等待原重试逻辑
persisting --> awaiting_confirmation: 落盘失败，保留原事件
accepting --> awaiting_confirmation: 接收失败，等待原事件确认
awaiting_confirmation --> ready: 同一历史事件落盘确认
awaiting_confirmation --> accepting: 重交原事件
persisting --> ready: 落盘确认后移出队列
persisting --> accepting: 未确认事件重新提交
ready --> accepting: 新历史事件
```

### 结果订阅租约

请求不重叠；持续失败仅提示一次，恢复成功后下一次失败可再次提示。退订后不再报告迟到结果。

```mermaid
stateDiagram-v2
[*] --> subscribing
subscribing --> ready: 订阅确认
subscribing --> unconfirmed: 订阅失败
ready --> renewing: 定时续租
unconfirmed --> renewing: 重试租约
renewing --> ready: 续租确认
renewing --> unconfirmed: 续租失败
ready --> stopped: 会话结束并退订
unconfirmed --> stopped: 会话结束并退订
renewing --> stopped: 会话结束并退订
```

### 屏幕输入

共享取消、环境不支持、首帧不可用与图像能力被拒绝分别记录操作和原因码；保留语音会话可用性。

```mermaid
stateDiagram-v2
[*] --> idle
idle --> permission: 请求共享
permission --> capturing: 获得共享流
permission --> permission: 取消或权限失败时捕获快照
capturing --> capturing: 首帧未就绪时捕获快照
capturing --> permission: 继续添加共享屏幕
capturing --> stopped: 轨道结束或用户停止
capturing --> stopped: 模型拒绝图像输入
stopped --> permission: 再次共享
```

## 错误展示与隔离

```mermaid
stateDiagram-v2
[*] --> captured: 失败发生前状态快照
captured --> normalized: 明确原因码优先，协议字段其次，文本识别兜底
normalized --> discarded: 运行批次已失效或会话归属不符
normalized --> stored: 属于当前展示作用域
stored --> visible: 按当前语言渲染
visible --> visible: 切换语言后重新渲染同一对象
visible --> dismissed: 用户关闭
visible --> visible: 新诊断替换原错误，摘要与详情同时更新
visible --> visible: 同标识回执回填后继状态及修订号
dismissed --> visible: 新事件或恢复后的新失败
```

```mermaid
sequenceDiagram
participant oldRun as 旧会话
participant store as 运行时
participant newRun as 新会话
oldRun->>store: 退出，递增运行批次并发出任务取消
newRun->>store: 启动，分配新批次
oldRun-->>store: 旧取消请求迟到失败，携带原批次
store->>store: 批次不符，忽略展示
newRun-->>store: 当前批次失败对象
store->>store: 保存对象并显示
```

## 表示与迁移规则

- 原因码优先级：调用点明确指定；结构化协议 code/status/name；最后才识别错误文本。配置、能力、服务故障不得被文本中的 WebSocket 一词覆盖。
- 分类与静默判断共用 duplexErrorFacts，只读取原因文本、code/status/name/type；request/event/response/call 等诊断编号保留在详情，不参与原因判断。已格式化字符串中的已知上下文字段也先剥离。文本中的数字只有明确标为 HTTP/status/code 才按 HTTP 故障解释，不能把 trace-401 等片段当状态码。
- 在调用点没有明确指定原因码时，结构化 HTTP 401/403/429/5xx 先于 invalid_request_error 等通用封装码；其它明确的结构化鉴权、访问、额度、服务故障也先于通用参数/能力类别。音频格式、Base64、采样率语义可细分 unknown/parameter/unsupported，但不得覆盖鉴权、配额、服务或连接故障。原因细分与详情提取相互独立，不删除原始诊断。
- 初始摘要仅显示原因正文，不加“原因”前缀；移除影响文案。状态、操作、转移及技术原文全部置于默认收起、可手动展开的详情中；同一记录确认更新不重置用户展开状态。未知原因使用所属领域的本地化说明。
- 摘要采用已确认结果、具体原因与领域/操作共同选择的双语文案。失败对象的可选 reasonKey 仅是受控资源标识，不能保存供应商原文。已知缺少配置项、设备权限/不存在/不可读、音色、额度/限流及重试耗尽等优先给出具体说明；已登记操作即使根因未知也有操作专属说明，不降为通用领域句。未登记操作才允许领域兜底。
- task/execute_task 的明确 failed 必须表达任务已失败，不能说提交未确认；控制请求超时则保留结果待确认，不引导重发变更请求。认证和服务等结构化硬故障不能被诊断中的配置缺失或超时字样覆盖。面向实时模型的密钥/额度建议不得套用到后台任务服务。
- 确认更新（revision > 0、resolution=confirmed）根据实际后继改写摘要：连接就绪/关闭、历史保存成功、订阅恢复/停止和后台任务查询结果均使用对应事实；不继续显示等待确认。原原因和诊断详情保留，确认的任务状态不等于证明原请求执行成功。摘要仍为自然语言正文，不增加状态行或“原因”标签。
- 数据层保存结构化对象，禁止保存已翻译摘要作为错误事实，也禁止根据 State:/状态：前缀推断类型。
- 全双工媒体与面板使用 onFailure；运行时使用 setTaskFullDuplexRuntimeFailure。仓内现有消费者已迁移并删除 describeDuplexError 及旧字符串回调；诊断提取与屏幕原生异常分类分别独立维护。
- 任务展示保存 failure，另以 failureContext 保留服务端状态及文案命名空间，避免 waiting_user 的 UI 投影覆盖真实状态；公共任务控件在渲染时翻译。控制器未就绪也生成同种对象；其它插件的普通错误显示保留原契约。
- 运行时分配 run 标识；退出取消、媒体回调捕获发起时的归属。历史写入可以继续重试旧记录，但不得借用新会话的状态解释旧错误。
- 主动清理的退订失败及遥测失败不会显示。可恢复的表单字段缺失由原生交互处理，不制造连接失败。屏幕预览播放拒绝若阻断首帧，须由画面就绪检查反馈。

## 验收与删除条件

### 非必要提示的静默规则

明确的无有效音频、无人声、空输入缓冲与识别输入过短属于正常输入结果，不创建 Failure 对象，也不进入错误展示状态图；保留诊断事件。结束本轮输入等待后保持 capturing，按既有调度处理排队结果；不得取消已有回应或播放，不得清理新一轮输入。启动前的空输入不能替代真正的启动确认，也不能关闭启动超时。回应结束携带空输入结果时仍执行正常的回应槽释放。

采用已知代码和明确文本白名单，鉴权、配额、权限、网络、服务、设备及格式故障优先排除；未知错误仍显示所属领域说明。无活动回应的取消结果可静默；回应冲突在有界自动恢复期间静默，预算耗尽只报告一次。屏幕选择仅静默明确的用户取消或选择超时，含糊的权限拒绝不能被耗时推断成取消。主动清理和静默事件仍保留诊断，真实断线与后续故障继续走原结构化错误链。

English: known empty input is a normal outcome, with diagnostic logging and ordinary input/response cleanup rather than a failure notice. Hard faults outrank the quiet whitelist. Recoverable conflicts report only once after bounded recovery is exhausted; only explicit picker cancellation/timeout is quiet.

必须验证文字前缀不能绕过、未知错误不泄露原文、原因码优先、任务控制器缺失、切换语言即时更新、旧批次取消迟到失败被隔离、麦克风与播放初始化失败的领域快照、租约失败恢复与关闭隔离，以及任务卡片诊断投影。

旧展示代码删除须满足：仓内无生产消费者引用旧入口，主错误链路无字符串协议，相关行为测试通过；不把静态搜索无引用等同于真实供应商与设备故障已全部验证。

## 状态权威与实现定位

| 领域 | 状态权威及失败出口 |
| --- | --- |
| runtime | taskFullDuplexRuntimeStore 的 start/stop、面板状态投影及会话运行批次 |
| connection | 面板配置/组件创建、RealtimeDuplexSession 的传输握手与关闭事件 |
| input | Session.start 的 VAD、getUserMedia、采集 AudioWorklet 与语音识别事件 |
| response | 服务端 response ID、response.created/done/cancelled 与回应队列 |
| playback | 播放初始化、工作线程 cleared/drained 与解码链 |
| task | 服务端 job 状态，failureContext 保留投影前状态，控制请求失败不乐观改写任务状态 |
| history | writeHistory 的 accepted/persisted 确认及原事件队列 |
| receipt | startDuplexReceiptLease 的订阅/续租确认与停止标记 |
| screen | 屏幕流及轨道生命周期、预览播放、帧编码、图像能力拒绝与首帧检查 |

## English contract summary

The nine domain diagrams describe observed lifecycles, not a replacement controller. A versioned failure object is captured before cleanup and carries its domain, observed states, operation, reason code, diagnostics and optional run/session scope. The UI translates that object at render time and keeps diagnostics in collapsed details that users can expand. Structured codes outrank text heuristics; stale run failures cannot overwrite a newer session. Task failure context retains the server state before UI projection. Legacy string callbacks and the old formatter have been removed from existing duplex consumers; provider text remains diagnostic input and a fallback for untyped protocols.

Presentation: the initial summary contains only the localized reason, without a Reason label. State, operation, transition and raw diagnostics appear in initially collapsed details. Impact text has been removed.

Summary selection uses the confirmed outcome, domain/operation and specific cause together. Registered operations have bilingual explanations even for unknown root causes. A controlled reasonKey preserves semantic facts across UI boundaries without copying provider text into user-facing prose. Confirmed task failure differs from an ambiguous control request. Later confirmations update the summary to the observed result while retaining the original diagnostics; they do not claim that a previously ambiguous mutation succeeded.

## 转移展示：操作结果 → 后继状态

详情中的状态行保留失败前状态，转移行统一采用“操作结果 → 后继状态”。result 描述本次操作报告的结果，transitionConfirmed 区分明确观察到后继状态与未记录后继；不能再用 from == to 推断“没有转移”。省略后继时由登记的失败规则决定后继；等待确认必须有匹配回执或查询出口。缺少规则或前态记录时标记诊断缺口，不再显示通用的“后继状态尚未确认”。

例如“设备访问未获允许 → 已停止”“连接已关闭 → 已关闭”“通信发生异常 → 等待确认”，随后收到关闭事件更新为“通信发生异常 → 已关闭”。启动失败在清理前保留前态，清理后从实际 session 读取该领域的后态，避免凭计划填写后继。结果标签不等同于后台任务终态；请求超时不能解释为后台任务必然失败。

Transition details use “operation result → successor state”. An explicit confirmation flag distinguishes an observed unchanged state from a missing successor observation. Startup cleanup contributes the actual post-cleanup domain state while preserving the original failure snapshot.

## 可执行规则与回填契约

`DUPLEX_FAILURE_RULES` 为九个域的失败操作登记后继及确认事件。`awaiting_confirmation` 和订阅的 `unconfirmed` 是错误跟踪状态，不会把服务端任务的 running 等执行事实改写为其它状态。未登记的操作或缺失前态标记 `resolution=untracked` 和 trackingIssue，详情显示“诊断记录不完整”；不借等待状态掩盖开发遗漏。

每条失败具有稳定 id、revision、可选 correlation 和 resolution。后续观察只能更新对应领域与 correlation 的失败，保留原原因、前态、原文和归属。任务与调用标识分别使用 job:/call: 关联，历史按会话及 event_id 隔离；普通媒体回应按 response_id 隔离。`confirm` 仅完成历史失败记录，不会把当前另一个回应的状态改成旧回应的后继。

| 失败出口 | 明确后继及确认来源 |
| --- | --- |
| 模型 failed response.done | 该回应结束，idle |
| 语音识别失败 | 本轮识别释放后 capturing |
| socket_error | 等待 ready/closed，关闭事件完成原记录，不重复新建关闭错误 |
| 回应 provider_event / 音频解码失败 | 保留实际当前阶段；同 response_id 的完成/排空/停止事件更新原记录 |
| 本地无效工具调用 | 原调用未提交。符合下述条件时暂缓报错并允许一次参数纠正，否则按 rejected 处理 |
| 任务控制或提交结果不明确 | awaiting_confirmation；只查询状态或任务台账，不重发变更请求；后续进度、重连快照也参与确认 |
| 历史接收或落盘失败 | awaiting_confirmation；原事件重试，只有同一 event_id 的持久化确认才变为 ready |
| 订阅或续租失败 | unconfirmed；租约恢复 ready 或停止 stopped 后更新原记录 |
| 其余明确保持运行的本地错误 | 保留实际已观察阶段，不虚构断开、失败或停止 |

### 本地工具参数纠错

- 仅在服务商支持客户端发起回复（`clientRequested`）、原调用未提交且调用 ID 有效时考虑纠错。仅限当前可用的 `jiuwen_delegate`、`jiuwen_queue_manage`、`jiuwen_form_answer` 和 `jiuwen_task_answer`。旧版直接操作任务的工具不重试。
- `pending` 表示原回复仍在生成。当前输入须有原文，本轮尚未执行工具且没有等待转写的工具调用。原回复正常结束后再次核对输入、卡片和执行状态。同一回复出现两个不同的无效调用时，分别发送不可重试的拒绝回执并报告各自的错误。用户正在讲话、有排队文字或同轮其他调用已执行时不发起纠错。
- `requested` 表示已发出 `retryable: true` 的拒绝回执并请求一次纠正。仅接受关联回复使用新调用 ID 重发同一工具。新输入抢占后保留作废标记直到纠错回复结束，拒绝旧调用且不再次纠错。创建任务和队列管理只接受分别用 `task` 和 `instruction` 原样传回本轮输入。卡片须是用户作答前已打开且仍在等待的唯一原卡片，审批选择须与用户明确表达的选项一致。
- `finished` 终结本次纠错。有效调用进入正常提交流程，不显示原参数错误，执行结果仍以服务端回执为准。再次无效或纠错回复正常结束却未提交时报告参数错误，不再循环。打断、取消或新输入抢占时静默终结；传输失败按对应失败域报告。下一轮用户输入重置纠错预算。不得通过参数纠错重放执行结果未知的操作。

使用说明见[中文文档](../../../../../docs/zh/FullDuplex.md)和[英文文档](../../../../../docs/en/FullDuplex.md)。

运行时与任务控件按同一 id 原地更新，拒绝较旧 revision、不同会话/运行批次的迟到结果。关闭提示或出现更新的错误后，旧确认不得重新弹窗或覆盖新提示。控制请求异常发出独立只读查询；查询失败不等于原操作未执行，保留有明确确认入口的等待状态，重连/任务回执可继续确认。服务端永不返回确认时不伪造最终结果。

English: named failure rules distinguish deterministic successors, genuine confirmation states and diagnostic gaps. Stable failure IDs and revisions let correlated response/job/history/lease observations update the original notice in place. Confirmation never mutates the execution state of an unrelated operation. Ambiguous mutations are queried, never replayed, and missing external receipts remain genuinely pending rather than being guessed.
