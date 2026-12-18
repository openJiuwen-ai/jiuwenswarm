# S_05 — Profile 级 todo 工具变体与 common 支线

| | |
|---|---|
| Spec ID | S_05 |
| 状态 | 当前实现的真实描述（含未装配遗留的登记） |
| 修订日期 | 2026-12-17 |
| 关联模块 | `jiuwenswarm/agents/harness/code/rails/code_task_planning_rail.py`（code 侧装配 rail，~290 行）<br>`jiuwenswarm/agents/harness/code/tools/code_todo_tools.py`（四子类，115 行）<br>`jiuwenswarm/agents/harness/code/prompt/code_todo_tool_prompts.py`（CC 对齐描述与 schema，174 行）<br>`jiuwenswarm/agents/harness/flash/tools/flash_todo.py`（UnifiedTodoTool 4 合 1，222 行）<br>`jiuwenswarm/agents/harness/flash/rails/flash_todo_rail.py`（flash 侧挂载 rail，310 行）<br>`jiuwenswarm/agents/harness/flash/permissions/tool_policy_projection.py`（统一名权限投影，~95-126）<br>`jiuwenswarm/agents/harness/common/tools/todo_compat.py`（openjiuwen 兼容 shim + 持久提醒，404 行）<br>`jiuwenswarm/agents/harness/common/tools/todo_resume.py`（持久提醒 / 代际 token / 续跑词汇层，476 行）<br>`jiuwenswarm/agents/harness/common/tools/user_todo_tool.py`（用户个人待办，400 行）<br>`jiuwenswarm/agents/harness/common/tools/todo_toolkits.py`（markdown 行式工具链，**未装配遗留**，367 行） |
| 装配点 | code：`server/runtime/agent_adapter/interface_code.py` `_build_code_task_planning_rail()`（~885）+ `agents/swarm/providers/code_rails.py`（~434，swarm 编排路径）<br>flash：`server/runtime/agent_adapter/interface_flash.py` `_build_task_planning_rail()`（~994，替换 stock `TaskPlanningRail` 的 4→1 位点）<br>compat：`interface_deep.py` 模块级 `install_todo_modify_compat_patch()`（~744，import 时执行，详见 [[S_01]]）<br>user_todos：`interface_code.py` 工具构建映射 `"user_todos" → _build_user_todos_tool`（~309/~1593）+ `agents/swarm/providers/tools.py` `build_user_todos`（~565）+ `resources/config*.yaml` 三份的工具清单 |
| 消费点 | 前端 `channels/web/frontend/src/utils/toolProtocol.ts`（工具名白名单 + `todo_` 前缀兜底）、`AvatarPermEditor.tsx`（权限编辑器列五个历史名）、subagent 展示层（`includes('todo')` 宽匹配） |

## 1. 范围与边界

本 spec 管 **"同一任务规划域在不同 profile 下的工具形态分叉，以及 common 侧三条与主线并存的支线"**：

- **code profile**：openjiuwen stock todo 工具的子类化。CC（Claude Code）对齐在工具描述和 schema 层完成，工具执行行为继承 Core。`CodeTaskPlanningRail` 提供 task_reminder 附件，单代理 Code 还提供问答跳过后的收尾保护。
- **flash profile**：4 合 1 统一工具 `todo(action=...)` + 独立挂载 rail——形态从"四个工具"收敛为"一个工具四动作"，且有意绕开外层 task-loop 的 `todo_` 前缀钩子
- **common 支线一（compat）**：`todo_compat.py` + `todo_resume.py`——openjiuwen 工具的 monkeypatch 兼容层与持久提醒词汇层（装配时序在 [[S_01]]，本 spec 管持久提醒语义与代际 token 分工）
- **common 支线二（user_todos）**：用户个人待办——与 agent 内部任务规划**域界分离**的独立存储树
- **common 支线三（todo_toolkits）**：markdown 行式工具链——**未装配遗留**，生产零消费（R1 登记）

**不管**（指向其它 spec / 域）：

- todo.json 存储布局、openjiuwen stock 四工具、`TodoLockManager`、monkeypatch 的双命名空间换类细节 → [[S_01]]
- TaskExecutionRail 的执行地图绑定、`filter_todos_for_execution` 的消费侧编排 → [[S_02]]
- todo 收口与关单判定 → [[S_03]]
- deepresearch 的 todo 落盘变体 → [[S_06]]
- flash 的统一 memory / 统一 read 等其它 4→1 / N→1 收敛工具 → flash 工具面（非任务规划域）

## 2. 核心不变量

### 2.1 code profile（CC 对齐层）

**N1 子类只换 card，不改行为**
四个 CodeTodo 子类先执行各自直接父类初始化，再以 CODE_TODO_TOOL_PROMPTS 替换 card；执行行为继承普通 Core 工具，不绕过父类策略/只读属性。Code 英文卡片及原有 CC 任务粒度、避免 todo-only 轮次和 verification 约定保留，不引入 Flash 的创建/初始化规则。

**N2 tool_id 键控与幂等注册键**
`tool_id = f"{prefix}_{agent_id}"`（agent_id 有则用、无则回退 uuid）。同一进程内多个 code agent 各自的 todo 工具互不冲突；native rebuild 时 `init()` 先按 `isinstance` 扫 `ability_manager` 已注册实例，只补缺失的四个（已注册的复用原实例），不重复注册、不泄漏裸 id。注册统一走 `add_ability`（限定为 `{name}_{owner_id}`，`teardown_tools` 轮末回收）。

