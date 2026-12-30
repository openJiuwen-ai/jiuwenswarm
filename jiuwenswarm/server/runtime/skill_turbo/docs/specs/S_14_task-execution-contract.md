# S_14 — 原始任务的执行范围与完成契约

| 元信息 | 内容 |
|---|---|
| Spec ID | S_14 |
| 修订日期 | 2026-12-31 |
| 关联 | [[S_09]]、[[S_11]]、[[S_12]]、[[S_13]] |

## 范围

外层原始用户需求定义任务目标；工具 query 只描述本次调用，不能缩减目标或扩大加速范围。
宿主基于原始需求和当前技能的声明生成严格结构化契约，保存在 SkillRunLedger 所属的隔离状态中。
契约以原始需求、工作区、外层根任务和技能声明摘要关联；重试不得用改写 query 重建权限。
生成契约输入及声明摘要时，加速器的 display_name 沿用空字符串，修改展示标题不改变执行范围。
同一交付物沿用一个外层 todo；独立交付物使用不同根任务，不能复用其他根任务的发送证据。
语义解析失败时拒绝执行，禁止回退为全量加速。解析是模型边界，结构验证不等于语义准确性保证。

## 请求保存与工具绑定

外层 JiuSwarmStreamEventRail.before_invoke 仅将原始请求和 request_id 保存到主会话状态 skill_execution_request，
不初始化任务 ContextVar。路由信封仅提取 content；普通“继续”和结构化 HITL 恢复保留原需求。
实际 before_tool_call 从会话状态和 SkillRunLedger 恢复同源、同工作区契约及发送证据，交给既有
bind_skill_turbo_context 的 execution_turn 通道绑定；成功、异常和 invoke 收尾使用同一 reset 入口。
后续工具调用重新读持久状态，不能依赖上一次调用的 ContextVar 对象。
内层工具沿用同一 card/session 身份的已绑定父会话读取原请求，不能从不保存原请求的 Turbo 隔离会话恢复为空。
回执判定先读取已提交账本，再校验归属和文件版本，不能只看当前工具进入时的内存快照。

## 数据结构

- 主会话状态 skill_execution_request：source、request_id。
- SkillRunLedger 隔离 owner 的 execution_contracts：契约 source_id 对应原需求、workspace、skill、task_id、steps、completed、delivery 等已有字段。
- 同一台账 execution_receipts：以原需求摘要关联真实文件回执列表，每条保留文件指纹与 task_id；完成判定继续校验工作区、扩展名、任务及文件版本。
- ContextVar TurnExecution：仅保存当前工具调用恢复出的临时视图，不是跨任务持久状态。

## 不变量

缺少已保存请求/契约时沿用现有无契约行为。显式交接只能收窄单段与批次允许的加速范围。
finish_call 在当前工具视图为空或缺少对应 source_id 时记录 warning 并原样返回业务结果；
不依赖恢复输入中的旧契约补造上下文、完成记录或任务完成状态。
TaskExecutionRail 与 FlashTodoRail 原有展示、提醒、待办管理保持；业务完成判定不在两个 Rail 中复制。

## 执行路径全景

原始请求 → StreamEventRail 保存会话状态 → SDK 工具队列 → before_tool_call 恢复并 bind →
现有范围校验/业务调用/共用完成判定 → 台账或 todo 原有事务保存 → reset。
发送 owner 在发送前捕获原始需求、任务归属与实际文件指纹，传输确认后使用该快照记账；
发送等待期间当前任务/ContextVar 的变化不改变该次发送归属。下一工具调用从台账恢复，
不依赖前一异步任务内存。去重项保存传输确认过的快照；只有会话、原始需求、任务及文件版本
一致才复用，去重时用原快照补记账，禁止对旧路径重新取当前文件指纹伪造交付。
记账失败保留去重回执并告知已发送但记账未完成，下次同版本调用可以补记而不重发。
普通推送、企业对象存储和分布式发送均在去重标记之后独立处理回执记账异常；异常记录 warning，
不改变已确认的发送结果和去重状态，也不根据发送提示补造交付证据。asyncio.CancelledError 继续透传。

## 执行约束

- 每个必需阶段标记 standard/turbo；仅交付中间产物与仅限制加速阶段分别表达。
- 单段、显式批次、auto_next 展开后的实际列表和恢复均在业务副作用前验证。
- 默认 auto_batch 在有限范围内只组成连续获准的阶段；显式越界请求拒绝。
- 引擎覆盖 query 为原始任务，受保护 execution_contract 不能由 params、上游 facts 或文件覆盖。
- 标准准备通过真实业务交接文件验证，不伪造 Turbo producer。
- 导出阶段遇到正文问题，只能在制作阶段也获准加速时修复；否则返回标准制作的修复请求。
- 段门面通过显式 SegmentRunState.result 记录 repair_request，随既有结果通道交给任务契约接续。

