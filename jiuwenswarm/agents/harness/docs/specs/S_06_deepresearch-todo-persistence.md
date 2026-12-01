# S_06 — DeepResearch 四阶段快照的 todo 落盘

| | |
|---|---|
| Spec ID | S_06 |
| 状态 | 当前实现的真实描述 |
| 修订日期 | 2026-12-01 |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/deepresearch/todo_progress.py`（落盘件：路径解析 + 安全校验 + 原子写，313 行）<br>`jiuwenswarm/agents/harness/common/tools/deepresearch/tools.py`（两处 send 通道调用点：~3230 race-completed 通道、~3476 主 push 通道）<br>`jiuwenswarm/agents/harness/common/tools/deepresearch/stream_router.py`（`DEEPRESEARCH_STAGES` 四阶段常量 ~94、节点→阶段映射 `_NODE_STAGE`、task.update 生产侧） |
| 消费点 | 落盘文件即 [[S_01]] 布局的标准 `{workspace}/todo/{session_id}/todo.json`——`TaskExecutionRail._load_todo_from_json` / `_format_tasks_for_update`（[[S_02]]）可直接读，供历史 / 恢复视图展示 |
| 测试锚点 | `tests/unit_tests/agentserver/test_deepresearch_todo_progress.py`（全量）；`test_deepresearch_stream_tool.py`（~1913 路径异常容忍、~4468/~5153 persist mock） |

## 1. 范围与边界

本 spec 管 **"DeepResearch 流式进度事件中的四阶段 task.update 快照，如何以安全方式落盘为标准 harness todo.json"**：

- DeepResearch 本身不注册另一套 Todo 工具：回写复用所属宿主引擎，进度仍通过原 task.update 推送，不新增事件协议
- 落盘的意义：**会话结束后**历史 / 恢复视图仍能看到"这次研究完成了哪四个阶段"——落盘的是**最终成就快照**，不是过程状态
- 独立研究的落盘发生在 push 通道内：有捕获目标时，在 `task.update` 推给网关**之前**先尝试持久化

**不管**（指向其它 spec / 域）：

- stream_router 的流协议、事件路由、节点→阶段映射的编排语义 → deepresearch 工具域（`stream_router.py` 其余部分）
- 标准 todo.json 的存储布局、`TodoItem` schema、openjiuwen 工具链 → [[S_01]]
- TaskExecutionRail 读侧的完整行为 → [[S_02]]
- deepresearch 的其它模块（execution / runtime / sdk_bridge / rewrite_*）→ deepresearch 工具域

## 2. 核心不变量

**N1 固定四阶段模式，载荷强校验**
`_deepresearch_tasks(payload)` 只接受这样的快照：`event_type == "task.update"`；`tasks` 列表长度**精确等于** `len(DEEPRESEARCH_STAGES)`（4：研究主题澄清 / 大纲生成 / 并行调研与章节撰写 / 报告交付）；第 i 项 `task_id` 必须是 `deepresearch_stage_{i}` 且 `task_content` 必须精确等于对应阶段标题；`status ∈ {pending, in_progress, completed, cancelled}`。任一不符返回 None（不落盘、不报错）。**上游改阶段标题会静默停止落盘**（旧文件 content 与新标题不一致的历史兼容问题另见修改检查单）。

**N2 只落盘全 completed 快照**
校验通过后仍要求 `all(task["status"] == "completed")`——部分完成 / 进行中 / 有取消的快照一律不落。落盘语义是"这次研究交付了"，中途状态不该出现在历史视图里。

**N3 落盘即标准格式**
写出条目字段：`id` / `content` / `activeForm`（=阶段标题）/ `status` / `createdAt` / `updatedAt`——可被 openjiuwen `TodoItem.from_dict` 往返，可被 `TaskExecutionRail._load_todo_from_json` 直接读。DeepResearch 不发明私有格式。

**N4 保留既有用户任务和时间字段**
已有清单只更新同 ID、同标题的研究阶段，保留其他行、扩展字段及 createdAt，更新阶段的 updatedAt。普通研究仅在捕获的文件未变化时回写，空清单可保存完成阶段；Flash 只更新已有完整标准阶段，不由回调创建或重建计划。

**N5 落盘先于 push，同 payload 两处通道**
`tools.py` 的两个 send 闭包（`_deliver_race_completed_report` 与 `_consume_stream`）先用 `_redact_json_value` 脱敏，再处理要发送的事件。独立研究的 `task.update` 有捕获目标时先调用 `persist_deepresearch_task_update(safe_payload, todo_path, target=todo_target)`，再 `push.send_push`。主 Agent 模式的发送条件见 N11。

**N6 落盘 fail-open，不牺牲主链路**
普通模式缺少所属目标时跳过持久化，报告继续；Flash 启动前不能确认目标时沿原工具错误通路返回。回写阶段异常记录类型并保持报告推送，不能把回写失败说成保存成功。

Flash 宿主通过现有研究上下文显式传递内部 `todo_owner_required=True`，普通/Code 为 False；取得工具返回 None 或抛异常，不能因此丢失宿主策略。有 provider 时不借用旧 worker 绑定决定策略或目标；未提供 provider 的原入口仍按绑定工具的 guard 判断。该标记只在 Python 内部传递，不进入模型工具参数、`_get_route()` 五字段投影或 E2A 请求。

**N7 路径分量不透明校验**
实际宿主 provider 优先于 worker 的历史绑定，即使 session 字符串相同也不能借用其他工作区。只在实际对象键匹配时复用批次冻结的 plan；绑定尚未指定工具但已有同对象冻结引用时，同样不能换绑新计划。工具参数指定的路径来自可信宿主，模型不提供此引擎或回写目标。

`deepresearch_todo_path(session_id, workspace_key)`：`session_id` 与非 None 的 `workspace_key` 都过 `_validate_component`——拒绝空串 / `.` / `..` / `/` / `\` / `\0` / UTF-8 超 255 字节，非法即 `ValueError`（哨兵串 `deepresearch_todo_invalid_path`）；`workspace_key` 仅 **None → "default"**，空白串不落 default——strip 后空串同样被 `_validate_component` 以 `ValueError` 拒绝（fail-closed）。最终路径 = `get_tenant_agent_workspace_dir(wk) / "todo" / {session_id} / "todo.json"`——**无法逃出租户 workspace**。

**N8 父目录信任链（fail-closed）**
`_open_trusted_parent` 建立"持有者"身份：
- **POSIX**：从 anchor 起**逐级** `os.open(part, dir_fd=fd, O_NOFOLLOW|O_DIRECTORY)`，中间目录缺失则 `mkdir(0o700, dir_fd=fd)` 后重开；任一级是 symlink 即失败。返回持有 fd + `(st_dev, st_ino)`
- **Windows**：无法 open 目录的 Python 实现降级为 lstat 身份链（best-effort），能 open 的层级做 lstat/fstat 双重身份比对
- 本地前置读取持有 fd，提交时传入 expected_parent_identity，由 Core 文件端在条件原子替换时复核；沙箱不借用宿主路径判断
- `_verify_named_parent`：replace 前后重新按名解析并比对身份——父目录被换（重命名 / 符号链接重指）即 `OSError`

**N9 同对象增量事务和条件发布**
- 本地目录/leaf 前置安全检查保留，使用工具实际路径；条件提交传 expected_parent_identity。沙箱经对应 SysOperation fs，不要求宿主同名文件存在。
- 所有回写使用 Core transact，在最新候选上仅修改匹配阶段；固定 expected_plan，文件端按 exists/hash 条件替换。旧计划不换绑，失败或未知不退回普通覆盖。
- 普通回调额外比较启动时内容指纹，避免覆盖中途变化；所有候选经过 Core 最终发布约束。

**N10 请求归属与回写有效期**
启动前从实际工具/宿主 provider 捕获 ResearchTodoTarget，包含引擎、session、plan、普通/Flash 策略及调用级 write_scope。两种策略都绑定原 asyncio.Task；取消处理先关闭 scope，正常返回/异常/finally 同样关闭。完成竞速交付沿用原目标，不重领修改资格。读取前、等待锁后及发布前重新检查 owner/scope；请求失效或计划改变拒绝新回写。在途请求的提交结果可能已确认或未知，不能宣称取消会撤回已发出的写入。

目标捕获的普通/Flash 策略与 owner 有效性分开，不能用 owner=None 表示普通模式无需检查。重复回调遵循原计划、内容指纹和作用域；不提供跨请求 exactly-once 保证。

**N11 主 Agent 停止续跑保留外层待办**
主 Agent 模式下，四阶段 `task.update` 不替换外层清单。确认从 stopped 快照续跑时，可以从本次捕获的同一计划读取仍为 in_progress 的父待办标题，在子节点前发送父级 `task.start`。节点标题和完成边界继续通过 `stream_source_id` 归入父段下的节点，父任务完成由外层待办更新决定。读取或发射失败不阻断研究，轮首外层快照补发见 [[S_20]]。

工作流启动时固定父待办归属，包括未绑定的情况，交互续跑沿用该归属。绑定父待办时，主通道和停止竞速通道均抑制四阶段快照。未绑定时，两处通道向当前请求推送 `source="deepresearch_main_agent"` 的四阶段快照，主通道同时用 `dr_outline` 透传大纲开始和真实完成边界。主 Agent 模式的阶段快照不回写 `todo.json`。全部阶段完成表示研究产物已准备，Relay 继续接收主 Agent 的文件和会话终帧。独立研究的快照保持原有终态语义。

## 3. 接口契约

| 公开面 | 位置 | 消费方 |
|---|---|---|
| `deepresearch_todo_path(*, session_id, workspace_key=None) -> Path` | `todo_progress.py` | `tools.py` 两处 send 通道（前置解析） |
| `persist_deepresearch_task_update(payload, *, todo_path, target=None) -> bool` | `todo_progress.py` | `tools.py` 两处 send 通道（task.update 分支） |
| `DEEPRESEARCH_STAGES`（四元组） | `stream_router.py` | `_deepresearch_tasks` 校验 + stream_router 阶段推进 |

`persist_deepresearch_task_update` 对无效/非完成载荷、匹配阶段不足或普通内容指纹变化返回 False；无可确认目标、失效作用域或旧计划拒绝修改。返回 True 表示事务已确认发布或确认无需变化；报告推送与 Todo 回写结果分别处理。

## 4. 数据结构

- 文件外层使用 Core plan_id/revision/todos 快照，旧数组按同对象事务兼容。阶段条目为 `id/content/activeForm/status/createdAt/updatedAt`；已有条目及扩展字段保留，不以阶段表替换整张用户清单
- `_TrustedParent(fd, identity, ancestors)`：持有父目录 fd（POSIX）或祖先身份链（Windows）的 frozen dataclass
- 常量：`_MAX_TODO_BYTES = 1MiB`（leaf 与读缓冲上限）、`_MAX_COMPONENT_BYTES = 255`；临时文件与替换由实际 Core fs 后端管理
- `_TODO_STATUSES` 四值与 openjiuwen TodoStatus 对齐（completed 落盘，其余三值仅校验用）

## 5. 执行路径全景

**P1 生产（事件源）**
deepresearch 编排节点按 `_NODE_STAGE` 映射推进 `state.current_stage` → stream_router 组装 `task.update` payload（含四阶段 tasks 快照与计数）→ 进入 `tools.py` 的 send 通道。

**P2 落盘（persist 全程）**
启动研究前固定 route/工具/计划与写作用域 → send 收到脱敏 task.update → 校验四阶段及全部 completed → 检查原请求仍有效 → Core transact 锁定实际对象并读取当前快照 → 本地安全检查或沙箱 fs → 检查捕获 plan/hash → 仅更新匹配阶段，普通空清单按原语义保存完成阶段 → 最终状态校验和条件原子发布 → 推送原事件。回写失败不隐藏或伪造完成状态，普通无引擎时跳过保存并继续报告交付；Flash 启动前目标捕获失败沿原工具失败通路处理。

**P3 消费（读侧接缝）**
会话结束后：历史 / 恢复路径经 `TaskExecutionRail._load_todo_from_json(session_id)` 读同一文件（workspace TODO 节点）→ `_format_tasks_for_update(retained, source="todo")` 转广播格式 → 前端 todo 视图展示四阶段全 completed。**落盘文件是 DeepResearch 与 [[S_02]] 执行地图体系的唯一交汇点**——但方向是单向的（DeepResearch 只写不读 rail 状态，rail 只读不写 DeepResearch 进度）。

## 6. 异常分支

- **E1** 载荷不符（长度 ≠ 4 / task_id / content / status 任一不匹配）→ 返回 False，非错误，不落盘
- **E2** 非 `task.update` 事件 → 直接跳过 persist
- **E3** `deepresearch_todo_path` 分量非法 → `ValueError`；调用方 warning + `todo_path=None`，本 session 后续跳过落盘
- **E4** 安全防御触发（symlink 中间目录 / leaf 非 regular / nlink≠1 / 身份漂移 / 超 1MB / temp 分配 32 次失败）→ `OSError` fail-closed——**宁可落盘失败也不写外部目录**
- **E5** persist 任何异常 → 调用方 warning（只记类型名，不泄内容）→ push 照常（N6）
- **E6** 旧 todo.json 损坏或快照非法 → 事务拒绝写入，保留原文件；调用方记录类型并保持原报告交付通路，不能把损坏当作空清单重建。

## 7. 边界 case 清单（测试锚点）

| 主题 | 锚点（test_deepresearch_todo_progress.py） |
|---|---|
| 租户 workspace 路径解析 | `test_deepresearch_todo_path_uses_tenant_workspace` |
| 分量校验拒绝 | `test_deepresearch_todo_path_rejects_unsafe_opaque_components` |
| 无法逃出租户目录 | `test_deepresearch_todo_path_cannot_escape_tenant_workspace` |
| 非全 completed 不落盘 | `test_persist_deepresearch_task_update_ignores_incomplete_snapshots`（逐 active_stage 遍历） |
| 四阶段全量落盘 + TodoItem 往返 + rail 读侧 | `test_persist_deepresearch_task_update_retains_completed_four_stage_plan` |
| 原子替换（os.replace 单次、dir_fd 版本） | `test_persist_deepresearch_task_update_publishes_with_atomic_replace` |
| symlink session 目录拒绝 | `test_persist_rejects_symlink_session_directory` |
| 持有期父目录被换 fail-closed | `test_persist_fails_closed_when_named_parent_is_swapped_after_open` |
| 其它快照忽略 | `test_persist_deepresearch_task_update_ignores_other_snapshots` |
| 空 todo 不发 task.update（读侧接缝） | `test_skill_complete_with_empty_todo_emits_no_task_update` |
| push 通道 persist 异常容忍 | `test_deepresearch_stream_tool.py` ~1913（RuntimeError 注入） |

## 8. 修改检查单

1. **改 `DEEPRESEARCH_STAGES` 标题 / 数量** → `_deepresearch_tasks` 校验自动跟随（按 STAGES 枚举），但**已落盘的历史文件 content 与新标题不一致**——历史视图会出现"旧标题条目"，需评估是否迁移；上游改标题时落盘会静默切换，无 warning
2. **改落盘时机（如中途也落）** → 重新评估 N2（历史视图语义从"成就快照"变"过程状态"）与 E1 的读侧兼容
3. **改存储布局** → 必须同步 [[S_01]] 与 `TaskExecutionRail._load_todo_from_json` 读侧——这是双向契约
4. **动安全写代码** → 跑 test_deepresearch_todo_progress.py 全量——symlink / swap / identity 系列是安全回归网，删任何一道校验前先看 N8/N9 对应测试
5. **新增需要落盘的事件类型** → 复用已捕获目标与 Core 条件事务，保留安全路径及最终状态校验，勿另起裸写路径
6. **两处 send 通道的行为必须保持一致** → 修改阶段快照的发送或回写条件时，同步核对 `_deliver_race_completed_report` 与 `_consume_stream`。

## 9. 与其它 spec 的关系

- **[[S_01]]**：落盘文件即 S_01 定义的标准 todo.json 布局与条目 schema（同一棵目录树，`TodoItem.from_dict` 兼容）
- **[[S_02]]**：`_load_todo_from_json` / `_format_tasks_for_update` 是落盘数据的读侧消费；DeepResearch 进度**不经过**执行地图（无 session 内 todo 工具），落盘是事后可见性
- **[[S_05]]**：DeepResearch 无 profile todo 工具变体——本 spec 是任务规划域在 deepresearch 的**唯一**接缝
- **[[S_03]]**：无耦合（四阶段全 completed 落盘不参与收口判定——DeepResearch 的完成由流式 final 事件决定，不走 todo 关单）