**N3 progress_repeat 强制关闭，空转提醒改走附件**
`CodeTaskPlanningRail(TaskPlanningRail)` 构造时硬编码 `enable_progress_repeat=False`——父类的静态进度复读关闭；"模型多轮没碰 todo"的提醒改由 **task_reminder 附件**承担，不受 `react.task_planning` / `TODO_PROGRESS_REPEAT` 配置门控。父类的 advance（计划推进）schedule + inject 仍保留。

**N4 task_reminder 双阈值注入**
`turns_since_management ≥ 10` **且** `turns_since_reminder ≥ 10` 才注入附件（`section="task_reminder"`，`kind=TODO_REMINDER`，`priority=60`，`source="jiuwenswarm.code_task_planning.task_reminder"`）；任一 `todo_` 前缀工具调用即清零 management 计数并清除附件。跟踪会话数上限 1000（LRU 式列表裁剪）。code 模式**不用**父类的静态 todo system section——提示面只保留这一个动态附件。

**N5 todo 工具调用识别用前缀**
`_is_todo_tool_call` 以 `tool_name.startswith("todo_")` 判定——code 侧保持四工具名不变（与 flash 统一名形成对照，见 N7）。恢复轮的内部催办不进入待办同步或管理计数。

**N21 单代理 Code 问答跳过后可续跑一次**
Code adapter 的 `StructuredAskUserRail` 在消费真实问答的 `skipped` 答复后，把续跑标记写入本次请求的 `RunContext.extra`。普通工具结果提示按会话语言生成，指引模型按当前模式和权限继续，JSON 结果维持原有结构。恢复轮的 `CodeTaskPlanningRail` 读取同会话已持久化的 `in_progress` 待办，并应用既有代际及持久提醒过滤。模型只有正文、仍有迭代预算且 `todo_modify` 对模型可见时，按 [[S_03]] 暂存正文并补一次内部催办。`[TODO_CLOSE_REQUIRED]` 沿用英文，作为仅返回给模型的内部提示。

催办按本次注册的调用 ID 和工具名匹配。有权限轨时，由权限钩子返回提示并跳过工具体。无权限轨时，由 Code 工具回调返回同一条提示并跳过工具体。工具结束回调使该登记失效。本轮的一次性预算随内层 ReAct 的 `AgentCallbackContext.extra` 释放。

计划模式按 [[S_04]] 继续规划，跳过问答本身不触发待办催办。已作答、计划审批、等待交互、强制收尾和团队 Code 装配不进入该路径。截断响应和已有真实工具调用的响应按既有规则处理。

### 2.2 flash profile（统一工具层）

**N6 UnifiedTodoTool 必须是 Tool 子类**
不能做成 LocalFunction：`invoke` 需要接收 `session` kwarg 并透传给四个引擎（todo.json 按 session 键控）；LocalFunction 没有 session 通道，会静默写错 / 读错 session 的文件。模块 docstring 登记了这条硬约束。

create 的 todos 项要求非空 content，id 可选：模型提供时保留，省略时沿用 Core 生成 ID 的兼容行为。容器键与 modify 的 update/append 统一为 `todos`（Core 装饰器入口在校验前搬运历史 `tasks` 键，双键同传拒绝；flash/code 分发层另按已安装 Core 的契约选择边界键名，兼容键统一未落地的部署窗口）。工具卡保持 simple schema（禁用 `if/then/else/oneOf/allOf`，见 `test_todo_schema_compatibility`），单容器键无法在卡片层按动作区分必填，故条目形态由分发层校验：create 项缺 content、update/append 项缺 id 均在转发前返回结构化错误。推荐稳定 ID 的提示不应升级为拒绝旧调用的必填约束；后续增量修改仍使用实际持久化的 ID。

**N7 统一名 `todo` 与 `todo_` 前缀钩子的共生约束**
`_UNIFIED_TODO_NAME = "todo"`（不带前缀）。外层 task-loop 钩子（TaskExecutionRail 系）按 `todo_` 前缀识别 todo 调用，统一名**有意绕过**这些钩子；同时 flash 前端的 todo 刷新链路工具名常量已包含 `todo`（docstring 登记）。改动统一名或拆回四工具，必须同步核对这些前缀判定与前端常量，否则外层钩子会静默漏判 / 误判。前端 `toolProtocol.ts` 的内联协议清洗白名单列五个**历史名**（todo_create/complete/insert/remove/list）+ `todo_` 前缀兜底（review 意见：新增 `todo_*` 工具无需同步白名单）。

**N8 FlashTodoRail 独立继承，不继承 TaskPlanningRail**
创建引擎显式开启 require_explicit_plan_action，并绑定会话 lifecycle guard。FlashAdapter 的宿主修改获取同一 engines["modify"]，不得另建无 guard 引擎；统一入口仅转发原字段，结果内部属性不进入工具返回 JSON，事件版本元信息按接入策略输出。

430正文由Flash本仓中英文常量提供，运行时与离线注册表共用，明确活动计划继续/追加使用todo(action=modify)，显式替换使用plan_action=new/rebuild；不再从SDK正文做工具名或整句替换。正文迁移不撤销创建保护，也不改变取消回执和版本事件配对。