## 任务进度与外层接续

batch completed 只表示所选批次结束。工具返回 task_progress 和 next_action，标准阶段接续由外层原技能执行。
Turbo 成功阶段与真实发送回执分别记录；未确认发送、发送失败、仅有磁盘文件均不能完成需要交付的任务。
参数校验失败等静态拒绝会留下没有任何 Turbo 阶段成功记录的契约；需要交付的契约在标准流程完成
覆盖全部扩展名的真实交付后即视为业务目标达成。部分成功的契约仍须满足 Turbo 阶段记录，
仅下述显式交接可替代指定余段。仅本地保存（delivery_required=false）仍按阶段记录判定。

### 已绑定文档的标准编辑交接

PPT 制作段经 FallbackContractError 显式交接时，单段结果或批次 stopped_result 携带
standard_handoff。宿主校验技能、交接起点、剩余阶段、文档绑定和初始版本后，在原契约下
保存交接。保留 steps 和 completed，剩余工作按 standard 提示并从允许加速的列表移除，
不将交接本身计作成功。交接后的保存记录带独立 ID，发送前捕获同一 ID，去重沿用原回执。
保存结果可为字典或 JSON，兼容 data 和 result 信封，外层失败不采信内部回执。
仅认可该任务的 save_pptx 成功回执，要求同一 documentId、更新的 revision、归属已确认、
交付副本已同步。发送 owner 须确认对应 deliveryPath 与 deliveryHash 的文件版本。
普通失败、旧版、跨任务、缺少保存或发送证据、有 repair_request 均不得以此路径完成。
交接期间不使用空契约放行逻辑。重启后从隔离台账恢复，仍复核发送文件指纹。
发送证据绑定实际文件版本；交付后文件改变使该证据失效。标准阶段完成不得凭模型布尔值伪造。
普通 todo_modify 与 Flash todo(action=modify) 共用 CompatibleTodoModifyTool，在更新事务中、修改条目和保存前调用 check_completion。
显式以阶段 ID 关联的 todo 仅检查该阶段已有成功记录，允许后续阶段继续；契约绑定的根任务优先按整项目标判定，不能因 ID 恰好等于阶段而绕过。
根任务和整表最后的非阶段执行项收口检查剩余工作、产物文件版本及所需发送确认；skill_complete 调用同一判定函数。
拒绝返回 TASK_INCOMPLETE 与 remaining_work，不写 todo；后续执行交给现有 Agent 与 hold/drop/nudge，不新增调度或重试机制。
被拒绝的 skill_complete 不清激活技能、不回收授权或技能使用关联。
skill_complete 的拒绝通过 skip_tool_compat.mark_skipped 标记，读取通过 was_skipped；
core 支持按调用级标记时不写共享 extra，旧 core 经同一兼容入口回落到 legacy 标记。
暂停、失败、预算结束可以报告真实未完成状态，不能被改写为成功。

## 范围拒绝后的接续

execution_scope_violation 表示本次选段不符合已保存契约，不表示整个加速能力不可用。
公开单段/批次结果保留 blocked、原错误及 task_progress；同时提供 display，将原错误、契约允许的
allowed_accelerators、task_progress 和保留模式的接续说明放入实际模型视图，避免错误归一只显示错误码。
outer_work_remaining 将契约未完成状态计入，不能因 Flash 没有普通 Rail 的 todo ContextVar 就返回 false。

Agent 按 next_action.mode 执行：standard 用原技能工具完成前置并按后段声明提供真实文件，随后回到
获准 turbo 阶段；不重复提交越界组合、不用标准工作替代明确要求加速的阶段。
无法履行既定方式时报告受阻并保留未完成；复用既有 Agent 循环，不新增重试或调度机制。

## 修改检查单

变更请求传递需覆盖 SDK 队列与 HITL 恢复；变更完成判定需同时验证普通/Flash、阶段/根任务及 skill_complete。
变更回执需跨工具与新会话对象恢复，并保留失败、改版和不同任务不互认的回归。

## 验证

覆盖无范围限制、单阶段、两阶段、不连续阶段、非法入口、query 改写、声明变化、恢复、阶段成功未发送、
发送失败/成功、文件变化、标准准备交接、导出不改正文，以及原有批次与 HITL 回归。