拒答后的取消更新优先使用修改引擎返回的提交快照，不重新读取另一并发提交。默认 legacy 保持原字段与展示；显式 versioned 时连同该快照的 todo_meta 发送，无法确认快照时不发送无版本替代包。提交结果标记 unknown 的异常不得转换成“校验拒绝、未提交”提示。

深适配器将 `todo.updated` 的 OutputSchema 转为出站事件时，保留生产方已提供的可选 todo_meta；转换器不重新读取快照或生成版本，legacy 输入不增加该字段。

直接继承 `DeepAgentRail`（priority=90，替换旧的 `ConcurrentSafeTaskPlanningRail`）：**不做 TaskPlan 同步、不实现 after_task_iteration**——TaskPlan 同步与推进提醒在 flash 有意丢弃；但 **close nudge（[[S_03]] 机制）已接入**：构造 `TodoCloseGate(_UNIFIED_TODO_NAME)`（@60），before_invoke 重置 gate → before_model_call `_close_gate.arm` → after_model_call `_close_gate.attach`（文本收尾被替换为一次内部 todo 调用）→ before_tool_call 拦截 nudge 工具调用并注入消息 → after_tool_call 加载 in_progress 条目。挂载面 = init 建引擎并注册统一工具、before/after_model_call 提示注入与 nudge 装挂、before/after_tool_call nudge 拦截与加载、uninit 反注册。任务段事件（task.start / task.complete / task.update）已接入，见 N23；仍未启用的是 TaskPlan 同步与推进提醒。

**N9 四引擎共享一把锁，引擎永不单独注册**
init 建四个 openjiuwen 引擎实例（create/list/get/modify，共享**单个** `TodoLockManager`），仅 `UnifiedTodoTool` 进 `ability_manager`。modify 引擎实例化的实为 `CompatibleTodoModifyTool`（N13 的 monkeypatch 换类后的产物）——容忍 deleted/canceled 状态变体。

**N10 注册只走 add_ability（原子重绑）**
统一卡是 stateful（`card.stateless` 默认 False），`add_ability` 内部以 `refresh=True` 在 resource_mgr 原子重绑（后注册者胜）。**禁止**先 `get_tool` 再 `add_tool` 的检查后写入——那对进程全局注册表是非原子的，并发建同名 agent 时会竞出 "already exist"。

**N11 权限投影三段式：统一名 → 引擎名 → 历史 fallback 名**
权限面 `project_operations("todo", args)`：先校验 `action ∈ {create, list, get, modify}`（非法 raise），产出引擎名操作 `todo_{action}`；modify 再校验 `modify_action ∈ {update, append, delete, cancel, insert_before, insert_after}` 并产出 `todo_modify`，同时**追加历史 fallback 名**——append/insert_* → `todo_insert`，delete/cancel → `todo_remove`，update 且含 completed 条目 → `todo_complete`。旧权限配置（`config.yaml` 三份、前端 `AvatarPermEditor` 五历史名）与新统一名都能匹配。

**N12 参数错误以结构化失败返回**
统一 todo 工具与权限投影共用 action、modify_action 和 update/append 的数组校验。工具本体返回带纠正提示的 `ToolOutput(success=False)`。权限投影捕获该校验抛出的 `TodoArgumentError` 后停止本次调用，以现有工具结果字段返回 `status=error`、`success=false` 和具体参数错误。展示文本使用 `[ERROR]:` 前缀，使工具卡可识别失败，且保留后面的 `[INVALID_ARGUMENT]` 和字段提示。外层明确 DENY 时保留权限拒绝。已知参数错误不生成审批，修正后作为新调用检查外层及子操作权限。FlashTodoRail 忽略明确失败结果，不为它登记待办推进或收尾。

modify 的 update/append 必须提供 `todos` 数组，单项修改也使用数组；顶层 id/status 不替代它。工具描述和 schema 的条目属性说明该形状，运行时缺数组时返回正确示例，不调用引擎。仅对“多个进行中任务”校验错误，补充可读取的当前进行中 ID 和未提交说明；不自动改状态，其他引擎异常沿原路径传播。字段及权限投影规则保持既有约定。

**N22 步骤声明守卫：检测后落实模型声明的切换，失败退回提醒**
工具调用不带任务号，`FlashTodoRail` 判断「模型在做哪一项」的依据是模型按技能执行规范规则 1 输出的 `[当前步骤: <序号> <步骤名称>]`（序号 = todo 列表位置；没有 todo 列表时沿用 `[当前步骤: <步骤名称>]`；括号 `[]` 与 `【】` 均可识别）。`after_model_call` 解析声明序号（模型看到的 `todo(action=list)` 不含已结束项，它数出的序号可能与完整列表错位：步骤名称完整对应（文字相互包含）另一项时按名称定位，仅有一段连续相同不算（名称被改写、只与另一项局部同名时保留序号）；名称同时完整对应多项、序号对应的项也对不上时不自动处理，改为提醒重新声明；其余情况仍按序号——模型经常改写步骤名称，名称对不上不构成否定。不一致提醒的去重与注入前复核都按解析后的任务位置，不按原始序号），与 todo.json 快照里的进行中项比对（本 invoke 还没碰过 todo 时经 list 引擎懒加载一次，失败即忽略）：声明项不是进行中项 → 挂起纠偏文案；下一轮 `before_model_call` 先按最新快照复核（上一轮工具调用已改对则丢弃），仍不一致才追加到 430 todo 段末尾——430 段每轮由本 rail 重渲染，提醒随轮次出现和消失，不另建段名。同一（进行中项, 序号）对每 invoke 只登记一次、最多连续注入 3 轮（构造参数 `step_warning_rounds`）。

**兜底**：进行中项连续 12 次（`stale_work_tool_threshold`）非 todo 工具调用没有 todo 更新、且最近的带序号声明没有对应到它时，注入一次陈旧核对文案，并写明「仍在执行则无需改动状态」——防止模型为了让提醒消失而提前标 completed。「最近一次声明一致」只对那次声明对应的任务有效：本轮没有步骤声明、或进行中的任务换了，该判定即失效（否则旧的「一致」会一直挡住陈旧兜底）；判定一致时陈旧计数从零开始。陈旧提醒只针对最新快照里进行中的普通任务（排除持久提醒项，续跑会话以懒加载到的快照为准）；`_open_todos` 仍只记录经 todo 回执确认的进行中项，拒答时取消的仍是这一批，不因续跑懒加载而扩大；收尾催办与「本轮仍未完成的待办」后缀依据的未完成清单（`_unfinished_todos`）在懒加载后按读到的同一份快照刷新（`_refresh_unfinished`）——续跑请求在 `before_invoke` 里就加载任务，即使首轮直接用文字收尾、本轮没碰过 todo 工具，未完成项同样会被催办；新问题不读取上一轮的任务列表，不会被旧任务催办（续跑的判定见 N23）。

**自动纠正优先于提醒**：声明项为 pending 且不是进行中项时，守卫先经修改引擎（`engines["modify"].invoke({"action": "update", …})`，与拒答取消同一入口）在同一次 update 里把原进行中项退回 pending、声明项置 in_progress——这是对模型已声明切换的落实，不是按顺序推进。「开始另一项」不等于「上一项已完成」：退回待办保留它的未完成状态，是否完成仍由模型明确操作，收尾时它仍按未完成任务催办；随后复用 `_apply_rows` 刷新跟踪状态并按 N23 映射任务段事件（先 complete 后 start，再发快照），并用同一份已提交快照补发 `todo.updated`（不经工具调用流程的写入不会触发流式 rail 的 todo.updated，部分前端渠道的任务列表只认它），后续正文归进声明项的任务卡，不再注入不一致提醒。有任务让位时，下一轮 430 段末尾改为提醒一次（`advance` 文案，不占不一致提醒的轮次预算）：上一项已退回待办，确已完成请在下一次 todo(action=modify) 里标为 completed，未完成则保持待办；注入前按最新任务卡复核，上一项已不是待办（模型已标完成或取消）时不再注入。修改引擎缺失、调用异常、回执没有已提交快照或 todo 被禁用时退回「只提醒」。已 completed / cancelled 的声明项、持久提醒项与序号越界不自动处理（提醒置为进行中会被修改引擎清掉保护标记，声明指向提醒时改为提醒模型改回执行步骤）。切换当轮的正文在检测之前已经输出，会留在上一项的任务段里（每次切换至多一轮）。

提醒注入侧：todo 禁用、waiting/stopped 或 430 段缺失时不注入。文案按 builder 语言出中英两版，引用任务只用 `content`，不暴露英文 id。以数字开头且带空白的步骤名（如「5 页大纲」）无法与序号区分，依赖轮次预算与注入前复核收敛；自动纠正同样受此歧义影响，由「声明项必须仍是 pending」限制一次误判的范围。一致性判定与自动改写都只看普通任务：持久提醒项不算进行中项、不会被标完成；续跑懒加载的行保留 `meta_data`，保证该判定在续跑会话里同样生效。

**N23 任务段事件：todo 状态 → task.start / task.complete / task.update，只发事件不改状态**

Flash 调用 `skill_acceleration_exec` 前按既有续跑规则加载待办，将是否存在未完成的普通待办（`pending` 或 `in_progress`）写入 `ctx.extra[SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY]`。StreamEventRail 将该值传给 Turbo。有未完成待办时隐藏内部阶段，否则允许展示。判断以本次工具调用开始时的状态为准，持久提醒不参与（[[B_27]]）。

relay-claw 把正文归进任务卡要两个条件同时成立：`task.start` 打开任务段（前端任务栈），且 `task.update` 快照里有进行中项（快照里没有进行中项时它会剥掉正文上的任务上下文）。`FlashTodoRail.after_tool_call` 在统一 todo 工具 create / modify 成功后，按前后两份快照映射转换，分两趟遍历、与各项在列表里的先后无关：第一趟只处理已结束项——发 `task.complete`（completed → `succeeded`，cancelled 与被删除 → `skipped`；待办直接结束的先补 `task.start`，对齐 [[S_02]] 铁律 4；已开始的项退回待办（in_progress → pending，如自动切换时让位）时关闭其任务段，状态记为 `skipped`、不记作完成）；第二趟才为新进行中项发 `task.start`；最后发全量 `task.update`（排除持久提醒项；`task_index` 从 0 起，与 deep 一致；`tasks[].task_id` 带 `todo:` 前缀而 deep 为裸 id，relay-claw 的 `canonicalRelayClawTaskId` 对两种写法归一后相同）。

start 的时机：create 轮工具自动置进行中的首项，以及本 invoke 首份快照里已在进行中的项（续跑会话），都不立即发 start，而由首个非 todo 工作工具调用后的懒启动补发（`_lazy_start_open_tasks`；create 与首个工作工具同批调用而工作工具先结束时，create 回调拿到快照后立即补发，不必等下一个工作工具；列表未加载时经 list 引擎读一次。懒加载只在续跑类请求里进行：`before_invoke` 按 `ctx.inputs.query` 判定（`_is_resume_turn`），交互应答（卡片作答、权限确认后的恢复）或用户原文命中 `is_resume_user_query`（「继续」「接着做」等短语）才算续跑。flash 模式的请求不切换 todo 代际（prepare hook 只对 agent / agent.plan 生效），上一轮留下的任务会留在磁盘上；新问题不读取它们，旧任务不重开任务段、不进入未完成清单，也不参与步骤声明比对，模型在本轮调用 todo 工具后照常按回执处理。打字确认（如「可以，开始生成吧」）不算续跑，任务卡要等模型更新状态时才重新亮起。本请求尚未发过任务快照时，把读到的快照以 `task.update` 同步给前端——不论列表是这里加载的还是被步骤声明检查提前加载的，因为正文归属还要求快照里有进行中项；todo 回执、自动切换或这里任一处发过之后不再重复）——否则「只建待办 + 回复用户」的正文会被吞进任务段。只有 modify 快照里「从未进行中变为进行中」的项才在 todo 回调点立即发。

计数与失败：已打开 / 已关闭集合按请求重置（前端任务栈按流）；同一项同一段内 start 至多一次，已收口的项在后续快照里仍是已结束状态时不重复发 complete，已完成项被改回进行中时重新打开任务段并重新计时；本 invoke 开始前就已结束的项不重放 complete。发射走 `_write_control`（失败仅 debug 日志，fail-open）；失败的 todo 调用不发事件。拒答路径：有经 todo 回执确认的进行中项时，仍是取消后收口；没有时（续跑会话的任务段只由懒启动打开）只对已打开且未收口的任务段补发 `task.complete`（`skipped`），不改任务状态，停止提示才落在回答气泡。守卫 N22 只改提示词，与本条互不影响。

### 2.3 common 支线一：兼容 shim 与持久提醒（todo_compat + todo_resume）

**N13 monkeypatch 幂等 + 时序红线**
`install_todo_modify_compat_patch()` 以模块级标志防重入；在 `interface_deep.py` **模块 import 时**执行，必须早于任何 `TodoModifyTool` 实例化（flash 的 modify 引擎因此天然拿到兼容类）。装配时序与双命名空间换类细节归 [[S_01]]；本条在 S_05 的意义是：flash 统一工具的 modify 通道 = 兼容类的入口。

**N14 持久提醒双视图**
`filter_todos_for_execution`（执行地图视图，TaskExecutionRail 绑定用）**排除** persistent 标记条目；`filter_todos_for_display`（list/read 视图）**保留**（persistent 无条件保留，非 persistent 按代际 token 过滤）。"记一条待办"永远不进执行地图，但 todo_list 可见。快照面（`snapshot_includes_persistent_todos`）：list/get 恒展示；create 仅当产物含 persistent 条目；modify 仅当目标 id 命中 persistent——技能计划自身的快照留在执行地图上。

**N15 删除意图判定：动词 + 名词共现**
持久提醒仅当用户**点名删除**或**清全部**时才移除。`user_query_drops_reminder` 要求删除动词（删/去掉/不要了/移除/清空/退掉/划掉…）与「待办/提醒」名词**共现**，或命中显式短语（取消待办/不要这条提醒…）；**「取消」单独出现判为放弃执行计划，不带走提醒**。`user_query_drops_all_reminders` 在此之上再要求清全标记（都删/全删/所有待办/待办都…）——单独的「都」太宽。

**N16 代际重打**
`CompatibleTodoModifyTool._update_todos` 更新条目时**重打 generation_token**——被修改的旧代条目重新归入当代，续跑轮可见（否则修改动作本身会把条目"改丢"）。

**N17 词汇层纯度与代际 token 分工**
`todo_resume.py` 是纯词汇层：无 I/O、无 adapter/session 生命周期依赖。代际 token 的**生产者**是 agent_adapter 的 prepare hook（新一轮非续跑用户消息 → `bump_todo_generation_token`）；**消费者**是 TaskExecutionRail / StreamEventRail 的广播层与 openjiuwen todo 工具（打标 / 过滤）。`TODO_RESUME_SNAPSHOT_PENDING_KEY` 是 prepare 侧的快照暂存键。该体系取代旧的 stale ids / pre-invoke ids / skip 标志多层逐 id 比对。

### 2.4 common 支线二：用户个人待办（user_todo_tool）

**N18 stateless 模块单例 + per-channel ContextVar**
`user_todos` 以 `@tool(stateless=True)` 装饰为模块单例——**所有注册方必须共享同一实例**（多次注册会造出 ContextVar 视图不一致的副本）；channel 隔离靠请求级 ContextVar（`channel_id` / `created_by`），`_sanitize_channel_id` 防路径穿越（channel_id 直接拼进文件路径）。adapter 构建时 `set_global_workspace_dir` + `set_global_channel_id`，请求处理时再 set ContextVar。

**N19 独立存储树**
`{workspace}/memory/user_todos/{channel_id}.md`（YAML frontmatter + markdown 正文），与任务规划域的 `{workspace}/todo/{session_id}/todo.json` 是**两棵不相交的存储树**——字段语义也不同：TodoItem dataclass 带 `priority` / `due_at` / `remind_at` / `created_by`，六动作 list/get/create/update/delete/search。

**N20 域界声明**
`user_todos` 是**用户个人待办**（人记给自己的提醒），工具描述明示"勿用于 agent 内部任务规划（内部用 todo_create/todo_insert）"。域界靠 prompt 声明 + 字段语义 + 存储树三重隔离，无强制闸。

### 2.5 遗留登记

**R1 todo_toolkits.py 未装配，生产零消费**
`TodoToolkit`（markdown 行式五工具 todo_create/todo_complete/todo_insert/todo_remove/todo_list，`todo.md` 存 `get_agent_sessions_dir()/{session_id}/`，按 session 的文件锁 `_session_locks` ClassVar + `_meta_lock`，行格式 `- [ ] 1. task | status [| result]`）在全仓**无任何 import / 实例化**：仅 `avatar_rail.py` 提示词文本顺带提及工具名（非代码消费）+ 文件自身 docstring 声称 "registered in the openJiuwen Runner via TodoToolkit.get_tools()"——**该装配路径已不成立**。处置决策见修改检查单第 6 条。

## 3. 接口契约

| 公开面 | 定义位置 | 消费方 |
|---|---|---|
| `CodeTaskPlanningRail` | `code/rails/code_task_planning_rail.py` | `interface_code._build_code_task_planning_rail` / `swarm/providers/code_rails.py` |
| `CodeTodoCreateTool` 等四子类 | `code/tools/code_todo_tools.py` | 仅 `CodeTaskPlanningRail.init` |
| `CODE_TODO_TOOL_PROMPTS` + `get_code_todo_*_input_params()` ×3 | `code/prompt/code_todo_tool_prompts.py` | 四子类 `__init__` |
| `UnifiedTodoTool(engines, language, agent_id)` | `flash/tools/flash_todo.py` | `FlashTodoRail.init` |
| `FlashTodoRail` | `flash/rails/flash_todo_rail.py` | `interface_flash._build_task_planning_rail` |
| `project_operations("todo", args)` | `flash/permissions/tool_policy_projection.py` | flash 权限面 |
| `install_todo_modify_compat_patch()` | `common/tools/todo_compat.py` | `interface_deep` 模块级（[[S_01]]） |
| `is_persistent_todo` / `mark_persistent_todo` / `clear_persistent_todo` | `common/tools/todo_resume.py` | todo_compat / TaskExecutionRail / 广播层 |
| `filter_todos_for_execution` / `filter_todos_for_display` | `common/tools/todo_resume.py` | TaskExecutionRail（[[S_02]]）/ StreamEventRail |
| `is_backlog_todo_query` / `user_query_drops_reminder` / `user_query_drops_all_reminders` | `common/tools/todo_resume.py` | agent_adapter prepare hooks / todo_compat |
| `bump_todo_generation_token` / `get_todo_generation_token` | `common/tools/todo_resume.py` | prepare hook（生产）/ 广播层（消费） |
| `remember_turn_user_query` / `read_turn_user_query` | `common/tools/todo_resume.py` | prepare hook（写）/ todo_compat（读） |
| `has_active_todo_items` / `is_resume_user_query` / `format_todo_snapshot_lines` / `build_interrupt_resume_*` / `todo_create_blocked_message` / `todo_create_read_failed_message` | `common/tools/todo_resume.py` | 中断续跑与 todo_create 守门文案（中断交互域消费） |
| `user_todos` 工具 + `get_decorated_tools()` + `set_global_workspace_dir` / `set_global_channel_id` / `set_created_by` | `common/tools/user_todo_tool.py` | `interface_code._build_user_todos_tool` / `swarm build_user_todos` |
| `TodoToolkit` / `get_tools()`（**未装配**） | `common/tools/todo_toolkits.py` | 无生产消费（R1） |

## 4. 数据结构

- **code**：无新结构——复用 openjiuwen `TodoItem` / `TodoStatus`；prompt 层 `_CODE_TODO_ITEM_PROPERTIES_EN` 定义五字段（id / content / activeForm / description / status）
- **flash**：统一工具参数 = `action` + 引擎原生参数（modify 再带 `modify_action` 六种：update / delete / cancel / append / insert_before / insert_after）；`_UNIFIED_TODO_ACTIONS = ("create", "list", "get", "modify")`
- **todo_toolkits（未装配）**：`TaskStatus`（WAITING / RUNNING / COMPLETED / CANCELLED）、`TodoTask(idx, tasks, status, result)`、行格式 `- [ ] 1. task | status [| result]`、`TODO_FILENAME="todo.md"`
- **todo_resume**：`PERSISTENT_TODO_META_KEY="persistent"`（挂在条目 `meta_data` 内）、`TURN_USER_QUERY_KEY="todo_turn_user_query"`、`TODO_RESUME_SNAPSHOT_PENDING_KEY`、代际 token（uuid str，存 session state，键来自 openjiuwen `TODO_GENERATION_TOKEN_SESSION_KEY`）
- **user_todo_tool**：`TodoItem` dataclass（id / title / status / priority / due_at / remind_at / created_at / updated_at / created_by / description）+ YAML frontmatter markdown

## 5. 执行路径全景

**P1 code 装配与提醒循环**
`interface_code._build_code_task_planning_rail()` 或 swarm `code_rails` → `CodeTaskPlanningRail()`（构造即关 progress_repeat）→ `init(agent)`：幂等扫描 + 补注册四子类 → 每轮 `before_model_call`：双阈值判定 → 命中则 `_load_fresh_todos` + `add_section` 注入 task_reminder 附件 → `after_tool_call`：`todo_` 前缀命中即清零计数 + 清附件 → `after_invoke`：finally 清 session 态。

**P2 flash 装配**
`interface_flash._build_task_planning_rail(config)`（兼容带参与不带参两种调用）→ `FlashTodoRail()` → `init(agent)`：取 workspace TODO 节点 + `shared_lock = TodoLockManager()` + 四引擎 + `UnifiedTodoTool` → `add_ability` 原子注册 → `before_model_call`：直接读取 Flash 目标正文（`_TODO_DISCIPLINE_*` + `NO_MODEL_SELECTION_PROMPT`）注入。撤段行为（`todo` 被 `react.disabled_tools` 禁用时移除 430）依赖 `interface_flash` 的 `disabled_tools` 接线（冷启动传参 + 热更新重灌），**当前待批次 C1 接线落地**。

**P3 flash 统一调用**
模型发 `todo(action=..., ...)` → `invoke` 透传 session → 按 action 分发引擎 → modify 再按 modify_action 分发 → 结构化 ToolOutput 整包返回（无增量流式）→ 权限面 `project_operations` 展开引擎名 + 历史 fallback 名。

**P4 compat patch 与 flash 的接合**
`interface_deep` import → `install_todo_modify_compat_patch()`（幂等）→ openjiuwen 命名空间 `TodoModifyTool = CompatibleTodoModifyTool` → flash 的 modify 引擎实例化时即兼容类（deleted/canceled 容忍）。细节归 [[S_01]]。

**P5 持久提醒生命周期**
用户说「记一条待办」→ prepare hook `remember_turn_user_query` 存轮次 query → `TodoCreateTool.invoke`（被 patch）读 turn query → `is_backlog_todo_query`：命中 backlog 标记（添加待办/记个待办/提醒我…）且**无** execute-now 标记（现在就做/马上做/开始执行…）→ `persist_backlog_create`：状态改 pending + `mark_persistent_todo` + 去 execute-now 提示 → 后续轮：prepare hook bump token，旧代条目被代际过滤，但 `filter_todos_for_display` 保留 persistent / `filter_todos_for_execution` 排除 → 新计划 `todo_create` 整文件替换时 `restore_persistent_reminders` 回填活跃提醒 / `todo_list` 的 `merge_persistent_list_items` 合并被 generation 过滤掉的提醒 → 用户点名删除或清全部（N15 判定）→ `_delete_todos` / `_cancel_todos` 解除豁免。

**P6 user_todos 流**
adapter 构建时 `set_global_workspace_dir` + `set_global_channel_id`（cron 上下文）→ 请求级 ContextVar set → 模型调 `user_todos`（六动作）→ YAML frontmatter markdown 读写 → 返回 dict。ImportError 时工具整体 skip（不阻断 agent）。

**P7 todo_toolkits（未装配，登记 only）**
`TodoToolkit(session_id).get_tools()` → 五个 LocalFunction → `todo.md` 行式读写（session 文件锁）。生产不可达（R1）。

## 6. 异常分支

- **E1** Flash todo 的已知参数错误 → 执行前结构化拒绝或工具本体 `ToolOutput(success=False)`（N12）。未识别的投影异常沿用权限失败处理。
- **E2** `FlashTodoRail.init` 缺 ability_manager / workspace / sys_operation → warning + return（rail 空转，不炸 agent）；注册统一工具失败 → warning，engines 已建但不暴露
- **E3** `CodeTaskPlanningRail.init` add_ability 异常 → warning，已注册工具保留
- **E4** `user_todos` 模块不可导入 → info + 返回 None（工具缺失不阻断）
- **E5** `todo_create` 读计划失败 → `TODO_CREATE_READ_FAILED` 文案（指引 todo_list / 重试，勿覆盖）
- **E6** `todo_create` 遇活跃计划（pending/in_progress）→ `TODO_CREATE_BLOCKED` 文案（指引 todo_list + todo_modify 续跑；仅用户明确要求重来时 force=true）
- **E7** `is_resume_user_query`：query 为空或长度 > 32 直接 False——续跑启发式只认短消息；显式 replan 短语（从头开始）不匹配

## 7. 边界 case 清单（测试锚点）

| 主题 | 锚点 |
|---|---|
| code prompts schema 与描述 | `tests/unit_tests/agents/harness/code/test_code_todo_tool_prompts.py` |
| 统一卡 get 动作 / 缺 id / 未知 action | `tests/unit_tests/agentserver/test_flash_adapter_tool_face.py`（`test_unified_todo_card_exposes_get_action` / `test_unified_todo_get_forwards_id` / `test_unified_todo_get_requires_id` / `test_unified_todo_unsupported_action_returns_error`；eager_tools 合并含 `todo` 见 ~465/~485） |
| 统一工具权限生命周期 | `tests/unit_tests/agentserver/test_flash_permission_lifecycle.py`（~389-402：UnifiedTodoTool + `permission_adapter({"todo": "allow", "todo_create": "allow"})`） |
| todo 投影历史 fallback 名 | `tests/unit_tests/agentserver/test_flash_permission_actions.py`（~369-375：modify + todo_insert / todo_remove / todo_complete） |
| 持久提醒全链路 | `tests/unit_tests/agentserver/rails/test_persistent_todo.py` |
| 代际 token 过滤（跨 [[S_01]]/[[S_02]]） | `tests/unit_tests/agentserver/rails/test_todo_updated_stale_filter.py`、`test_stale_todo_skip_flag_on_runtime_session.py` |
| Code 单代理跳过问答后继续执行 | `tests/unit_tests/agents/harness/code/test_code_ask_user_resume.py` |
| 步骤声明守卫（解析 / 不一致 / 陈旧 / 预算 / 禁用 / 懒加载） | `tests/unit_tests/agentserver/test_flash_todo_step_guard.py`；规则 1 声明格式见 `tests/unit_tests/agentserver/test_flash_skill_protocol_rail.py`（`test_rule1_declares_indexed_format_with_no_todo_fallback` / `test_flash_execution_rules_keep_indexed_declaration`） |
| 任务段事件（create 懒启动 / modify 先关后开 / 待办直接完成 / 取消与删除收口 / 首份快照不重放 / 按请求重置 / 失败调用不发） | `tests/unit_tests/agentserver/test_flash_todo_task_segments.py`；拒答路径的 `task.complete` 收口、续跑懒加载后的收尾催办、新问题不重开旧任务见 `tests/unit_tests/agentserver/test_flash_todo_close_nudge.py` |
| 前端内联协议清洗白名单 | `channels/web/frontend/src/utils/toolProtocol.ts`（五历史名 + `todo_` 前缀兜底） |

## 8. 修改检查单

1. **改 code todo 描述 / schema** → 只动 `code_todo_tool_prompts.py`（四子类与 rail 不动，N1）；跑 `test_code_todo_tool_prompts.py`
2. **改 flash 统一工具名 / 参数** → 同步：外层 task-loop 的 `todo_` 前缀钩子判定、前端工具名常量（`toolProtocol.ts` 白名单与前缀、`AvatarPermEditor` 五名、todo 刷新链路常量）、`tool_policy_projection` 的 action 白名单——任何一处漏改都是静默行为分叉（N7/N11）
3. **flash 新增第五动作** → `engines` dict + `UnifiedTodoTool` 分发 + `_UNIFIED_TODO_ACTIONS` + 权限投影白名单 + 测试
4. **动 persistent 标记语义** → 同步 `todo_resume` 三判定函数 + `todo_compat` 豁免逻辑 + 双视图过滤 + `test_persistent_todo.py`
5. **monkeypatch 时序红线** → `install_todo_modify_compat_patch` 必须保持 `interface_deep` 模块级调用；任何在 patch 前实例化 `TodoModifyTool` 的代码都会拿到未打补丁的类（N13）
6. **todo_toolkits 处置决策**（R1）→ 确认零消费后整文件删除（连带核对 `avatar_rail.py` 提示词文本的工具名提及），或补装配 + 补测试——当前状态名实不符，是最大的理解陷阱
7. **user_todos 新增动作** → `UserTodosParams` + `_handle_user_todos` 分发 + 工具描述同步（域界声明勿删，N20）
8. **调 code 提醒阈值** → 三个构造参数（`task_reminder_turns_since_management` / `task_reminder_turns_between_reminders` / `max_tracked_task_reminder_sessions`）有默认值，改默认需评估附件注入频率对上下文占用的影响
9. **改规则 1 声明格式或守卫判定** → 同步 `FlashTodoRail` 的 `parse_step_declaration` 正则（中英）与 `resolve_step_declaration` 文案，并跑 `test_flash_todo_step_guard.py`；自动纠正必须与拒答取消共用同一修改引擎和 `_apply_rows`，不得绕过引擎直接写 todo.json；调阈值只动构造参数默认值（`step_warning_rounds` / `stale_work_tool_threshold`，不进配置），评估提醒频率对上下文占用的影响（N22）
10. **改 flash 的任务段事件** → 同步核对 relay-claw 的消费条件：`task.start` / `task.complete` 必须带 `task_id`，正文归属还依赖 `task.update` 快照里的进行中项；转换顺序保持先关后开，create 与续跑的首个 start 保持懒启动（N23），懒加载只在续跑类请求里进行（改续跑判定口径时同步 `_is_resume_turn` 的用例）、懒启动打开的任务段在拒答路径也要收口，跑 `test_flash_todo_task_segments.py` 与 `test_flash_todo_close_nudge.py`

## 9. 与其它 spec 的关系

- **[[S_01]]**：本 spec 的 compat 层与代际 token 是 S_01 主线（todo.json + openjiuwen 工具链）之上的行为覆写；monkeypatch 装配时序详见 S_01
- **[[S_02]]**：`filter_todos_for_execution` 是 TaskExecutionRail 绑定执行地图的输入；flash 统一名绕过的正是 S_02 域的外层钩子（有意设计，非缺陷）
- **[[S_03]]**：收口判定只走 todo.json 主线；统一名 / 历史名投影不影响收口语义
- **[[S_04]]**：规划阶段遵循现有工具白名单及审批。问答跳过继续规划时不启用待办催办。
- **[[S_06]]**：deepresearch 的 todo 落盘变体（下一份）
